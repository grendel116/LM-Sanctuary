use crate::behavior::BehaviorSystem;
use crate::camera::SkyrimCamera;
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
    apply_tdm_headtrack, mat4_from_trs, mat4_identity, mat4_mul, quat_from_euler_xyz_deg,
    quat_mul, quat_normalize, quat_rotate_vec3, AnimEvalContext, AnimGraphPlayer, AnimationClip,
    CompiledSkeleton, Mat4, MeleeAttackKind, Quat, ReplacerRulesFile, SkeletonDef, MAX_BONES,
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
    pub codex_articles: BTreeMap<String, CodexArticleAsset>,
    pub world_maps: Vec<WorldMapAsset>,
    pub item_codex_ids: BTreeMap<String, String>,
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
}

#[derive(Debug, Clone)]
pub struct ConsumableAsset {
    pub display_name: String,
    pub spec: oasis_core::records::ConsumableSpec,
    pub scripts: Vec<oasis_core::scripts::ScriptAttachment>,
}

#[derive(Debug, Clone)]
pub struct CodexArticleAsset {
    pub editor_id: String,
    pub display_name: String,
    pub codex_id: Option<String>,
    pub summary: Option<String>,
    pub tags: Vec<String>,
    pub blocks: Vec<oasis_core::records::CodexBlock>,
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
            return "bow_carry";
        }
        if self.is_heavy() {
            return "long_carry";
        }
        match self.class {
            WeaponClass::Short => "short_carry",
            WeaponClass::Long => "long_carry",
            WeaponClass::Bow => "bow_carry",
            WeaponClass::Shield => "shield_carry",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EquipHand {
    Left,
    Right,
    TwoHand,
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
    pub swing_combo_alt: bool,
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
            swing_combo_alt: false,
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
    pub camera: SkyrimCamera,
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
    pub active_seat_y: BTreeMap<String, f32>,
    pub active_seat_yaw_deg: BTreeMap<String, f32>,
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
    pub swing_combo_lh_alt: bool,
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
    foot_contact_states: BTreeMap<String, [Option<bool>; 2]>,
    object_open_audio_states: BTreeMap<String, bool>,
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
        let mut magic_effects = BTreeMap::new();
        let mut ammo_items = BTreeMap::new();
        let mut consumables = BTreeMap::new();
        let mut codex_articles = BTreeMap::new();
        let mut world_maps = Vec::new();
        let mut item_codex_ids = BTreeMap::new();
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
                    });
                }
                ResolvedRecordData::Item {
                    display_name,
                    ammo,
                    consumable,
                    scripts,
                    codex_id,
                    ..
                } => {
                    if let Some(cid) = codex_id {
                        item_codex_ids.insert(rec.editor_id.clone(), cid.clone());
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
                    codex_id,
                    summary,
                    tags,
                    blocks,
                } => {
                    let asset = CodexArticleAsset {
                        editor_id: rec.editor_id.clone(),
                        display_name: display_name
                            .clone()
                            .unwrap_or_else(|| rec.editor_id.clone()),
                        codex_id: codex_id.clone(),
                        summary: summary.clone(),
                        tags: tags.clone(),
                        blocks: blocks.clone(),
                    };
                    if let Some(cid) = codex_id {
                        codex_articles.entry(cid.clone()).or_insert_with(|| asset.clone());
                    }
                    codex_articles.insert(rec.editor_id.clone(), asset);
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
                let bytes = vfs.read_bytes(vp)?;
                let parsed = GlbMesh::from_glb_bytes(&bytes)?;
                meshes.insert(vp.clone(), parsed);
            } else if vp.ends_with(".png") {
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

        Ok(Self {
            meshes,
            textures,
            skeleton,
            skeletons,
            spells,
            magic_effects,
            ammo_items,
            consumables,
            codex_articles,
            world_maps,
            item_codex_ids,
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
        })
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
        self.clips
            .entry("spell_cast_rh".to_string())
            .or_insert_with(|| oasis_core::skeleton::SkeletonPose::build_spell_cast_clip(true));
        self.clips
            .entry("spell_cast_lh".to_string())
            .or_insert_with(|| oasis_core::skeleton::SkeletonPose::build_spell_cast_clip(false));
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
        let mut assets = LoadedAssets::load_from_vfs(&vfs, &archive.payload.records, &archive.payload.scripts)?;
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
                let is_player = ent.ref_id == "visitor_01";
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
                let p = ent.position;
                let s = ent.scale;
                // Flanking stone jambs always block; the gate leaves block only
                // while the door is shut. Toggling [E] swings the leaves and
                // lets the player walk straight through the doorway — the
                // opening is a collision change, not a teleport.
                for sx in [-1.05f32, 1.05] {
                    xpbd.static_obstacles.push(StaticObstacle::Box {
                        center: [p[0] + sx * s, p[1] + 1.55 * s, p[2]],
                        half: [0.20 * s, 1.55 * s, 0.21 * s],
                    });
                }
                if !ent.state_open {
                    xpbd.static_obstacles.push(StaticObstacle::Box {
                        center: [p[0], p[1] + 1.50 * s, p[2]],
                        half: [0.92 * s, 1.50 * s, 0.14 * s],
                    });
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
        let mut tween_ui = crate::tween_ui::TweenUiState::default();
        if has_sanctuary_kit && assets.spells.contains_key(FORCE_PULSE_SPELL_ID) {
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
            camera: SkyrimCamera::default(),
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
            active_seat_y,
            active_seat_yaw_deg: BTreeMap::new(),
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
            swing_combo_lh_alt: false,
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
            known_spells: if has_sanctuary_kit {
                if assets.spells.contains_key(FORCE_PULSE_SPELL_ID) {
                    vec![FORCE_PULSE_SPELL_ID.to_string()]
                } else {
                    Vec::new()
                }
            } else {
                Vec::new()
            },
            weapon_poisons: BTreeMap::new(),
            spell_cooldown_s: 0.0,
            left_cast_pulse_s: 0.0,
            right_cast_pulse_s: 0.0,
            time_of_day_h: 12.0,
            foot_contact_states: BTreeMap::new(),
            object_open_audio_states,
        })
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
        let Some((p, s)) = self
            .world
            .entities
            .iter_mut()
            .find(|e| e.ref_id == ref_id)
            .map(|ent| {
                ent.state_open = open;
                (ent.position, ent.scale)
            })
        else {
            return false;
        };
        self.door_open_states.insert(ref_id.to_string(), open);
        let leaf_center = [p[0], p[1] + 1.50 * s, p[2]];
        let leaf_half = [0.92 * s, 1.50 * s, 0.14 * s];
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
            .find(|e| e.ref_id == "visitor_01")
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
                self.apply_activator_write(w, warm_anchor);
            }
        }
    }

    /// Apply script writes: `emitter_enabled`/`light_enabled` (target ref)
    /// toggles lights + bound ::flame emitters, `action_warm_hands` warms the
    /// player only when they face the lit heat anchor.
    pub(crate) fn apply_activator_write(
        &mut self,
        w: &oasis_sim::script_vm::ScriptWrite,
        warm_anchor: Option<[f32; 3]>,
    ) {
        match (w.field.as_str(), w.target.as_deref(), w.value.as_bool()) {
            ("action_warm_hands", _, _) => self.warm_hands_at(warm_anchor),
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
            _ => {}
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
            let has_warm_script = ent.scripts.iter().any(|s| {
                s.id == "core:warm_hands" && self.world.script_runtime.has_fn(&s.id, "on_tick")
            });
            if !has_warm_script {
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
                if s.id != "core:warm_hands" || !self.world.script_runtime.has_fn(&s.id, "on_tick") {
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
            .find(|e| e.ref_id == "visitor_01")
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
            .find(|e| e.ref_id == "visitor_01")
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
        let Some(ent) = self.world.entities.iter().find(|e| e.ref_id == "visitor_01") else {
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
        if self.actor_head_world.contains_key("visitor_01") {
            let rot = quat_from_euler_xyz_deg(ent.rotation_deg);
            let off = quat_rotate_vec3(rot, self.first_person_head_local);
            return [
                ent.position[0] + off[0],
                ent.position[1] + off[1],
                ent.position[2] + off[2],
            ];
        }
        let mut y = ent.position[1] + if self.input.sneaking { 1.24 } else { 1.57 };
        if let Some(&seat_y) = self.active_seat_y.get("visitor_01") {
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
            if let Some(ap) = self.anim_players.get_mut("visitor_01") {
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
                .find(|e| e.ref_id == "visitor_01")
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
            if ref_id == "visitor_01" {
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
        let (cam_eye, sight_dir) = self.camera.sight_ray(cam_head_pos, bounds[0] * 0.5);
        let cam_fwd = self.camera_forward();
        // Telekinetic reach is measured from the player's chest, not the (3rd person) camera.
        let grab_origin = [player_pos[0], player_pos[1] + 1.2, player_pos[2]];

        if !ui_locked && self.input.take_pressed(GameAction::ReadyWeapon) {
            if self.hands.has_anything_drawn() {
                self.spawn_active_hands_pop(false, 1.0);
                self.hands.sheathed = true;
                if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                    if ap.overlay_hold_end {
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
                        .raycast_grab_target(grab_start, sight_dir, max_r, Some("visitor_01"))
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
                                        target_id: "visitor_01".to_string(),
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
                                self.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01")
                            {
                                player.position = [seat_pos[0], 0.0, seat_pos[2]];
                                player.rotation_deg[1] = yaw_deg;
                                player.posture = posture;
                                player.move_target = None;
                                self.active_seat_y.insert("visitor_01".to_string(), seat_pos[1]);
                                self.active_seat_yaw_deg
                                    .insert("visitor_01".to_string(), yaw_deg);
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
                            self.picked_up_items.insert(ref_id.clone());
                            self.xpbd.set_prop_active(&ref_id, false);
                            if ref_id == "silk_wrap_01" {
                                self.player_wearing_wrap = true;
                            }
                            let pop_pos = self.last_player_hand_world;
                            self.spawn_pop_burst(pop_pos, true, 0.9);
                            self.status_flash =
                                Some(("Picked up Silk Sanctuary Wrap".to_string(), 1.4));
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
                            if let Some((_rid, warp)) = near_warp {
                                if let Some(target_pos) = warp.target_pos {
                                    if let Some(p) = self.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
                                        p.position = target_pos;
                                        if let Some(yaw) = warp.target_yaw_deg {
                                            p.rotation_deg[1] = yaw;
                                        }
                                    }
                                    self.world.cell.cell_editor_id = warp.target_cell.clone();
                                    self.status_flash = Some((format!("Entered {}", warp.target_cell), 2.0));
                                } else {
                                    self.status_flash = Some((format!("Warp Gate -> {}", warp.target_cell), 2.2));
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
            .raycast_grab_target(fwd_ray_start, sight_dir, room_hit_t, Some("visitor_01"))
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
        let bow_origin = if self.tdm.bow_aim_weight > 0.25 {
            self.last_player_left_hand_world
        } else {
            [player_pos[0], player_pos[1] + 1.34, player_pos[2]]
        };
        let bdx = crosshair_world[0] - bow_origin[0];
        let bdy = crosshair_world[1] - bow_origin[1];
        let bdz = crosshair_world[2] - bow_origin[2];
        let blen = (bdx * bdx + bdy * bdy + bdz * bdz).sqrt();
        let arrow_dir = if blen > 1e-3 {
            [bdx / blen, bdy / blen, bdz / blen]
        } else {
            sight_dir
        };
        let bhoriz = (bdx * bdx + bdz * bdz).sqrt();
        let arrow_yaw = if bhoriz > 0.15 {
            bdx.atan2(bdz)
        } else {
            self.camera.yaw
        };

        // SkyUI Readied Combat Routing:
        // - Left Click (LMB) = Right Hand (RH) or 2H Weapon / Bow
        // - Right Click (RMB) = Left Hand (LH) Spell/1H Weapon, OR Block (Shield in LH, 2H Weapon, or single RH 1H)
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

        let choose_attack_kind = |sprinting: bool,
                                  moving: bool,
                                  fwd_in: f32,
                                  strafe_in: f32,
                                  combo_alt: &mut bool|
         -> MeleeAttackKind {
            if sprinting {
                MeleeAttackKind::SprintJab
            } else if moving && fwd_in > 0.22 && fwd_in.abs() >= strafe_in.abs() {
                MeleeAttackKind::ForwardDiagDown
            } else if moving && fwd_in < -0.22 && fwd_in.abs() >= strafe_in.abs() {
                MeleeAttackKind::BackwardUpward
            } else if moving && strafe_in < -0.22 && strafe_in.abs() > fwd_in.abs() {
                MeleeAttackKind::SwipeLeft
            } else if moving && strafe_in > 0.22 && strafe_in.abs() > fwd_in.abs() {
                MeleeAttackKind::SwipeRight
            } else {
                *combo_alt = !*combo_alt;
                if *combo_alt {
                    MeleeAttackKind::SwipeRight
                } else {
                    MeleeAttackKind::SwipeLeft
                }
            }
        };

        let melee_clip_name = |hand: EquipHand, kind: MeleeAttackKind| -> &'static str {
            match (hand, kind) {
                (EquipHand::Right, MeleeAttackKind::SwipeLeft) => "attack_rh_swipe_left",
                (EquipHand::Right, MeleeAttackKind::SwipeRight) => "attack_rh_swipe_right",
                (EquipHand::Right, MeleeAttackKind::ForwardDiagDown) => "attack_rh_diag_down",
                (EquipHand::Right, MeleeAttackKind::BackwardUpward) => "attack_rh_upward",
                (EquipHand::Right, MeleeAttackKind::SprintJab) => "attack_rh_jab",
                (EquipHand::Left, MeleeAttackKind::SwipeLeft) => "attack_lh_swipe_left",
                (EquipHand::Left, MeleeAttackKind::SwipeRight) => "attack_lh_swipe_right",
                (EquipHand::Left, MeleeAttackKind::ForwardDiagDown) => "attack_lh_diag_down",
                (EquipHand::Left, MeleeAttackKind::BackwardUpward) => "attack_lh_upward",
                (EquipHand::Left, MeleeAttackKind::SprintJab) => "attack_lh_jab",
                (EquipHand::TwoHand, MeleeAttackKind::SwipeLeft) => "attack_2h_swipe_left",
                (EquipHand::TwoHand, MeleeAttackKind::SwipeRight) => "attack_2h_swipe_right",
                (EquipHand::TwoHand, MeleeAttackKind::ForwardDiagDown) => "attack_2h_diag_down",
                (EquipHand::TwoHand, MeleeAttackKind::BackwardUpward) => "attack_2h_upward",
                (EquipHand::TwoHand, MeleeAttackKind::SprintJab) => "attack_2h_jab",
            }
        };

        self.nocked_arrow = None;
        if ui_locked || !self.hands.has_anything_drawn() {
            self.lmb_hold_s = 0.0;
            self.rmb_hold_s = 0.0;
            self.swing_timer_s = 0.0;
        } else if let Some(eq) = self.hands.two_handed.clone() {
            self.rmb_hold_s = 0.0;
            match eq.class {
                WeaponClass::Long | WeaponClass::Short | WeaponClass::Shield => {
                    if self.input.lmb_held && !blocking_now {
                        self.lmb_hold_s += dt;
                    } else if self.lmb_hold_s > 0.0 && self.swing_timer_s <= 0.0 {
                        let raw_heavy = self.lmb_hold_s >= 0.24;
                        self.swing_is_heavy = raw_heavy && self.world.try_spend_stamina(18.0);
                        self.swing_weapon_mass_kg = eq.mass_kg;
                        let kind = choose_attack_kind(
                            self.player_sprinting,
                            self.player_moving,
                            fwd,
                            strafe,
                            &mut self.tdm.swing_combo_alt,
                        );
                        if kind == MeleeAttackKind::SprintJab {
                            let _ = self.world.try_spend_stamina(12.0);
                        }
                        self.active_swing_kind = kind;
                        self.active_swing_hand = EquipHand::TwoHand;
                        let clip_name = melee_clip_name(EquipHand::TwoHand, kind);
                        let base_dur = self
                            .assets
                            .clips
                            .get(clip_name)
                            .map(|c| c.duration_s.clamp(0.38, 1.25))
                            .unwrap_or(0.68);
                        let clip_dur = if self.swing_is_heavy {
                            (base_dur * 1.15).min(1.25)
                        } else {
                            base_dur
                        };
                        self.tdm.swing_total_s = clip_dur;
                        self.swing_timer_s = clip_dur;
                        self.swing_hit_applied = false;
                        if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                            ap.trigger_action(clip_name, false);
                        }
                        if self.swing_is_heavy || eq.is_heavy() {
                            if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
                                let w_scale = 1.0 + (eq.mass_kg / 8.0).clamp(0.0, 0.9);
                                let mult = if self.swing_is_heavy { 1.0 } else { 0.65 };
                                if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::HeavySwing, w_scale * mult, [0.0, 0.0, 1.0]) {
                                    if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                                        self.xpbd.add_actor_impact(pai, imp);
                                    }
                                }
                            }
                        }
                        self.lmb_hold_s = 0.0;
                    } else {
                        self.lmb_hold_s = 0.0;
                    }
                }
                WeaponClass::Bow => {
                    if self.input.lmb_held && self.swing_timer_s <= 0.0 {
                        if self.lmb_hold_s == 0.0 {
                            if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                                ap.trigger_action_hold_end("bow_draw", false);
                            }
                        }
                        self.lmb_hold_s += dt;
                        let pull_01 = (self.lmb_hold_s / 0.65).clamp(0.0, 1.0);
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
                    } else if !self.input.lmb_held && self.lmb_hold_s > 0.0 && self.swing_timer_s <= 0.0 {
                        let power = (self.lmb_hold_s / 0.65).clamp(0.35, 1.0);
                        self.swing_is_heavy = power >= 0.7;
                        let _ = self.world.try_spend_stamina(8.0 * power);
                        let clip_dur = self
                            .assets
                            .clips
                            .get("bow_loose")
                            .map(|c| c.duration_s.clamp(0.28, 0.85))
                            .unwrap_or(0.40);
                        self.tdm.swing_total_s = clip_dur;
                        self.swing_timer_s = clip_dur;
                        self.swing_hit_applied = true;
                        if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                            ap.trigger_action("bow_loose", false);
                        }
                        if let Err(error) = self.audio.play_activator_effect(
                            &eq.base_editor_id,
                            "loose",
                            self.last_player_left_hand_world,
                            player_pos,
                        ) {
                            eprintln!("[oasis-audio] {error}");
                        }
                        if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
                            if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::MoveStop, 0.75, [0.0, 0.0, 1.0]) {
                                if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                                    self.xpbd.add_actor_impact(pai, imp);
                                }
                            }
                        }
                        let arrow_count = self
                            .ammo_inventory
                            .get("core:proj_wooden_arrow")
                            .copied()
                            .unwrap_or(0);
                        if arrow_count == 0 {
                            self.status_flash = Some(("Out of Arrows — find a Quiver!".to_string(), 1.5));
                            self.lmb_hold_s = 0.0;
                        } else {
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
                            self.lmb_hold_s = 0.0;
                        }
                    } else if !self.input.lmb_held {
                        self.lmb_hold_s = 0.0;
                    }
                }
            }
        } else {
            let right_slot = self.hands.right.clone();
            let left_slot = self.hands.left.clone();

            let mut fire_spell_hand: Option<EquipHand> = None;
            let mut trigger_1h_swing: Option<(EquipHand, EquippedWeapon, bool)> = None;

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
                        if self.input.lmb_held {
                            self.lmb_hold_s += dt;
                        } else if self.lmb_hold_s > 0.0 && self.swing_timer_s <= 0.0 {
                            let heavy = self.lmb_hold_s >= 0.24;
                            self.lmb_hold_s = 0.0;
                            trigger_1h_swing = Some((EquipHand::Right, eq, heavy));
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
                        if self.input.rmb_held {
                            self.rmb_hold_s += dt;
                        } else if self.rmb_hold_s > 0.0
                            && self.swing_timer_s <= 0.0
                            && trigger_1h_swing.is_none()
                        {
                            let heavy = self.rmb_hold_s >= 0.24;
                            self.rmb_hold_s = 0.0;
                            trigger_1h_swing = Some((EquipHand::Left, eq, heavy));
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
                    if let Some(ap) = self.anim_players.get_mut("visitor_01") {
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
                        Some("visitor_01"),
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

            if let Some((hand, eq, raw_heavy)) = trigger_1h_swing {
                let is_heavy = raw_heavy && self.world.try_spend_stamina(16.0);
                self.swing_is_heavy = is_heavy;
                self.swing_weapon_mass_kg = eq.mass_kg;
                let combo_ref = if hand == EquipHand::Left {
                    &mut self.swing_combo_lh_alt
                } else {
                    &mut self.tdm.swing_combo_alt
                };
                let kind = choose_attack_kind(
                    self.player_sprinting,
                    self.player_moving,
                    fwd,
                    strafe,
                    combo_ref,
                );
                if kind == MeleeAttackKind::SprintJab {
                    let _ = self.world.try_spend_stamina(12.0);
                }
                self.active_swing_kind = kind;
                self.active_swing_hand = hand;
                let clip_name = melee_clip_name(hand, kind);
                let base_dur = self
                    .assets
                    .clips
                    .get(clip_name)
                    .map(|c| c.duration_s.clamp(0.38, 1.15))
                    .unwrap_or(0.54);
                let clip_dur = if is_heavy {
                    (base_dur * 1.15).min(1.15)
                } else {
                    base_dur
                };
                self.tdm.swing_total_s = clip_dur;
                self.swing_timer_s = clip_dur;
                self.swing_hit_applied = false;
                if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                    ap.trigger_action(clip_name, false);
                }
                if is_heavy {
                    if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
                        let w_scale = 1.0 + (eq.mass_kg / 8.0).clamp(0.0, 0.9);
                        if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::HeavySwing, w_scale, [0.0, 0.0, 1.0]) {
                            if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                                self.xpbd.add_actor_impact(pai, imp);
                            }
                        }
                    }
                }
            }
        }

        if self.swing_timer_s > 0.0 {
            self.swing_timer_s = (self.swing_timer_s - dt).max(0.0);
            let total = self.tdm.swing_total_s.max(0.2);
            let elapsed = total - self.swing_timer_s;
            let hit_frac = if self.active_swing_kind == MeleeAttackKind::SprintJab {
                0.36
            } else {
                0.42
            };
            if !self.swing_hit_applied && elapsed >= total * hit_frac {
                self.swing_hit_applied = true;
                let w_mass = self.swing_weapon_mass_kg.max(1.0);
                let heft = (w_mass / 5.5).sqrt().clamp(0.45, 1.8);
                let is_jab = self.active_swing_kind == MeleeAttackKind::SprintJab;
                let base_imp = if self.swing_is_heavy {
                    175.0
                } else if is_jab {
                    115.0
                } else {
                    85.0
                } * heft;
                let reach = if is_jab { 3.05 } else { 2.65 };
                self.xpbd.apply_cone_shockwave(
                    [player_pos[0], player_pos[1] + 0.85, player_pos[2]],
                    combat_dir,
                    reach - 0.15,
                    if is_jab { 0.35 } else { 0.15 },
                    base_imp,
                    if self.swing_is_heavy { 0.30 } else { 0.16 },
                    Some("visitor_01"),
                );
                let mut melee_dmg = if self.swing_is_heavy {
                    42.0
                } else if is_jab {
                    30.0
                } else {
                    24.0
                };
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
                let hits = self.world.damage_monsters_in_cone(
                    [player_pos[0], player_pos[1] + 0.6, player_pos[2]],
                    combat_dir,
                    reach,
                    if is_jab { 0.32 } else { 0.15 },
                    melee_dmg,
                );
                if !hits.is_empty() {
                    if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                        ap.trigger_hit_stop(if self.swing_is_heavy { 0.065 } else { 0.038 });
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
                        .raycast_grab_target(arr.pos, seg_dir, seg_len + 0.08, Some("visitor_01"))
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
        if let Some(player) = self.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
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

            let bow_aiming = self
                .hands
                .primary_drawn_weapon()
                .is_some_and(|e| e.class == WeaponClass::Bow)
                && (self.lmb_hold_s > 0.0 || self.swing_timer_s > 0.0);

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
                self.active_seat_yaw_deg.get("visitor_01").copied()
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

            if mlen > 0.001 || !self.player_grounded || self.camera.first_person {
                self.tdm.tip_active = false;
                if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                    ap.foot_lock_world_xz = [None, None];
                    ap.foot_step_t = [1.0, 1.0];
                }
            }

            let (desired_yaw, rot_speed) = if let Some(seat_yaw_deg) = seated_yaw_opt {
                (seat_yaw_deg.to_radians(), 1000.0)
            } else if self.camera.first_person {
                (self.camera.yaw, 1000.0)
            } else if bow_aiming || blocking_now {
                let aim_yaw = if bow_aiming { arrow_yaw } else { combat_yaw };
                if mlen > 0.001 {
                    (aim_yaw, if bow_aiming { -1.0 } else { base_turn * 3.5 })
                } else {
                    const TIP_LIMIT_RAD: f32 = 0.92;
                    let raw_diff = shortest_angle_diff_rad(prev_yaw, aim_yaw);
                    if !self.tdm.tip_active && raw_diff.abs() > TIP_LIMIT_RAD {
                        self.tdm.tip_active = true;
                        self.tdm.tip_target_yaw = aim_yaw;
                        let lead = if raw_diff > 0.0 { 0 } else { 1 };
                        let trail = 1 - lead;
                        if let Some(ap) = self.anim_players.get_mut("visitor_01") {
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
                            .get("visitor_01")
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
                self.active_seat_y.remove("visitor_01");
                self.active_seat_yaw_deg.remove("visitor_01");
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
                    speed *= 0.68;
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
                && !self.active_seat_y.contains_key("visitor_01")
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

            if !self.player_grounded {
                self.active_seat_y.remove("visitor_01");
                self.active_seat_yaw_deg.remove("visitor_01");
            }

            let is_sitting = self.active_seat_y.contains_key("visitor_01");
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
                .find(|e| e.ref_id == "visitor_01")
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
            if let Some(player) = self.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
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
            if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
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
                if let Some(ap) = self.anim_players.get_mut("visitor_01") {
                    ap.trigger_action("hop_land", false);
                }
                if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
                    let scale = (impact_vy / 5.5).clamp(0.45, 1.6) * weight_scale;
                    if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::JumpLand, scale, [0.0, -0.3, 1.0]) {
                        if let Some(pai) = player_ai_opt {
                            self.xpbd.add_actor_impact(pai, imp);
                        }
                    }
                }
            }
        } else if let Some(ap) = self.anim_players.get_mut("visitor_01") {
            if self.tdm.was_sprinting_or_running
                && !self.player_moving
                && self.player_grounded
                && self.swing_timer_s <= 0.0
                && !ap.is_action_active()
            {
                ap.trigger_action("halt_settle", true);
                ap.overlay_weight = 0.25;
                if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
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
                .find(|e| e.ref_id == "visitor_01")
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
                    if let Some(rp) = self.reaction_players.get_mut("visitor_01") {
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
            if ref_id == "visitor_01" {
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
                if e.ref_id == "visitor_01" {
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
            if ent.kind == "Actor" && ent.ref_id != "visitor_01" {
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
                .find(|e| e.ref_id == "visitor_01")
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
                if let Some(p_ent) = self.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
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
            .find(|e| e.ref_id == "visitor_01")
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
            && horizontal_speed("visitor_01", player_now) >= 2.7;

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
            let is_player = ent.ref_id == "visitor_01";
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
                && !airborne_now
                && !is_ragdolled
                && !(is_player && self.camera.first_person)
                && !ent.posture.starts_with("sitting")
                && !ap.clip_drives_foot_locomotion();
            if !use_stationary_foot_lock {
                ap.foot_lock_world_xz = [None, None];
                ap.foot_step_t = [1.0, 1.0];
            }
            let actor_skel = self.assets.skeleton_for(ent.skeleton_path.as_deref());
            let mut pose = ap.step_and_evaluate(actor_skel, &self.assets.clips, dt);

            if is_player && !self.hands.sheathed && self.hands.two_handed.is_none() {
                let left_swinging =
                    self.swing_timer_s > 0.0 && self.active_swing_hand == EquipHand::Left;
                let right_swinging =
                    self.swing_timer_s > 0.0 && self.active_swing_hand == EquipHand::Right;
                let has_shield_lh = self.hands.has_shield_drawn();
                let left_ready =
                    matches!(self.hands.left, Some(HandItem::SpellForcePulse)) && !left_swinging;
                let right_ready =
                    matches!(self.hands.right, Some(HandItem::SpellForcePulse)) && !right_swinging;
                if self.hands.left.is_some() && !left_swinging && has_shield_lh {
                    if let Some(clip) = self.assets.clips.get("shield_carry") {
                        pose.blend_clip_tracks(actor_skel, clip, self.time_s, 0.95);
                    }
                }
                if left_ready || right_ready {
                    pose.apply_hand_ready_pose(
                        actor_skel,
                        left_ready,
                        right_ready,
                        self.left_cast_pulse_s,
                        self.right_cast_pulse_s,
                    );
                }
            }

            if is_player && self.block_weight > 0.005 {
                if self.hands.has_shield_drawn() {
                    if let Some(clip) = self.assets.clips.get("shield_block") {
                        pose.blend_clip_tracks(
                            actor_skel,
                            clip,
                            self.time_s,
                            self.block_weight,
                        );
                    }
                } else {
                    pose.apply_block_pose(
                        actor_skel,
                        self.block_weight,
                        self.hands.two_handed.is_some(),
                    );
                }
            }

            if is_player
                && self.camera.is_first_person_view()
                && !self.camera.in_dialogue()
                && !self.hands.sheathed
                && self.tdm.bow_aim_weight < 0.15
            {
                let left_drawn = self.hands.two_handed.is_some() || self.hands.left.is_some();
                let right_drawn = self.hands.two_handed.is_some() || self.hands.right.is_some();
                pose.apply_first_person_arm_aim(
                    actor_skel,
                    self.camera.pitch,
                    left_drawn,
                    right_drawn,
                );
            }

            if is_player && self.tdm.bow_aim_weight > 0.005 {
                let draw_pull_01 = if self.lmb_hold_s > 0.0 {
                    (self.lmb_hold_s / 0.65).clamp(0.0, 1.0)
                } else {
                    0.15
                };
                pose.apply_archer_draw_pose(
                    actor_skel,
                    self.tdm.bow_aim_weight,
                    draw_pull_01,
                    self.tdm.bow_aim_yaw_residual_rad,
                    self.tdm.bow_aim_pitch_rad,
                );
            }
            if is_player && self.player_grounded && matches!(ent.posture.as_str(), "standing" | "sneaking") {
                apply_directional_lean(
                    actor_skel,
                    &mut pose,
                    self.tdm.lean_roll_rad,
                    self.tdm.lean_pitch_rad,
                );
                if self.swing_timer_s > 0.0
                    && (self.swing_is_heavy || primary_weap.as_ref().is_some_and(|e| e.is_heavy()))
                {
                    let held_mass_now = self.swing_weapon_mass_kg.max(1.4);
                    let prog = 1.0 - (self.swing_timer_s / self.tdm.swing_total_s.max(0.2));
                    let intensity = ((held_mass_now - 1.0) / 4.5).clamp(0.45, 1.0)
                        * if self.swing_is_heavy { 1.0 } else { 0.75 };
                    let (csy, ccy) = self.camera.yaw.sin_cos();
                    let wx = csy * fwd - ccy * strafe;
                    let wz = ccy * fwd + csy * strafe;
                    let (asy, acy) = ent.rotation_deg[1].to_radians().sin_cos();
                    let loc_x = wx * acy - wz * asy;
                    let loc_z = wx * asy + wz * acy;
                    pose.apply_heavy_swing_brace(
                        actor_skel,
                        prog,
                        intensity,
                        [loc_x, loc_z],
                    );
                }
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
            if ent.posture.starts_with("sitting") {
                if let (Some(&seat_y), Some(pelv_i)) = (
                    self.active_seat_y.get(&ent.ref_id),
                    actor_skel.bone_index("Pelvis"),
                ) {
                    pose.local_pos[pelv_i][1] =
                        ((seat_y - ent.position[1]) / ent.scale.max(0.05)) + 0.085;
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
                let s = ent.scale.max(0.05);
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

                let (ground_world_xz, lock_actor_xz, lift_y) = if use_stationary_foot_lock {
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
                    lock_world_foot_targets(&mut ap.foot_lock_world_xz, step_goal_world_xz);

                    let shuffle_threshold = 0.065 * s;
                    let mut lift = [0.0f32, 0.0f32];
                    let mut targets_w = [step_goal_world_xz[0], step_goal_world_xz[1]];
                    for fi in 0..2 {
                        let iw = step_goal_world_xz[fi];
                        if ap.foot_step_t[fi] >= 1.0 && ap.foot_step_t[1 - fi] >= 0.45 {
                            let locked = ap.foot_lock_world_xz[fi].unwrap_or(iw);
                            if (locked[0] - iw[0]).hypot(locked[1] - iw[1]) > shuffle_threshold {
                                ap.foot_step_from_xz[fi] = locked;
                                ap.foot_step_t[fi] = 0.0;
                            }
                        }
                        let target_w = if ap.foot_step_t[fi] < 1.0 {
                            ap.foot_step_t[fi] = (ap.foot_step_t[fi] + dt / 0.22).min(1.0);
                            let t = ap.foot_step_t[fi];
                            if t <= 0.0 {
                                ap.foot_lock_world_xz[fi].unwrap_or(iw)
                            } else {
                                let u = t * t * (3.0 - 2.0 * t);
                                let from = ap.foot_step_from_xz[fi];
                                lift[fi] = (std::f32::consts::PI * t).sin() * 0.085;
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
                        targets_w[fi] = target_w;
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

                let (hl, wnl) = self.xpbd.support_height_and_normal(
                    ground_world_xz[0][0],
                    ground_world_xz[0][1],
                    ent.position[1] + 0.12,
                );
                let (hr, wnr) = self.xpbd.support_height_and_normal(
                    ground_world_xz[1][0],
                    ground_world_xz[1][1],
                    ent.position[1] + 0.12,
                );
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
                ent.scale,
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
            let actor_skel = self
                .assets
                .skeleton_for(actor_ent.and_then(|e| e.skeleton_path.as_deref()));
            self.xpbd
                .write_actor_palette_from_ragdoll(ai, actor_skel, &mut wm, &mut pal);
            let no_morphs = BTreeMap::new();
            let ctx = ActorSoftbodyCtx {
                sex: actor_ent.and_then(|e| e.sex.as_deref()),
                body_morphs: actor_ent.map(|e| &e.body_morphs).unwrap_or(&no_morphs),
                measured_regions: self.actor_measured_regions.get(&ref_id).copied(),
                temperature_k: actor_ent.map(|e| e.material.temperature_k).unwrap_or(309.65),
                wetness_ratio: wetness,
                wearing_cloth: ref_id == "visitor_01" && self.player_wearing_wrap,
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

            if let (Some(ent), Some(head_i)) = (actor_ent, actor_skel.bone_index("Head")) {
                let s = ent.scale;
                let local_head = [wm[head_i][12] * s, wm[head_i][13] * s, wm[head_i][14] * s];
                if ref_id == "visitor_01" {
                    let fp_target = if self.camera.is_first_person_view() {
                        let mut eye_y = if self.input.sneaking { 1.24 } else { 1.57 };
                        if let Some(&seat_y) = self.active_seat_y.get("visitor_01") {
                            eye_y += (seat_y + 0.085) - 0.90;
                        }
                        [0.0, eye_y, 0.0]
                    } else {
                        local_head
                    };
                    if !self.actor_head_world.contains_key("visitor_01") {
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

            if ref_id == "visitor_01" {
                self.actor_equipped_draws.clear();
                self.actor_spell_orbs.clear();
                if let Some(ent) = self.world.entities.iter().find(|e| e.ref_id == "visitor_01") {
                    let actor_m = mat4_from_trs(
                        ent.position,
                        quat_from_euler_xyz_deg(ent.rotation_deg),
                        [ent.scale, ent.scale, ent.scale],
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
                        if elen > 1e-3 {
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

                    if !self.hands.sheathed {
                        if let Some(eq) = &self.hands.two_handed {
                            match eq.class {
                                WeaponClass::Bow => {
                                    if let Some(hl_i) = self.assets.skeleton.bone_index("WeaponHand.L") {
                                        let world_mat = if self.tdm.bow_aim_weight > 0.12 {
                                            // Sight-aligned upright Recurve Bow riser (+Z toward crosshair, +Y upright with 9 deg archer cant)
                                            let f = exact_arrow_dir;
                                            let (csy, ccy) = self.camera.yaw.sin_cos();
                                            let cam_right = [-ccy, 0.0, csy];
                                            let up_cant = [
                                                -cam_right[0] * 0.16,
                                                0.987,
                                                -cam_right[2] * 0.16,
                                            ];
                                            let mut bx = [
                                                up_cant[1] * f[2] - up_cant[2] * f[1],
                                                up_cant[2] * f[0] - up_cant[0] * f[2],
                                                up_cant[0] * f[1] - up_cant[1] * f[0],
                                            ];
                                            let bxl = (bx[0] * bx[0] + bx[1] * bx[1] + bx[2] * bx[2]).sqrt();
                                            if bxl > 1e-4 {
                                                bx = [bx[0] / bxl, bx[1] / bxl, bx[2] / bxl];
                                            } else {
                                                bx = [1.0, 0.0, 0.0];
                                            }
                                            let by = [
                                                f[1] * bx[2] - f[2] * bx[1],
                                                f[2] * bx[0] - f[0] * bx[2],
                                                f[0] * bx[1] - f[1] * bx[0],
                                            ];
                                            let s = ent.scale;
                                            let hp = self.last_player_left_hand_world;
                                            [
                                                bx[0] * s, bx[1] * s, bx[2] * s, 0.0,
                                                by[0] * s, by[1] * s, by[2] * s, 0.0,
                                                f[0] * s,  f[1] * s,  f[2] * s,  0.0,
                                                hp[0],     hp[1],     hp[2],     1.0,
                                            ]
                                        } else {
                                        let mount_mat = actor_skel
                                            .socket_world_matrix(&wm, "left_hand")
                                            .or_else(|| {
                                                actor_skel
                                                    .bone_index("EquipNode.L")
                                                    .or_else(|| actor_skel.bone_index("WeaponHand.L"))
                                                    .map(|i| wm[i])
                                            });
                                        if let Some(mm) = mount_mat {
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
                                        }
                                        };
                                        self.actor_equipped_draws.push(EquippedDraw {
                                            ref_id: eq.ref_id.clone(),
                                            mesh_path: eq.mesh_path.clone(),
                                            world_mat,
                                        });
                                    }
                                }
                                WeaponClass::Long | WeaponClass::Short | WeaponClass::Shield => {
                                    let rh_mat = actor_skel
                                        .socket_world_matrix(&wm, "right_hand")
                                        .or_else(|| actor_skel.bone_index("WeaponHand.R").map(|i| wm[i]));
                                    let lh_mat = actor_skel
                                        .socket_world_matrix(&wm, "left_hand")
                                        .or_else(|| actor_skel.bone_index("WeaponHand.L").map(|i| wm[i]));
                                    if let (Some(wh_m), Some(hl_m)) = (rh_mat, lh_mat) {
                                        let p_r = [wh_m[12], wh_m[13], wh_m[14]];
                                        let p_l = [hl_m[12], hl_m[13], hl_m[14]];
                                        let norm3_safe = |v: [f32; 3], fallback: [f32; 3]| -> [f32; 3] {
                                            let l = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
                                            if l > 1e-4 { [v[0] / l, v[1] / l, v[2] / l] } else { fallback }
                                        };
                                        let cross3_v = |a: [f32; 3], b: [f32; 3]| -> [f32; 3] {
                                            [
                                                a[1] * b[2] - a[2] * b[1],
                                                a[2] * b[0] - a[0] * b[2],
                                                a[0] * b[1] - a[1] * b[0],
                                            ]
                                        };
                                        let shaft_y = norm3_safe(
                                            [p_r[0] - p_l[0], p_r[1] - p_l[1], p_r[2] - p_l[2]],
                                            [0.0, 1.0, 0.0],
                                        );
                                        let palm_z = [wh_m[8], wh_m[9], wh_m[10]];
                                        let ref_fwd = norm3_safe(
                                            [
                                                -palm_z[0] * 0.45,
                                                -palm_z[1] * 0.45 - 0.15 * 0.55,
                                                -palm_z[2] * 0.45 + 0.55,
                                            ],
                                            [0.0, -0.15, 1.0],
                                        );
                                        let z_side = norm3_safe(cross3_v(ref_fwd, shaft_y), [1.0, 0.0, 0.0]);
                                        let x_strike = norm3_safe(cross3_v(shaft_y, z_side), [0.0, 0.0, 1.0]);
                                        let grip_y = eq.grip_offset[1];
                                        let origin = [
                                            p_r[0] - shaft_y[0] * grip_y,
                                            p_r[1] - shaft_y[1] * grip_y,
                                            p_r[2] - shaft_y[2] * grip_y,
                                        ];
                                        let w_actor_m: Mat4 = [
                                            x_strike[0], x_strike[1], x_strike[2], 0.0,
                                            shaft_y[0],  shaft_y[1],  shaft_y[2],  0.0,
                                            z_side[0],   z_side[1],   z_side[2],   0.0,
                                            origin[0],   origin[1],   origin[2],   1.0,
                                        ];
                                        self.actor_equipped_draws.push(EquippedDraw {
                                            ref_id: eq.ref_id.clone(),
                                            mesh_path: eq.mesh_path.clone(),
                                            world_mat: mat4_mul(&equip_actor_m, &w_actor_m),
                                        });
                                    }
                                }
                            }
                        } else {
                            if let Some(item_r) = &self.hands.right {
                                match item_r {
                                    HandItem::Weapon(rw) => {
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
                                                rw.attach_offset,
                                                quat_from_euler_xyz_deg(rw.attach_euler_deg),
                                                [1.0, 1.0, 1.0],
                                            );
                                            let rot_m = mat4_from_trs(
                                                [0.0, 0.0, 0.0],
                                                quat_from_euler_xyz_deg(rw.grip_euler_deg),
                                                [1.0, 1.0, 1.0],
                                            );
                                            let neg_grip_t = mat4_from_trs(
                                                [-rw.grip_offset[0], -rw.grip_offset[1], -rw.grip_offset[2]],
                                                [0.0, 0.0, 0.0, 1.0],
                                                [1.0, 1.0, 1.0],
                                            );
                                            let grip_m = mat4_mul(&a_m, &mat4_mul(&rot_m, &neg_grip_t));
                                            self.actor_equipped_draws.push(EquippedDraw {
                                                ref_id: rw.ref_id.clone(),
                                                mesh_path: rw.mesh_path.clone(),
                                                world_mat: mat4_mul(&equip_actor_m, &mat4_mul(&wh_m, &grip_m)),
                                            });
                                        }
                                    }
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
    for _ in 0..frames {
        session.step_frame(FIXED_DT);
    }
    let _pal = session.evaluate_actor_palette(
        "sanctuary:actor_sebile",
        "sitting_poolside",
        false,
        false,
        false,
        false,
    );
    println!(
        "{}",
        serde_json::json!({
            "ok": true,
            "frames": frames,
            "meshes_loaded": session.assets.meshes.len(),
            "bones": session.assets.skeleton.names.len(),
            "clips_loaded": session.assets.clips.len(),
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
mod tests {
    use super::*;
    use winit::keyboard::KeyCode;

    #[test]
    fn placed_collider_applies_parent_rotation_and_uniform_scale() {
        let collider = PlacedCollider {
            ref_id: "rotated_box".to_string(),
            position: [2.0, 0.0, 3.0],
            rotation_quat: quat_from_euler_xyz_deg([0.0, 90.0, 0.0]),
            scale: 2.0,
            definition: oasis_core::records::ColliderDef {
                offset_m: [1.0, 0.0, 0.0],
                rotation_deg: [0.0, 0.0, 0.0],
                mode: ColliderMode::Static,
                friction: 0.6,
                restitution: 0.05,
                shape: ColliderShapeDef::Box {
                    half_extents_m: [0.25, 0.5, 0.75],
                },
            },
        };

        let (position, rotation, shape) = resolve_placed_collider(&collider);
        assert!((position[0] - 2.0).abs() < 1e-5);
        assert!((position[1] - 0.0).abs() < 1e-5);
        assert!((position[2] - 1.0).abs() < 1e-5);
        let local_x = quat_rotate_vec3(rotation, [1.0, 0.0, 0.0]);
        assert!(local_x[0].abs() < 1e-5);
        assert!(local_x[2] + 1.0 < 1e-5);
        match shape {
            XpbdShape::Box { half_extents } => {
                assert_eq!(half_extents, [0.5, 1.0, 1.5]);
            }
            _ => panic!("expected box shape"),
        }
    }

    #[test]
    fn display_mount_holds_weapons_until_taken_and_accepts_a_rehang() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!(
            "oasis_display_mount_{}_{}.opak",
            std::process::id(),
            std::thread::current()
                .name()
                .unwrap_or("t")
                .replace(':', "_")
        ));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        let mount = sess
            .world
            .entities
            .iter()
            .find(|ent| ent.ref_id == "display_mount_north")
            .expect("north display mount");
        let anchor = display_mount_anchor(mount).expect("mount anchor");
        assert_eq!(
            display_mount_occupant_ref(&sess.world.entities, anchor, &BTreeSet::new()).as_deref(),
            Some("warhammer_display")
        );
        assert!(
            !sess
                .xpbd
                .bodies
                .iter()
                .find(|body| body.ref_id.as_deref() == Some("warhammer_display"))
                .expect("mounted weapon physics body")
                .active,
            "mounted weapon should not fall from its display position"
        );

        for _ in 0..60 {
            sess.step_frame(FIXED_DT);
        }
        let propped_shield = sess
            .world
            .entities
            .iter()
            .find(|ent| ent.ref_id == "aegis_shield_display")
            .expect("shield behind lounge");
        assert!(
            propped_shield.position[1] > 0.0 && propped_shield.position[1] < 0.5,
            "shield should stay propped above the floor, got y={}",
            propped_shield.position[1]
        );
        assert!(
            propped_shield.position[2] > -5.55 && propped_shield.position[2] < -5.0,
            "shield should remain behind the lounge, got z={}",
            propped_shield.position[2]
        );
        assert!(
            quat_rotate_vec3(propped_shield.rotation_quat, [0.0, 1.0, 0.0])[2] > 0.1,
            "shield should remain tilted toward the lounge"
        );

        let shield = sess
            .world
            .entities
            .iter()
            .find(|ent| ent.ref_id == "aegis_shield_display")
            .expect("shield")
            .clone();
        let act = shield
            .activators
            .iter()
            .find(|act| act.kind == ActivatorKind::Pickup)
            .expect("shield pickup activator");
        let weapon = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: shield.ref_id.clone(),
            base_editor_id: shield.base_editor_id.clone(),
            mesh_path: shield.mesh_path.clone().unwrap_or_default(),
            slot: act.equip_slot.expect("shield equip slot"),
            class: act.weapon_class.expect("shield weapon class"),
            grip_offset: act.offset,
            grip_euler_deg: act.grip_euler_deg,
            mass_kg: shield.mass_kg,
        };
        sess.picked_up_items.insert("warhammer_display".to_string());
        sess.picked_up_items.insert(weapon.ref_id.clone());
        sess.inventory_weapons.push(weapon.clone());
        sess.hands
            .equip_to_hand(HandItem::Weapon(weapon.clone()), EquipHand::Left);
        sess.xpbd.set_prop_active(&weapon.ref_id, false);

        sess.hang_weapon_on_display_mount("display_mount_north", &weapon);

        let mounted = sess
            .world
            .entities
            .iter()
            .find(|ent| ent.ref_id == weapon.ref_id)
            .expect("rehung shield");
        assert_eq!(mounted.position, anchor);
        assert_eq!(mounted.rotation_deg, [0.0, 0.0, 0.0]);
        assert!(!sess.picked_up_items.contains(&weapon.ref_id));
        assert!(
            !sess
                .inventory_weapons
                .iter()
                .any(|entry| entry.ref_id == weapon.ref_id)
        );
        assert!(!sess.hands.has_anything_assigned());
        assert_eq!(
            display_mount_occupant_ref(&sess.world.entities, anchor, &sess.picked_up_items)
                .as_deref(),
            Some("aegis_shield_display")
        );
        assert!(
            !sess
                .xpbd
                .bodies
                .iter()
                .find(|body| body.ref_id.as_deref() == Some("aegis_shield_display"))
                .expect("shield physics body")
                .active
        );
        let _ = std::fs::remove_file(tmp_opak);
    }

    #[test]
    fn camera_head_smoothing_damps_animation_motion() {
        let current = [0.0, 1.5, 0.0];
        let target = [0.0, 1.6, 0.0];
        let smoothed = smooth_camera_head_local(current, target, 1.0 / 60.0);

        assert!(smoothed[1] > current[1]);
        assert!(smoothed[1] < current[1] + 0.02);
    }

    #[test]
    fn static_offset_collider_does_not_shift_entity_mesh() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..").join("..").join("..").join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!("oasis_offset_{}.opak", std::process::id()));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok);
        let mut sess = GameSession::new(&tmp_opak, &loadorder, "sanctuary:cell_sanctuary_pool", "http://127.0.0.1:5000".to_string()).expect("session");
        for _ in 0..60 {
            sess.step_frame(FIXED_DT);
        }
        let y = |id: &str| sess.world.entities.iter().find(|e| e.ref_id == id).expect(id).position[1];
        assert!(y("menorah_side_table").abs() < 1e-4, "table mesh origin must stay on the floor");
        assert!((y("menorah_north") - 0.56).abs() < 1e-4, "menorah must rest on the table top");
    }

    #[test]
    fn quiver_stacking_and_sticky_recovery_bonus_work() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..").join("..").join("..").join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!("oasis_quiver_{}.opak", std::process::id()));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "{:?}", rep.validation.errors);
        let mut sess = GameSession::new(&tmp_opak, &loadorder, "sanctuary:cell_sanctuary_pool", "http://127.0.0.1:5000".to_string()).expect("session");
        assert!(sess.world.entities.iter().any(|e| e.ref_id == "quiver_nw" && e.base_editor_id == "core:item_wooden_arrow_quiver"));
        let start = sess.ammo_inventory.get("core:proj_wooden_arrow").copied().unwrap_or(0);
        let stacked = sess.add_ammo("core:proj_wooden_arrow", 20);
        assert_eq!(stacked, start + 20);
        assert!((sess.effective_arrow_recovery_chance(0.10) - 0.10).abs() < 1e-5);
        sess.arrow_recovery_bonus = 0.25;
        assert!((sess.effective_arrow_recovery_chance(0.10) - 0.35).abs() < 1e-5);
        sess.arrow_recovery_bonus = 1.5;
        assert!((sess.effective_arrow_recovery_chance(0.10) - 1.0).abs() < 1e-5);
        let _ = std::fs::remove_file(tmp_opak);
    }

    #[test]
    fn consumables_potions_spellbooks_poisons_and_party_stack_work() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..").join("..").join("..").join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!("oasis_cons_{}.opak", std::process::id()));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "{:?}", rep.validation.errors);
        let mut sess = GameSession::new(&tmp_opak, &loadorder, "sanctuary:cell_sanctuary_pool", "http://127.0.0.1:5000".to_string()).expect("session");

        // 1. Health potion restores HP and decrements stack
        sess.world.player_hp = 50.0;
        assert!(sess.use_consumable_on_player("core:item_potion_health").is_ok());
        assert!((sess.world.player_hp - 85.0).abs() < 1e-4);
        assert_eq!(sess.consumable_inventory.get("core:item_potion_health").copied(), Some(1));

        // 2. Timed stat potion boosts arrow_recovery_chance and expires after duration
        assert!(sess.use_consumable_on_player("core:item_potion_eagle_eye").is_ok());
        assert!((sess.effective_arrow_recovery_chance(0.10) - 0.35).abs() < 1e-4);
        sess.active_stat_bonuses[0].remaining_s = 0.001;
        sess.step_frame(FIXED_DT);
        assert!((sess.effective_arrow_recovery_chance(0.10) - 0.10).abs() < 1e-4);

        // 3. Spell book teaches player and destroys the book on use
        assert!(sess.use_consumable_on_player("core:item_spellbook_mend").is_ok());
        assert!(sess.known_spells.iter().any(|s| s == "sanctuary:sanctuary_mend"));
        assert!(!sess.consumable_inventory.contains_key("core:item_spellbook_mend"));
        let _ = std::fs::remove_file(tmp_opak);
    }

    #[test]
    fn npc_grounding_uses_xpbd_support_and_leaves_ragdolls_untouched() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        let sebile_idx = sess
            .world
            .entities
            .iter()
            .position(|ent| ent.ref_id == "sebile_01")
            .expect("Sebile entity");
        sess.world.entities[sebile_idx].position = [0.0, 0.0, 0.0];
        sess.world.entities[sebile_idx].posture = "wading".to_string();

        for _ in 0..20 {
            sess.ground_non_player_actors(FIXED_DT);
        }

        let sebile = &sess.world.entities[sebile_idx];
        let (_, pool_support_y) = sess
            .xpbd
            .clamp_chamber_walkable(
                [sebile.position[0], sebile.position[2]],
                sebile.position[1],
                0.34,
            );
        assert!(pool_support_y < 0.0);
        assert!(
            (sebile.position[1] - pool_support_y).abs() < 1e-3,
            "NPC should settle on XPBD pool support at {pool_support_y}, got {}",
            sebile.position[1]
        );

        sess.world.entities[sebile_idx].position = [0.0, pool_support_y, 4.0];
        for _ in 0..20 {
            sess.ground_non_player_actors(FIXED_DT);
        }
        assert!(
            sess.world.entities[sebile_idx].position[1].abs() < 1e-3,
            "NPC should return to XPBD ground support after leaving the pool"
        );

        let actor_physics_idx = sess
            .xpbd
            .actors
            .iter()
            .position(|actor| actor.ref_id == "sebile_01")
            .expect("Sebile physics actor");
        sess.world.entities[sebile_idx].position = [0.0, 0.0, 0.0];
        sess.xpbd
            .trigger_actor_ragdoll(actor_physics_idx, [0.0, 0.0, 0.0], 1.0);
        sess.ground_non_player_actors(FIXED_DT);
        assert_eq!(sess.world.entities[sebile_idx].position[1], 0.0);

        drop(sess);
        let _ = std::fs::remove_file(tmp_opak);
    }

    #[test]
    fn npc_warm_hands_posture_drops_when_facing_away_from_flame() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        let sebile_idx = sess
            .world
            .entities
            .iter()
            .position(|ent| ent.ref_id == "sebile_01")
            .expect("Sebile entity");
        let heat = crate::behavior::find_nearest_heat_light(
            &sess.world.lights,
            sess.world.entities[sebile_idx].position,
            12.0,
        )
        .expect("cell should have a lit heat light");
        // Face the flame: the posture must hold across ticks.
        sess.world.entities[sebile_idx].position = [heat[0], 0.0, heat[2] + 1.0];
        sess.world.entities[sebile_idx].rotation_deg[1] = 180.0;
        sess.world.entities[sebile_idx].posture = "warming_hands".to_string();
        sess.ground_non_player_actors(FIXED_DT);
        assert_eq!(
            sess.world.entities[sebile_idx].posture, "warming_hands",
            "facing the flame within reach should keep warming_hands"
        );

        // Turn away: the posture drops.
        sess.world.entities[sebile_idx].rotation_deg[1] = 0.0;
        sess.ground_non_player_actors(FIXED_DT);
        assert_eq!(
            sess.world.entities[sebile_idx].posture, "standing",
            "facing away must drop warming_hands to standing"
        );

        drop(sess);
        let _ = std::fs::remove_file(tmp_opak);
    }

    #[test]
    fn foot_audio_triggers_only_when_ik_contact_lands() {
        let mut previous = [None, None];
        assert_eq!(
            foot_contact_impacts(&mut previous, [0.0, 0.0]),
            [false, false]
        );
        // Minor clearance jitter (< LIFT_CLEARANCE_M) keeps contact planted without re-triggering.
        assert_eq!(
            foot_contact_impacts(&mut previous, [0.020, 0.0]),
            [false, false]
        );
        // Lifting past LIFT_CLEARANCE_M unplants left foot.
        assert_eq!(
            foot_contact_impacts(&mut previous, [0.030, 0.0]),
            [false, false]
        );
        // Landing back <= PLANT_CLEARANCE_M triggers impact on left foot only.
        assert_eq!(
            foot_contact_impacts(&mut previous, [0.008, 0.0]),
            [true, false]
        );
        // Lifting both feet clears both contacts without firing impacts.
        assert_eq!(
            foot_contact_impacts(&mut previous, [0.040, 0.040]),
            [false, false]
        );
    }

    #[test]
    fn npc_dance_foot_targets_stay_planted_across_animation_motion() {
        let mut locks = [None, None];
        let planted = [[0.12, -0.08], [-0.11, 0.06]];
        assert_eq!(lock_world_foot_targets(&mut locks, planted), planted);

        let animated = [[0.2, -0.03], [-0.17, 0.12]];
        assert_eq!(lock_world_foot_targets(&mut locks, animated), planted);

        locks = [None, None];
        assert_eq!(lock_world_foot_targets(&mut locks, animated), animated);
    }

    #[test]
    fn npc_turning_to_look_at_player_shuffles_feet_with_ik() {
        let plugins = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent().unwrap().parent().unwrap().parent().unwrap().join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!(
            "oasis_npc_foot_shuffle_{}.opak", std::process::id()
        ));
        let report = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(report.ok, "{:?}", report.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak, &loadorder, "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        ).unwrap();

        if let Some(s) = sess.world.entities.iter_mut().find(|e| e.ref_id == "sebile_01") {
            s.position = [0.0, 0.0, 3.0];
            s.rotation_deg = [0.0, 0.0, 0.0];
            s.posture = "standing".to_string();
            s.move_target = None;
            s.pending_seat = None;
        }
        sess.active_seat_y.remove("sebile_01");
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, 0.0, 4.5];
        }
        sess.behavior.dialogue.partner_ref_id = Some("sebile_01".into());
        sess.step_frame(FIXED_DT);
        sess.step_frame(FIXED_DT);

        let ap0 = &sess.anim_players["sebile_01"];
        let initial_locks = [
            ap0.foot_lock_world_xz[0].expect("Foot.L locked when standing"),
            ap0.foot_lock_world_xz[1].expect("Foot.R locked when standing"),
        ];
        assert_eq!(ap0.foot_step_t, [1.0, 1.0]);

        // Move Visitor 90 degrees to Sebile's side so LookAt turns her body in place.
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [2.0, 0.0, 3.0];
        }
        sess.step_frame(FIXED_DT);
        let ap1 = &sess.anim_players["sebile_01"];
        assert!(
            ap1.foot_step_t[0] < 1.0 || ap1.foot_step_t[1] < 1.0,
            "turning in place must initiate staggered IK foot shuffle, got {:?}",
            ap1.foot_step_t
        );

        let mut max_lift_steps = 0usize;
        for _ in 0..40 {
            sess.step_frame(FIXED_DT);
            let ap = &sess.anim_players["sebile_01"];
            if ap.foot_step_t[0] < 1.0 || ap.foot_step_t[1] < 1.0 {
                max_lift_steps += 1;
            }
        }
        assert!(max_lift_steps > 0, "shuffle should animate across frames");
        let ap_end = &sess.anim_players["sebile_01"];
        assert!(
            ap_end.foot_step_t[0] >= 1.0 && ap_end.foot_step_t[1] >= 1.0,
            "feet must settle back onto the floor: {:?}",
            ap_end.foot_step_t
        );
        let final_l = ap_end.foot_lock_world_xz[0].expect("Foot.L relocked");
        let moved_l = (final_l[0] - initial_locks[0][0]).hypot(final_l[1] - initial_locks[0][1]);
        assert!(moved_l > 0.08, "Foot.L must step to rotated stance (moved {moved_l:.3}m)");

        drop(sess);
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn strafe_right_and_left_match_camera_screen_axes() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        sess.camera.yaw = std::f32::consts::PI;
        let x0 = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[0];

        sess.input.on_key(KeyCode::KeyD, true);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyD, false);
        let x_after_d = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[0];
        assert!(x_after_d > x0, "KeyD at yaw=PI should move +X (screen right)");

        sess.input.on_key(KeyCode::KeyA, true);
        sess.step_frame(FIXED_DT);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyA, false);
        let x_after_a = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[0];
        assert!(x_after_a < x_after_d, "KeyA at yaw=PI should move -X (screen left)");

        sess.camera.yaw = 0.0;
        let x1 = x_after_a;
        sess.input.on_key(KeyCode::KeyD, true);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyD, false);
        let x1_after_d = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[0];
        assert!(x1_after_d < x1, "KeyD at yaw=0 should move -X (screen right)");
    }

    #[test]
    fn v_toggles_first_person_without_cursor_lock() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        assert!(!sess.input.cursor_locked);
        assert!(!sess.camera.first_person);

        sess.input.on_key(KeyCode::KeyV, true);
        sess.input.on_key(KeyCode::KeyV, false);
        for _ in 0..60 {
            sess.step_frame(FIXED_DT);
        }

        assert!(sess.camera.first_person, "KeyV should toggle first_person");
        assert!(
            sess.camera.third_person_dist < 0.15,
            "camera distance should zoom to < 0.15, got {}",
            sess.camera.third_person_dist
        );

        // Equip Force Pulse (L) and Short Sword (R) and verify 3rd-person animated spell orb & weapon appear in 1st person
        let sw_ent = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "short_sword_display")
            .unwrap()
            .clone();
        let sw_act = sw_ent.activators.iter().find(|a| a.equip_slot.is_some()).unwrap();
        let sword = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: sw_ent.ref_id.clone(),
            base_editor_id: sw_ent.base_editor_id.clone(),
            mesh_path: sw_ent.mesh_path.clone().unwrap_or_default(),
            slot: sw_act.equip_slot.unwrap(),
            class: sw_act.weapon_class.unwrap(),
            grip_offset: sw_act.offset,
            grip_euler_deg: sw_act.grip_euler_deg,
            mass_kg: sw_ent.mass_kg,
        };
        sess.hands.equip_to_hand(HandItem::SpellForcePulse, EquipHand::Left);
        sess.hands.equip_to_hand(HandItem::Weapon(sword), EquipHand::Right);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.actor_spell_orbs.len(), 1, "Left-hand spell orb should be active in 1st person");
        assert_eq!(sess.actor_equipped_draws.len(), 1, "Right-hand 1H weapon should be active in 1st person");

        let head_pos = sess.camera_head_pos();
        let (eye, _) = sess.camera.compute_eye_and_target(
            head_pos,
            sess.world.cell.bounds_m[0] * 0.5,
        );
        let (sy, cy) = sess.camera.yaw.sin_cos();
        let look_down = (-sess.camera.pitch).max(0.0);
        let lens_fwd = 0.22 + 0.09 * look_down.sin();
        assert!((eye[0] - (head_pos[0] + sy * lens_fwd)).abs() < 1e-3);
        assert!((eye[1] - (head_pos[1] + 0.015 - 0.025 * look_down.sin())).abs() < 1e-3);
        assert!((eye[2] - (head_pos[2] + cy * lens_fwd)).abs() < 1e-3);
    }

    #[test]
    fn active_ragdoll_and_weapon_ready_recover_cleanly() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        sess.xpbd.trigger_actor_ragdoll(0, [0.0, 1.5, -5.5], 0.95);
        sess.step_frame(FIXED_DT);
        assert!(
            sess.xpbd.actors[0].is_ragdolled(),
            "Triggering actor ragdoll should enter active ragdoll"
        );

        for _ in 0..260 {
            sess.step_frame(FIXED_DT);
        }
        assert!(
            !sess.xpbd.actors[0].is_ragdolled(),
            "Sebile should settle and recover back to Animated get-up"
        );

        // Ready warhammer when standing near it -> weapon_world transform becomes active
        if let Some(wh_pos) = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "warhammer_display")
            .map(|e| e.position)
        {
            if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
                p.position = [wh_pos[0] + 1.0, 0.0, wh_pos[2]];
            }
        }
        sess.input.on_key(KeyCode::KeyZ, true);
        sess.input.on_key(KeyCode::KeyZ, false);
        sess.step_frame(FIXED_DT);
        assert!(sess.hands.two_handed.is_some());
        assert_eq!(sess.actor_equipped_draws.len(), 1);
    }

    #[test]
    fn dialogue_keeps_seated_actor_facing_after_exit() {
        let plugins = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent().unwrap().parent().unwrap().parent().unwrap().join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!(
            "oasis_seated_dialogue_{}.opak", std::process::id()
        ));
        let report = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(report.ok, "{:?}", report.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak, &loadorder, "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        ).unwrap();
        let (position, yaw) = sess.world.entities.iter()
            .find(|e| e.ref_id == "sebile_01")
            .map(|e| (e.position, e.rotation_deg[1])).unwrap();
        let player = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01").unwrap();
        player.position = [position[0] + 2.0, 0.0, position[2]];
        sess.world.apply_intent("sebile_01", ActorIntent::LookAt {
            target_id: "visitor_01".into(),
        }).unwrap();
        sess.behavior.dialogue.partner_ref_id = Some("sebile_01".into());
        sess.step_frame(FIXED_DT);
        let actor = sess.world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap();
        assert_eq!(actor.rotation_deg[1], yaw);
        assert!(actor.posture.starts_with("sitting"));
        sess.close_dialogue_all();
        sess.step_frame(FIXED_DT);
        let actor = sess.world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap();
        assert_eq!(actor.rotation_deg[1], yaw);
        assert_eq!(actor.position, position);
        assert!(actor.posture.starts_with("sitting"));
        drop(sess);
        std::fs::remove_file(tmp_opak).unwrap();
    }

    #[test]
    fn skyrim_grab_toggle_activators_alcoves_and_seated_alignment() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // 1. Sebile seated Pelvis height sits flush on 0.19m coping (0.275m, not floating at 0.54m)
        sess.step_frame(FIXED_DT);
        let seb_cap = sess.xpbd.actors[0].body_indices[0];
        let pelv_y = sess.xpbd.bodies[seb_cap].pos[1];
        assert!(
            (pelv_y - 0.30).abs() < 0.08,
            "Sebile Pelvis should sit near 0.275m on 0.19m coping, got y={pelv_y}"
        );

        // 2. Skyrim Hold-[F] toggle lift on cushion_west & tap-[F] drop (no auto-walk to Sebile)
        let cw_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "cushion_west")
            .unwrap()
            .position;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [cw_pos[0] - 1.55, 0.0, cw_pos[2]];
        }
        sess.camera.toggle_pov();
        sess.camera.third_person_dist = 0.0;
        sess.camera.yaw = std::f32::consts::FRAC_PI_2;
        sess.camera.pitch = -0.74;
        sess.step_frame(FIXED_DT);

        sess.input.on_key(KeyCode::KeyF, true);
        for _ in 0..16 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.on_key(KeyCode::KeyF, false);
        assert!(sess.grab_latched, "Holding F should latch telekinetic lift");
        assert!(sess.xpbd.grab_tether.is_some());

        // Tap F again to drop
        sess.input.on_key(KeyCode::KeyF, true);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyF, false);
        assert!(!sess.grab_latched, "Second F tap should drop held object");
        assert!(
            sess.world
                .entities
                .iter()
                .find(|e| e.ref_id == "visitor_01")
                .unwrap()
                .move_target
                .is_none(),
            "Tapping F near cushion must never auto-walk Visitor to Sebile"
        );

        // 3. Visitor can step into North alcove (z < -7.5, y = 0.08m)
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, 0.0, -6.5];
        }
        sess.camera.yaw = std::f32::consts::PI;
        sess.input.on_key(KeyCode::KeyW, true);
        for _ in 0..35 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.on_key(KeyCode::KeyW, false);
        let p_alc = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap();
        assert!(p_alc.position[2] < -7.1, "Visitor should step into North alcove, got z={}", p_alc.position[2]);
        assert!((p_alc.position[1] - 0.08).abs() < 0.02, "Alcove dais floor is 0.08m, got y={}", p_alc.position[1]);
    }

    #[test]
    fn warhammer_ragdolls_before_pickup_two_handed_grip_and_occupied_seat_blocked() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // Check the shipped ready pose independently of user-edited staging animations.
        let master = std::fs::read_to_string(
            root.join("packages/oasis/plugins/core.oesm/records/animations/core_anim_long_carry.yaml"),
        ).expect("read base long_carry animation");
        let master: serde_yaml::Value = serde_yaml::from_str(&master).expect("parse base animation");
        let base_looping: bool = serde_yaml::from_value(master["data"]["looping"].clone()).expect("base looping");
        if let Some(cp) = master["data"]["clip_path"].as_str() {
            let bytes = std::fs::read(root.join("packages/oasis/plugins/core.oesm").join(cp))
                .expect("read base long_carry glb");
            let mut loaded = AnimationClip::from_glb_bytes(&bytes, &sess.assets.skeleton, base_looping)
                .expect("parse base long_carry glb")
                .into_iter()
                .next()
                .expect("long_carry glb clip");
            loaded.name = "long_carry".to_string();
            loaded.looping = base_looping;
            sess.assets.clips.insert("long_carry".to_string(), loaded);
        } else if master["data"]["tracks"].is_mapping() {
            let clip = sess.assets.clips.get_mut("long_carry").expect("long_carry clip");
            clip.tracks = serde_yaml::from_value(master["data"]["tracks"].clone()).expect("base tracks");
            clip.duration_s = serde_yaml::from_value(master["data"]["duration_s"].clone()).expect("base duration");
            clip.looping = base_looping;
        }

        // 1. Remove the mounted warhammer and drop it so the physics check starts on the floor.
        let floor_pos = [0.0, 0.25, -7.5];
        let floor_rot = quat_from_euler_xyz_deg([-90.0, -60.0, -30.0]);
        if let Some(hammer) = sess
            .world
            .entities
            .iter_mut()
            .find(|ent| ent.ref_id == "warhammer_display")
        {
            hammer.position = floor_pos;
            hammer.rotation_deg = [-90.0, -60.0, -30.0];
            hammer.rotation_quat = floor_rot;
        }
        sess.picked_up_items.insert("warhammer_display".to_string());
        sess.xpbd.drop_prop_at(
            "warhammer_display",
            floor_pos,
            floor_rot,
            [0.0; 3],
            [0.0; 3],
        );
        sess.picked_up_items.remove("warhammer_display");

        // The removed weapon should tip and ragdoll onto the floor before pickup.
        for _ in 0..180 {
            sess.step_frame(FIXED_DT);
        }
        let wh_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "warhammer_display")
            .unwrap()
            .position;
        assert!(
            wh_pos[1] < 0.20,
            "Unequipped warhammer should tip and ragdoll onto floor, got y={}",
            wh_pos[1]
        );

        // 2. Equipping warhammer places head above chest and striking face (+X) pointing forward
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            let pz = if wh_pos[2].abs() < 2.6 && wh_pos[0].abs() < 2.6 {
                3.45
            } else {
                (wh_pos[2] + 0.65).clamp(-8.2, 8.2)
            };
            p.position = [wh_pos[0].clamp(-8.2, 8.2), 0.0, pz];
            p.rotation_deg[1] = 0.0;
        }
        sess.camera.yaw = 0.0;
        sess.input.on_key(KeyCode::KeyZ, true);
        sess.input.on_key(KeyCode::KeyZ, false);
        for _ in 0..90 {
            sess.step_frame(FIXED_DT);
        }
        let wm = sess.actor_equipped_draws.first().expect("actor_equipped_draws").world_mat;
        let head_y = wm[4] * 0.0 + wm[5] * 0.49 + wm[13];
        assert!(
            head_y > 0.70 && head_y < 1.35,
            "Two-handed warhammer head should be held at two-handed ready height, got y={head_y}"
        );
        let strike_dot_fwd = wm[2]; // world Z component of weapon +X striking face (actor yaw=0 -> +Z)
        assert!(
            strike_dot_fwd > 0.35,
            "Warhammer striking face (+X) should point forward (+Z), dot={strike_dot_fwd}"
        );

        // 3. Sebile's occupied seat_north is blocked; standing beside her sits next to Sebile at x = +-0.78
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [-0.68, 0.0, -3.55];
            p.rotation_deg[1] = 0.0;
        }
        sess.step_frame(FIXED_DT);
        assert_ne!(
            sess.active_prompt.as_deref(),
            Some("[F] Sit on Pool Ledge"),
            "Prompt next to Sebile should say Sit Next to Sebile or Activate Sebile"
        );
        // Move to x = -0.78 aiming straight down onto seat_north_west (-0.78, 0.14, -3.16)
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [-0.78, 0.0, -3.65];
        }
        sess.camera.first_person = true;
        sess.camera.third_person_dist = 0.0;
        sess.camera.target_dist = 0.0;
        sess.camera.yaw = 0.0;
        sess.camera.pitch = -1.25;
        for _ in 0..15 {
            sess.step_frame(FIXED_DT);
        }
        assert_eq!(sess.active_prompt.as_deref(), Some("[F] Sit Next to Sebile"));
        sess.input.on_key(KeyCode::KeyF, true);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyF, false);
        sess.step_frame(FIXED_DT);
        let v_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position;
        assert!(
            (v_pos[0] - (-0.78)).abs() < 0.05 && (v_pos[2] - (-3.16)).abs() < 0.05,
            "Visitor should sit beside Sebile at [-0.78, 0, -3.16], got {:?}",
            v_pos
        );
    }

    #[test]
    fn tdm_directional_movement_lean_and_smooth_moveset_clips_work() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // 1. Verify Animation Forms & .glb clips loaded with native looping flags & bone tracks
        assert!(
            sess.assets.clips.len() >= 38,
            "Expected >= 38 loaded clips, got {}",
            sess.assets.clips.len()
        );
        for (name, exp_loop, min_tracks) in [
            ("idle_breathe", true, 18),
            ("warm_hands", true, 18),
            ("stroll_fwd", true, 18),
            ("jog_fwd", true, 18),
            ("dash_fwd", true, 18),
            ("halt_settle", false, 18),
            ("long_carry", true, 18),
            ("attack_2h_swipe_left", false, 6),
            ("short_carry", true, 18),
            ("attack_rh_swipe_left", false, 6),
            ("bow_carry", true, 18),
            ("bow_draw", false, 18),
            ("bow_loose", false, 18),
        ] {
            let clip = sess
                .assets
                .clips
                .get(name)
                .unwrap_or_else(|| panic!("Missing clip '{name}'"));
            assert_eq!(clip.looping, exp_loop, "looping mismatch on '{name}'");
            assert!(
                clip.tracks.len() >= min_tracks,
                "Expected >= {min_tracks} tracks on '{name}', got {}",
                clip.tracks.len()
            );
        }

        let mut stop_probe = AnimGraphPlayer::default();
        stop_probe.set_base_clip("idle_breathe");
        stop_probe.trigger_action("halt_settle", true);
        stop_probe.overlay_weight = 0.25;
        for _ in 0..8 {
            stop_probe.step_and_evaluate(&sess.assets.skeleton, &sess.assets.clips, FIXED_DT);
        }
        let stop_pose = stop_probe.step_and_evaluate(&sess.assets.skeleton, &sess.assets.clips, 0.0);
        let (_, stop_world_rots, _) = sess.assets.skeleton.pose_to_world_and_palette(&stop_pose);
        let chest = sess.assets.skeleton.bone_index("Chest").unwrap();
        let chest_up = quat_rotate_vec3(stop_world_rots[chest], [0.0, 1.0, 0.0]);
        let torso_pitch = chest_up[2].atan2(chest_up[1]).abs();
        let idle_pose = sess.assets.skeleton.sample_clip_pose(sess.assets.clips.get("idle_breathe"), 0.0);
        let (_, idle_world_rots, _) = sess.assets.skeleton.pose_to_world_and_palette(&idle_pose);
        let idle_chest_up = quat_rotate_vec3(idle_world_rots[chest], [0.0, 1.0, 0.0]);
        let idle_pitch = idle_chest_up[2].atan2(idle_chest_up[1]).abs();
        assert!(
            torso_pitch < 18.0f32.to_radians() && (torso_pitch - idle_pitch).abs() < 5.0f32.to_radians(),
            "damped halt_settle should keep torso pitch natural (idle={:.1}°), got {:.1}°",
            idle_pitch.to_degrees(),
            torso_pitch.to_degrees()
        );

        // 2. TDM 360Â° smooth turning + directional lean when pressing KeyD
        sess.camera.yaw = std::f32::consts::PI; // facing -Z (180 deg)
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.rotation_deg[1] = 180.0;
        }
        sess.step_frame(FIXED_DT);

        sess.input.on_key(KeyCode::KeyD, true);
        sess.step_frame(FIXED_DT);
        let yaw_after_1 = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .rotation_deg[1];
        // Camera yaw=PI -> KeyD moves +X (target yaw = 90 deg). TDM must interpolate, not snap!
        assert!(
            yaw_after_1 > 160.0 && yaw_after_1 < 180.0,
            "TDM should smoothly interpolate yaw on frame 1, got {yaw_after_1}"
        );

        for _ in 0..24 {
            sess.step_frame(FIXED_DT);
        }
        let yaw_after_25 = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .rotation_deg[1];
        assert!(
            (yaw_after_25 - 90.0).abs() < 15.0,
            "TDM should converge toward +X (90 deg), got {yaw_after_25}"
        );
        assert!(
            sess.tdm.lean_roll_rad.abs() > 1e-3,
            "TDM directional lean should be active during turn"
        );
        sess.input.on_key(KeyCode::KeyD, false);

        // 3. Equip warhammer -> full-body 2hw locomotion + bFaceCrosshairWhileAttacking + combo
        let wh_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "warhammer_display")
            .unwrap()
            .position;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            let pz = if wh_pos[2].abs() < 2.6 && wh_pos[0].abs() < 2.6 {
                3.45
            } else {
                (wh_pos[2] + 0.65).clamp(-8.2, 8.2)
            };
            p.position = [wh_pos[0].clamp(-8.2, 8.2), 0.0, pz];
        }
        sess.input.on_key(KeyCode::KeyZ, true);
        sess.input.on_key(KeyCode::KeyZ, false);
        for _ in 0..90 {
            sess.step_frame(FIXED_DT);
        }
        assert!(sess.hands.primary_drawn_weapon().is_some());
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "idle_breathe");
        assert_eq!(
            sess.anim_players["visitor_01"].hold_clip.as_deref(),
            Some("long_carry")
        );
        {
            let mut ap_snap = sess.anim_players["visitor_01"].clone();
            let pose = ap_snap.step_and_evaluate(&sess.assets.skeleton, &sess.assets.clips, 0.0);
            let (wm, _, _) = sess.assets.skeleton.pose_to_world_and_palette(&pose);
            let hl_i = sess.assets.skeleton.bone_index("Hand.L").unwrap();
            let wh_i = sess.assets.skeleton.bone_index("WeaponHand.R").unwrap();
            let hl = [wm[hl_i][12], wm[hl_i][13], wm[hl_i][14]];
            let wh = [wm[wh_i][12], wm[wh_i][13], wm[wh_i][14]];
            let hand_dist = ((hl[0] - wh[0]).powi(2) + (hl[1] - wh[1]).powi(2) + (hl[2] - wh[2]).powi(2)).sqrt();
            assert!(
                hand_dist < 0.72 && hl[2] > 0.15,
                "Expected two-handed long_carry grip with Hand.L forward on haft (dist={hand_dist:.3}, hl={hl:?}, wh={wh:?})"
            );
        }

        // Move forward (run) -> universal jog_fwd while holding weapon on torso
        sess.input.on_key(KeyCode::KeyW, true);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "jog_fwd");
        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        let run_wm = sess
            .actor_equipped_draws
            .first()
            .expect("actor_equipped_draws while running")
            .world_mat;
        let run_head_y = run_wm[5] * 0.49 + run_wm[13];
        assert!(run_head_y > 0.70, "two-handed hold maintained while running, got y={run_head_y}");

        // Hold walk -> universal stroll_fwd
        let player = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01").unwrap();
        player.position = [0.0, 0.0, 4.2];
        player.rotation_deg[1] = 0.0;
        sess.camera.yaw = 0.0;
        sess.tdm.smooth_yaw_rad = 0.0;
        sess.tdm.last_written_yaw_deg = 0.0;
        sess.input.on_key(KeyCode::AltLeft, true);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "stroll_fwd");
        sess.input.on_key(KeyCode::AltLeft, false);

        // Hold sprint -> universal dash_fwd
        sess.input.on_key(KeyCode::ShiftLeft, true);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "dash_fwd");
        sess.input.on_key(KeyCode::ShiftLeft, false);
        sess.input.on_key(KeyCode::KeyW, false);

        // Stop -> triggers universal halt_settle and returns base clip to idle_breathe
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "idle_breathe");
        assert_eq!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("halt_settle")
        );
        assert!(
            sess.anim_players["visitor_01"].overlay_weight <= 0.25,
            "halt_settle must be blended gently instead of overriding the visitor's pose"
        );

        // LMB light swing rotates toward camera.yaw (bFaceCrosshairWhileAttacking) and alternates combo
        sess.camera.yaw = 0.0;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.rotation_deg[1] = 120.0;
        }
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("attack_2h_swipe_right")
        );
        for _ in 0..8 {
            sess.step_frame(FIXED_DT);
        }
        let swing_yaw = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .rotation_deg[1];
        assert!(
            swing_yaw < 110.0,
            "Attack should rotate player toward camera.yaw (0 deg), got {swing_yaw}"
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn toon_moveset_reactions_and_weapon_classes() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // 1. Pose metrics: arms out at sides in idle_breathe; hold pose preserved in carry clips
        let skel = &sess.assets.skeleton;
        let check_arm_spread = |clip_name: &str| -> f32 {
            let mut ap = AnimGraphPlayer::default();
            ap.set_base_clip(clip_name);
            let pose = ap.step_and_evaluate(skel, &sess.assets.clips, 0.0);
            let (wm, _, _) = skel.pose_to_world_and_palette(&pose);
            let hl = skel.bone_index("Hand.L").unwrap();
            let hr = skel.bone_index("Hand.R").unwrap();
            (wm[hl][12] - wm[hr][12]).abs()
        };
        let idle_spread = check_arm_spread("idle_breathe");
        assert!(idle_spread > 0.28, "idle_breathe hands should be out at sides, spread={idle_spread}");
        assert!(check_arm_spread("short_carry") > 0.20);
        assert!(check_arm_spread("bow_carry") > 0.20);

        // 2. Equip short sword and bow via [Z]/[F] and verify torso hold + universal locomotion + weapon transforms
        for (ref_id, expected_hold) in [
            ("short_sword_display", "short_carry"),
            ("recurve_bow_display", "bow_carry"),
        ] {
            let pos = sess
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == ref_id)
                .unwrap_or_else(|| panic!("Missing {ref_id} in sanctuary_pool"))
                .position;
            if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
                p.position = [pos[0], 0.0, pos[2] + 0.8];
            }
            sess.input.on_key(KeyCode::KeyZ, true);
            sess.input.on_key(KeyCode::KeyZ, false);
            for _ in 0..75 {
                sess.step_frame(FIXED_DT);
            }
            assert!(sess.hands.primary_drawn_weapon().is_some(), "Should equip {ref_id}");
            let wm = sess
                .actor_equipped_draws
                .first()
                .expect("Should compute weapon_world")
                .world_mat;
            assert_eq!(sess.anim_players["visitor_01"].active_clip, "idle_breathe");
            assert_eq!(
                sess.anim_players["visitor_01"].hold_clip.as_deref(),
                Some(expected_hold)
            );
            if ref_id == "short_sword_display" {
                let eq = sess.hands.primary_drawn_weapon().unwrap();
                let grip_w = [
                    wm[0] * eq.grip_offset[0] + wm[4] * eq.grip_offset[1] + wm[8] * eq.grip_offset[2] + wm[12],
                    wm[1] * eq.grip_offset[0] + wm[5] * eq.grip_offset[1] + wm[9] * eq.grip_offset[2] + wm[13],
                    wm[2] * eq.grip_offset[0] + wm[6] * eq.grip_offset[1] + wm[10] * eq.grip_offset[2] + wm[14],
                ];
                let p_ent = sess.world.entities.iter().find(|e| e.ref_id == "visitor_01").unwrap();
                assert!(grip_w[1] > p_ent.position[1] + 0.5, "Sword grip should be held at hand height, got {:?}", grip_w);
            }

            sess.input.on_key(KeyCode::KeyW, true);
            sess.step_frame(FIXED_DT);
            assert_eq!(sess.anim_players["visitor_01"].active_clip, "jog_fwd");
            sess.input.on_key(KeyCode::KeyW, false);

            // Unequip / Sheathe
            sess.input.on_key(KeyCode::KeyZ, true);
            sess.input.on_key(KeyCode::KeyZ, false);
            sess.step_frame(FIXED_DT);
            assert!(sess.hands.primary_drawn_weapon().is_none());
        }

        // 3. Reaction pulses affect both player and Sebile, and held mass increases impact deflection
        let pai = sess.xpbd.actors.iter().position(|a| a.is_player).unwrap();
        let sai = sess.xpbd.actors.iter().position(|a| a.ref_id == "sebile_01").unwrap();
        sess.xpbd.set_actor_held_mass(pai, 0.0);
        let imp_light = sess.reaction_players.get_mut("visitor_01").unwrap()
            .trigger(&sess.assets.reactions, ReactionEvent::JumpLand, 1.0, [0.0, -0.3, 1.0]).unwrap();
        sess.xpbd.add_actor_impact(pai, imp_light);
        for _ in 0..4 {
            sess.step_frame(FIXED_DT);
        }
        let light_y = sess.xpbd.actor_impact_offset(pai)[1].abs();
        assert!(light_y > 1e-4, "Player impact spring should deflect");

        let imp_s = sess.reaction_players.get_mut("sebile_01").unwrap()
            .trigger(&sess.assets.reactions, ReactionEvent::BodyBump, 1.0, [0.0, 0.2, -1.0]).unwrap();
        sess.xpbd.add_actor_impact(sai, imp_s);
        sess.step_frame(FIXED_DT);
        assert!(sess.xpbd.actor_impact_offset(sai)[2].abs() > 1e-4, "Sebile impact spring should deflect");

        // 4. Big fall (> 8.5 m/s) triggers real XPBD ragdoll stumble on player and recovers via rise_front/back
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, 5.5, 4.2];
        }
        sess.player_grounded = false;
        sess.player_vel_y = -10.5;
        sess.tdm.was_grounded = false;
        for _ in 0..45 {
            sess.step_frame(FIXED_DT);
            if sess.xpbd.actors[pai].is_ragdolled() {
                break;
            }
        }
        assert!(sess.xpbd.actors[pai].is_ragdolled(), "Fall > 8.5 m/s should trigger real ragdoll stumble");
        for _ in 0..280 {
            sess.step_frame(FIXED_DT);
        }
        assert!(!sess.xpbd.actors[pai].is_ragdolled(), "Player should recover from big-fall ragdoll");
    }

    #[test]
    fn water_only_slowdown_pop_burst_and_warm_hands_work() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("..")
            .join("..");
        let loadorder = root.join("packages/oasis/plugins/loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "forge-pack errors: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // 1. Wet actor OUTSIDE pool has full run speed (~3.85 m/s) and jog_fwd (not wade_fwd)
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [-2.4, 0.0, 3.8];
            p.rotation_deg[1] = 0.0;
            p.material.wetness_ratio = 0.95;
        }
        sess.camera.yaw = 0.0;
        sess.step_frame(FIXED_DT);
        let start_z = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[2];
        sess.input.on_key(KeyCode::KeyW, true);
        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        let end_z = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[2];
        let dry_land_speed = (end_z - start_z) / (30.0 * FIXED_DT);
        assert!(
            dry_land_speed > 3.55,
            "Wet player outside pool should move at full run speed (~3.85 m/s), got {dry_land_speed:.2}"
        );
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "jog_fwd");

        // 2. Inside pool -> slowed (~0.68x) and plays wade_fwd
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, -0.45, -1.0];
        }
        for _ in 0..5 {
            sess.step_frame(FIXED_DT);
        }
        let pool_start_z = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[2];
        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        let pool_end_z = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .position[2];
        let pool_speed = (pool_end_z - pool_start_z) / (30.0 * FIXED_DT);
        assert!(
            pool_speed < 2.9,
            "Player inside pool should be slowed, got {pool_speed:.2}"
        );
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "wade_fwd");
        sess.input.on_key(KeyCode::KeyW, false);

        // 3. Equip & drop weapon spawns PopBurst at hand location without slow equip/unequip overlay
        let sword_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "short_sword_display")
            .unwrap()
            .position;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [sword_pos[0], 0.0, sword_pos[2] + 0.8];
        }
        sess.pop_bursts.clear();
        sess.input.on_key(KeyCode::KeyZ, true);
        sess.input.on_key(KeyCode::KeyZ, false);
        sess.step_frame(FIXED_DT);
        assert!(sess.hands.primary_drawn_weapon().is_some());
        assert_eq!(sess.pop_bursts.len(), 1, "Equip should spawn PopBurst");
        assert_ne!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("short_equip")
        );

        sess.input.on_key(KeyCode::KeyZ, true);
        sess.input.on_key(KeyCode::KeyZ, false);
        sess.step_frame(FIXED_DT);
        assert!(sess.hands.primary_drawn_weapon().is_none());
        assert_eq!(sess.pop_bursts.len(), 2, "Drop should spawn PopBurst");

        // 4. Warm hands posture selects warm_hands clip only when facing the
        // lit heat light; facing away drops the posture back to standing.
        let heat_pos = sess
            .world
            .lights
            .iter()
            .find(|l| l.enabled && l.heat_temp_k.is_some_and(|t| t > 420.0))
            .expect("cell should have a lit heat light")
            .position;
        // Player placed +z of the flame: yaw 180 faces it, yaw 0 turns away.
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [heat_pos[0], 0.0, heat_pos[2] + 1.0];
            p.rotation_deg[1] = 180.0;
            p.posture = "warming_hands".to_string();
        }
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "warm_hands");

        // Turning away from the flame drops the warm-hands clip.
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.rotation_deg[1] = 0.0;
        }
        sess.step_frame(FIXED_DT);
        assert_ne!(sess.anim_players["visitor_01"].active_clip, "warm_hands");

        // 5. Bow hold-to-draw holds bow_draw + nocked_arrow and releasing LMB fires a FlyingArrow
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.posture = "standing".to_string();
        }
        let bow_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "recurve_bow_display")
            .unwrap()
            .position;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [bow_pos[0], 0.0, bow_pos[2] + 0.8];
        }
        sess.input.on_key(KeyCode::KeyZ, true);
        sess.input.on_key(KeyCode::KeyZ, false);
        sess.step_frame(FIXED_DT);
        assert_eq!(
            sess.hands.primary_drawn_weapon().map(|e| e.class),
            Some(WeaponClass::Bow)
        );
        sess.input.on_mouse_left(true);
        for _ in 0..95 {
            sess.step_frame(FIXED_DT);
        }
        assert_eq!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("bow_draw"),
            "Holding LMB should hold bow_draw at full draw"
        );
        assert!(sess.nocked_arrow.is_some(), "Drawing bow should show nocked arrow");
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.flying_arrows.len(), 1, "Releasing LMB should fire a flying arrow");
        assert!(sess.nocked_arrow.is_none());
    }

    #[test]
    fn menorah_table_and_lounge_block_the_player() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        oasis_core::mesh_gen::ensure_core_and_sanctuary_assets(&plugins_dir).unwrap();
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join("oasis_game_furniture_collision_test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        let boxes_near = |x: f32, z: f32| {
            sess.xpbd
                .static_obstacles
                .iter()
                .filter(|o| matches!(o, StaticObstacle::Box { center, .. } if (center[0] - x).abs() < 0.2 && (center[2] - z).abs() < 0.6))
                .count()
        };
        assert!(boxes_near(-1.75, -4.75) >= 1, "menorah side table has no collider");
        assert!(boxes_near(0.0, -4.75) >= 2, "lounge seat and back colliders missing");
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn f_activates_menorah_candles_through_selection() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        oasis_core::mesh_gen::ensure_core_and_sanctuary_assets(&plugins_dir).unwrap();
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join("oasis_game_menorah_candle_test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        let menorah = sess
            .world
            .entities
            .iter()
            .find(|entity| entity.ref_id == "menorah_north")
            .expect("placed menorah");
        assert_eq!(menorah.activators.len(), 7);
        assert!(menorah
            .activators
            .iter()
            .all(|activator| activator.kind == ActivatorKind::LightCandle));
        assert_eq!(
            sess.world
                .lights
                .iter()
                .filter(|light| light.source_ref_id.starts_with("menorah_north::candle_") && light.enabled)
                .count(),
            0,
            "all menorah candles start off"
        );
        let (middle_light, middle_emitter) = menorah
            .activators
            .iter()
            .find(|activator| activator.id == "light_middle_candle")
            .map(|activator| {
                (
                    activator
                        .target_light_ref_id
                        .clone()
                        .expect("middle candle light ref"),
                    activator
                        .target_emitter_ref_id
                        .clone()
                        .expect("middle candle emitter ref"),
                )
            })
            .expect("middle candle activator");
        let candle_emitter_refs = [
            "menorah_north::candle_middle_emitter",
            "menorah_north::candle_left_inner_emitter",
            "menorah_north::candle_right_inner_emitter",
            "menorah_north::candle_left_mid_emitter",
            "menorah_north::candle_right_mid_emitter",
            "menorah_north::candle_far_left_emitter",
            "menorah_north::candle_far_right_emitter",
        ];
        assert!(candle_emitter_refs.iter().all(|ref_id| {
            !sess.world.particles.emitter_enabled(ref_id).unwrap()
        }));

        for root in ["brazier_nw", "brazier_ne", "brazier_sw", "brazier_se"] {
            for flame in ["flame_center", "flame_left", "flame_right", "flame_front", "flame_back"] {
                sess.world.particles.set_emitter_enabled(&format!("{root}::{flame}"), false).unwrap();
            }
        }

        if let Some(player) = sess
            .world
            .entities
            .iter_mut()
            .find(|entity| entity.ref_id == "visitor_01")
        {
            player.position = [-1.7, 0.0, -2.8];
        }
        sess.camera.first_person = true;
        sess.camera.yaw = std::f32::consts::PI;
        sess.camera.pitch = -0.185;
        sess.step_frame(FIXED_DT);
        let focused = sess
            .selection
            .focused
            .as_ref()
            .expect("middle candle should be selectable");
        assert_eq!(focused.key, "menorah_north::light_middle_candle");
        assert!(matches!(
            &focused.action,
            SelectionAction::ToggleCandle { .. }
        ));

        sess.input.on_key(KeyCode::KeyF, true);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyF, false);
        sess.step_frame(FIXED_DT);
        assert!(sess
            .world
            .lights
            .iter()
            .find(|light| light.source_ref_id == middle_light)
            .expect("middle candle light")
            .enabled);
        assert!(sess
            .world
            .particles
            .emitter_enabled(&middle_emitter)
            .expect("middle candle emitter"));
        assert!(!sess
            .toggle_candle_emitter(&middle_light, &middle_emitter)
            .expect("toggle middle candle off"));
        assert!(
            sess.world.particles.len() == 0,
            "the final candle toggle should leave the emitter off"
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn npc_locomotion_follows_actual_speed() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent().unwrap().parent().unwrap().parent().unwrap().join("plugins");
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join(format!("oasis_game_npc_speed_{}.opak", std::process::id()));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak, &loadorder, "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        ).expect("GameSession::new");
        let npc = sess.world.entities.iter_mut().find(|ent| ent.ref_id == "sebile_01").unwrap();
        npc.controller = None;
        npc.position = [4.0, 0.0, -4.0];
        npc.pending_seat = None;
        npc.move_target = Some([4.0, 0.0, 4.0]);
        npc.move_gait = oasis_sim::MoveGait::Run;
        npc.move_speed_mps = 0.0;
        npc.route_waypoints.clear();
        npc.posture = "standing".to_string();

        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["sebile_01"].active_clip, "stroll_fwd");
        for _ in 0..24 {
            sess.step_frame(FIXED_DT);
        }
        assert_eq!(sess.anim_players["sebile_01"].active_clip, "jog_fwd");
        let npc = sess.world.entities.iter_mut().find(|ent| ent.ref_id == "sebile_01").unwrap();
        npc.move_speed_mps = 1.0;
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["sebile_01"].active_clip, "stroll_fwd");
        let npc = sess.world.entities.iter_mut().find(|ent| ent.ref_id == "sebile_01").unwrap();
        npc.move_target = None;
        npc.posture = "standing".to_string();
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["sebile_01"].active_clip, "idle_breathe");
        let _ = std::fs::remove_file(tmp_opak);
    }

    #[test]
    fn skyui_hands_shield_block_magic_and_directional_attacks_work() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        oasis_core::mesh_gen::ensure_core_and_sanctuary_assets(&plugins_dir).unwrap();
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join("oasis_game_skyui_combat_test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        // 1. [F] once on spell -> RH; [F] twice -> LH+RH also; [F] thrice -> unequipped
        let (h1, eq1) = sess.hands.press_f_on_spell();
        assert_eq!((h1, eq1), (EquipHand::Right, true));
        assert!(matches!(sess.hands.right, Some(HandItem::SpellForcePulse)));
        assert!(sess.hands.left.is_none());

        let (h2, eq2) = sess.hands.press_f_on_spell();
        assert_eq!((h2, eq2), (EquipHand::Left, true));
        assert!(matches!(sess.hands.right, Some(HandItem::SpellForcePulse)));
        assert!(matches!(sess.hands.left, Some(HandItem::SpellForcePulse)));

        // Casting Force Pulse on LMB (RH) spends Magic and triggers dedicated spellcast clip
        let mp_before = sess.world.player_mp;
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        assert!(sess.world.player_mp < mp_before, "Casting Force Pulse must spend MP");
        assert_eq!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("spell_cast_rh"),
            "Casting Force Pulse must trigger dedicated spell_cast_rh clip"
        );
        assert_eq!(sess.actor_spell_orbs.len(), 2, "RH+LH SpellForcePulse orbs must both attach");

        // 2. Shield is always LH (Right Click) and blocks on RMB while Sword in RH swings on LMB
        let shield = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: "aegis_shield_display".to_string(),
            base_editor_id: "core:item_aegis_shield".to_string(),
            mesh_path: "meshes/weapons/sanctuary_aegis_shield.glb".to_string(),
            slot: EquipSlot::LeftHand,
            class: WeaponClass::Shield,
            grip_offset: [0.0, 0.0, -0.042],
            grip_euler_deg: [0.0, 90.0, 0.0],
            mass_kg: 2.6,
        };
        let sword = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: "short_sword_display".to_string(),
            base_editor_id: "core:item_short_sword".to_string(),
            mesh_path: "meshes/weapons/sanctuary_short_sword.glb".to_string(),
            slot: EquipSlot::RightHand,
            class: WeaponClass::Short,
            grip_offset: [0.0, -0.22, 0.0],
            grip_euler_deg: [90.0, 0.0, 0.0],
            mass_kg: 2.4,
        };
        sess.hands.equip_to_hand(HandItem::Weapon(shield), EquipHand::Right);
        assert!(sess.hands.has_shield_drawn(), "Shield must always equip to LH");
        sess.hands.equip_to_hand(HandItem::Weapon(sword.clone()), EquipHand::Right);
        assert!(sess.hands.has_shield_drawn());
        assert!(sess.hands.can_block_on_rmb());

        // Verify shield carry face normal (+Z column of world_mat) stands upright (|ny| < 0.35, not horizontal dinner-plate)
        for _ in 0..8 {
            sess.step_frame(FIXED_DT);
        }
        let carry_draw = sess
            .actor_equipped_draws
            .iter()
            .find(|d| d.ref_id == "aegis_shield_display")
            .expect("equipped shield draw in carry");
        let carry_n = [carry_draw.world_mat[8], carry_draw.world_mat[9], carry_draw.world_mat[10]];
        let carry_len = (carry_n[0] * carry_n[0] + carry_n[1] * carry_n[1] + carry_n[2] * carry_n[2]).sqrt();
        assert!(
            (carry_n[1] / carry_len).abs() < 0.35,
            "Shield carry normal must be upright rather than horizontal dinner-plate, got {:?}",
            carry_n
        );

        for _ in 0..12 {
            sess.input.on_mouse_right(true);
            sess.step_frame(FIXED_DT);
        }
        assert!(sess.world.player_block_mitigation > 0.70, "Holding RMB with shield should block");
        let block_draw = sess
            .actor_equipped_draws
            .iter()
            .find(|d| d.ref_id == "aegis_shield_display")
            .expect("equipped shield draw in block");
        let block_n = [block_draw.world_mat[8], block_draw.world_mat[9], block_draw.world_mat[10]];
        let block_len = (block_n[0] * block_n[0] + block_n[1] * block_n[1] + block_n[2] * block_n[2]).sqrt();
        assert!(
            (block_n[1] / block_len).abs() < 0.35,
            "Shield block normal must stay upright, got {:?}",
            block_n
        );
        let player_x = sess
            .world
            .entities
            .iter()
            .find(|ent| ent.ref_id == "visitor_01")
            .expect("player entity")
            .position[0];
        assert!(
            (block_draw.world_mat[12] - player_x).abs() < 0.35,
            "Shield block should cover the torso, not swing out to the side: {:?}",
            block_draw.world_mat
        );

        let player = sess.world.entities.iter_mut().find(|ent| ent.ref_id == "visitor_01").unwrap();
        let original_position = player.position;
        player.position = [0.0, 0.0, 4.2];
        player.rotation_deg[1] = 0.0;
        sess.camera.yaw = 0.0;
        sess.tdm.smooth_yaw_rad = 0.0;
        sess.tdm.last_written_yaw_deg = 0.0;
        sess.input.on_mouse_right(false);
        sess.input.on_key(KeyCode::KeyW, true);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "jog_fwd");
        sess.input.on_mouse_right(true);
        sess.input.on_key(KeyCode::ShiftLeft, true);
        let stamina = sess.world.player_sp;
        let before = sess.world.entities.iter().find(|ent| ent.ref_id == "visitor_01").unwrap().position;
        sess.step_frame(FIXED_DT);
        let after = sess.world.entities.iter().find(|ent| ent.ref_id == "visitor_01").unwrap().position;
        let speed = (after[0] - before[0]).hypot(after[2] - before[2]) / FIXED_DT;
        assert!(speed > 0.05 && speed <= 1.61, "blocking should move at walking speed, got {speed}");
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "stroll_fwd");
        assert_eq!(sess.anim_players["visitor_01"].prev_clip.as_deref(), Some("jog_fwd"));
        assert!(!sess.player_sprinting);
        assert!(sess.world.player_sp >= stamina, "blocking must not spend sprint stamina");
        sess.input.on_key(KeyCode::KeyW, false);
        sess.input.on_key(KeyCode::KeyA, true);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "stroll_left");
        sess.input.on_key(KeyCode::KeyA, false);
        sess.input.on_key(KeyCode::KeyW, true);
        let after = sess.world.entities.iter().find(|ent| ent.ref_id == "visitor_01").unwrap().position;
        sess.input.on_mouse_right(false);
        sess.step_frame(FIXED_DT);
        let sprint_pos = sess.world.entities.iter().find(|ent| ent.ref_id == "visitor_01").unwrap().position;
        let sprint_speed = (sprint_pos[0] - after[0]).hypot(sprint_pos[2] - after[2]) / FIXED_DT;
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "dash_fwd",
            "speed={sprint_speed}, sprinting={}, stamina={}", sess.player_sprinting, sess.world.player_sp);
        sess.input.on_key(KeyCode::ShiftLeft, false);
        sess.world.entities.iter_mut().find(|ent| ent.ref_id == "visitor_01").unwrap().position = [4.0, 0.0, 6.66];
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["visitor_01"].active_clip, "idle_breathe", "walking into a wall should not jog in place");
        sess.input.on_key(KeyCode::KeyW, false);
        sess.world.entities.iter_mut().find(|ent| ent.ref_id == "visitor_01").unwrap().position = original_position;

        sess.input.on_mouse_right(false);
        for _ in 0..12 {
            sess.step_frame(FIXED_DT);
        }

        // 3. Directional RH attacks on LMB: standing alternates SwipeRight/SwipeLeft, W -> ForwardDiagDown, S -> BackwardUpward, Sprint -> SprintJab
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_hand, EquipHand::Right);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::SwipeRight);
        sess.swing_timer_s = 0.0;

        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::SwipeLeft);
        sess.swing_timer_s = 0.0;

        sess.input.on_key(KeyCode::KeyW, true);
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::ForwardDiagDown);
        sess.input.on_key(KeyCode::KeyW, false);
        sess.swing_timer_s = 0.0;

        sess.input.on_key(KeyCode::KeyS, true);
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::BackwardUpward);
        sess.input.on_key(KeyCode::KeyS, false);
        sess.swing_timer_s = 0.0;

        sess.input.on_key(KeyCode::KeyA, true);
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::SwipeLeft);
        assert_eq!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("attack_rh_swipe_left")
        );
        sess.input.on_key(KeyCode::KeyA, false);
        sess.swing_timer_s = 0.0;

        sess.input.on_key(KeyCode::KeyD, true);
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::SwipeRight);
        assert_eq!(
            sess.anim_players["visitor_01"].overlay_clip.as_deref(),
            Some("attack_rh_swipe_right")
        );
        sess.input.on_key(KeyCode::KeyD, false);
        sess.swing_timer_s = 0.0;

        sess.input.on_key(KeyCode::KeyW, true);
        sess.input.on_key(KeyCode::ShiftLeft, true);
        sess.input.on_mouse_left(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_left(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_kind, MeleeAttackKind::SprintJab);
        sess.input.on_key(KeyCode::ShiftLeft, false);
        sess.input.on_key(KeyCode::KeyW, false);
        sess.swing_timer_s = 0.0;

        // 4. LH weapon swings on RMB and 2H Warhammer blocks on RMB
        sess.hands.equip_to_hand(HandItem::Weapon(sword), EquipHand::Left);
        sess.hands.right = None;
        sess.input.on_mouse_right(true);
        sess.step_frame(FIXED_DT);
        sess.input.on_mouse_right(false);
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.active_swing_hand, EquipHand::Left);
        sess.swing_timer_s = 0.0;

        let hammer = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: "warhammer_display".to_string(),
            base_editor_id: "core:item_runed_warhammer".to_string(),
            mesh_path: "meshes/weapons/runed_warhammer.glb".to_string(),
            slot: EquipSlot::RightHand,
            class: WeaponClass::Long,
            grip_offset: [0.0, -0.35, 0.0],
            grip_euler_deg: [90.0, 0.0, 0.0],
            mass_kg: 5.5,
        };
        sess.hands.equip_to_hand(HandItem::Weapon(hammer), EquipHand::TwoHand);
        assert!(sess.hands.can_block_on_rmb(), "2H melee weapon must block on RMB");
        sess.input.on_mouse_right(true);
        sess.step_frame(FIXED_DT);
        assert!(sess.world.player_block_mitigation > 0.50);
        sess.input.on_mouse_right(false);

        // 5. Bow aiming locks arrow onto camera crosshair (ignoring focused activator) with torso twist + lower-body pivot
        let bow = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: "recurve_bow_display".to_string(),
            base_editor_id: "core:item_recurve_bow".to_string(),
            mesh_path: "meshes/weapons/sanctuary_recurve_bow.glb".to_string(),
            slot: EquipSlot::LeftHand,
            class: WeaponClass::Bow,
            grip_offset: [0.0, 0.0, 0.0],
            grip_euler_deg: [42.0, 0.0, 0.0],
            mass_kg: 1.4,
        };
        sess.hands.equip_to_hand(HandItem::Weapon(bow), EquipHand::TwoHand);
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, 0.0, 3.8];
            p.rotation_deg[1] = 180.0;
        }
        sess.camera.yaw = std::f32::consts::PI; // Facing -Z across pool while Pool Ledge activator is right below/sideways
        sess.camera.pitch = 0.05;
        sess.input.on_mouse_left(true);
        for _ in 0..35 {
            sess.step_frame(FIXED_DT);
        }
        let (_, ndir) = sess.nocked_arrow.expect("nocked_arrow");
        assert!(
            ndir[2] < -0.92 && ndir[1] > -0.15,
            "Bow arrow must point along camera crosshair (-Z), not down at nearby Pool Ledge activator: ndir={ndir:?}"
        );

        // Small camera pan (22 deg): lower body stays planted while torso twists to keep arrow on crosshair
        let base_hip_yaw = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .rotation_deg[1];
        sess.camera.yaw = std::f32::consts::PI + 0.38;
        for _ in 0..10 {
            sess.step_frame(FIXED_DT);
        }
        let hip_after_small = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .rotation_deg[1];
        assert!(
            (hip_after_small - base_hip_yaw).abs() < 2.0,
            "Small aim pan should twist torso without spinning planted hips"
        );
        assert!(
            sess.tdm.bow_aim_yaw_residual_rad.abs() > 0.25,
            "Torso residual yaw should absorb small aim pan"
        );

        // Large camera pan (85 deg): lower body smoothly pivots to follow so spine stays comfortable
        sess.camera.yaw = std::f32::consts::PI + 1.48;
        for _ in 0..45 {
            sess.step_frame(FIXED_DT);
        }
        let hip_after_large = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap()
            .rotation_deg[1];
        assert!(
            (hip_after_large - base_hip_yaw).abs() > 35.0,
            "Large aim pan must pivot lower body to follow crosshair"
        );
        let (_, ndir2) = sess.nocked_arrow.expect("nocked_arrow after pan");
        let (_, sdir2) = sess.camera.sight_ray(
            sess.camera_head_pos(),
            sess.world.cell.bounds_m[0] * 0.5,
        );
        let dot_sight = ndir2[0] * sdir2[0] + ndir2[1] * sdir2[1] + ndir2[2] * sdir2[2];
        assert!(
            dot_sight > 0.94,
            "Arrow must remain locked toward camera crosshair after large pan, dot={dot_sight:.3}"
        );
        sess.input.on_mouse_left(false);
        sess.swing_timer_s = 0.0;

        // 6. Seated 1st-person look-around + zoom out to 3rd-person preserves exact furniture orientation
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [1.2, 0.0, 3.05];
            p.rotation_deg[1] = 180.0;
            p.posture = "sitting_poolside".to_string();
        }
        sess.active_seat_y.insert("visitor_01".to_string(), 0.19);
        sess.active_seat_yaw_deg
            .insert("visitor_01".to_string(), 180.0);
        sess.tdm.smooth_yaw_rad = 180.0f32.to_radians();
        sess.camera.toggle_pov(); // Enter 1st person while seated
        assert!(sess.camera.first_person);
        sess.camera.yaw = std::f32::consts::PI + 1.40; // Look ~80 deg sideways (e.g. toward Sebile)
        for _ in 0..10 {
            sess.step_frame(FIXED_DT);
        }
        sess.camera.apply_scroll(-6.0); // Zoom out to 3rd person
        assert!(!sess.camera.first_person);
        for _ in 0..10 {
            sess.step_frame(FIXED_DT);
        }
        let p_seated = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "visitor_01")
            .unwrap();
        assert_eq!(p_seated.posture, "sitting_poolside");
        assert!(
            (p_seated.rotation_deg[1] - 180.0).abs() < 0.05,
            "Seated actor must remain aligned with furniture after 1st-person look + zoom-out, got {}",
            p_seated.rotation_deg[1]
        );

        // 7. 1st-person head-replacement camera stays ahead of leaned sneaking head/collarbone
        sess.active_seat_y.remove("visitor_01");
        sess.active_seat_yaw_deg.remove("visitor_01");
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, 0.0, 3.5];
            p.posture = "sneaking".to_string();
        }
        sess.input.sneaking = true;
        sess.camera.toggle_pov();
        assert!(sess.camera.is_first_person_view());
        sess.camera.yaw = std::f32::consts::PI; // Facing -Z
        sess.camera.pitch = -1.30; // Steep downward look
        sess.input.on_key(KeyCode::KeyW, true);
        for _ in 0..25 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.on_key(KeyCode::KeyW, false);
        let head_w = sess.actor_head_world["visitor_01"];
        let (eye_1p, _) = sess
            .camera
            .compute_eye_and_target(sess.camera_head_pos(), sess.world.cell.bounds_m[0] * 0.5);
        let fwd_ahead_of_head = head_w[2] - eye_1p[2]; // Facing -Z -> smaller Z is further ahead
        assert!(
            fwd_ahead_of_head > 0.16,
            "1st-person lens must sit strictly in front of sneaking Head bone (got {fwd_ahead_of_head:.3}m, head={head_w:?}, eye={eye_1p:?})"
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn first_person_camera_head_has_no_lateral_strafe_jitter() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_fp_strafe_stability.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        sess.camera.toggle_pov();
        assert!(sess.camera.is_first_person_view());

        sess.input.on_key(KeyCode::KeyD, true);
        for _ in 0..20 {
            sess.step_frame(FIXED_DT);
            let p_pos = sess.current_player_pos();
            let head = sess.camera_head_pos();
            assert!(
                (head[0] - p_pos[0]).abs() < 1e-5 && (head[2] - p_pos[2]).abs() < 1e-5,
                "1st-person camera_head_pos X/Z must match player position without lateral sway (p={p_pos:?}, head={head:?})"
            );
        }
        sess.input.on_key(KeyCode::KeyD, false);
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn first_person_camera_enters_north_alcove_with_player() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_fp_alcove_cam.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        sess.camera.toggle_pov();
        assert!(sess.camera.is_first_person_view());

        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [0.0, 0.08, -8.2];
        }
        sess.camera.yaw = std::f32::consts::PI; // Facing -Z into alcove
        sess.step_frame(FIXED_DT);
        let p_pos = sess.current_player_pos();
        let (eye, _) = sess.camera.compute_eye_and_target(
            sess.camera_head_pos(),
            sess.world.cell.bounds_m[0] * 0.5,
        );
        assert!(
            p_pos[2] < -7.5 && (eye[2] - p_pos[2]).abs() < 0.35,
            "1st-person camera eye must enter North alcove with player (p_z={}, eye_z={})",
            p_pos[2],
            eye[2]
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn arrow_hits_static_pillar_and_spawns_compact_pop() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_arrow_pillar_hit.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // Fire an arrow straight at pillar_nw (-4.9, 1.5, -4.9) from (-3.0, 1.5, -4.9)
        sess.flying_arrows.push(FlyingArrow {
            projectile_id: "core:proj_wooden_arrow".to_string(),
            pos: [-3.0, 1.5, -4.9],
            vel: [-36.0, 0.0, 0.0],
            dir: [-1.0, 0.0, 0.0],
            power: 1.0,
            age_s: 0.0,
            stuck: false,
            recoverable: false,
            recovery_chance: 0.0, // force shatter pop
        });
        sess.pop_bursts.clear();
        for _ in 0..10 {
            sess.step_frame(FIXED_DT);
        }
        assert!(
            sess.flying_arrows.is_empty(),
            "Non-recoverable arrow hitting pillar_nw must shatter and despawn"
        );
        assert!(
            !sess.pop_bursts.is_empty() && sess.pop_bursts[0].scale < 0.45,
            "Arrow impact must spawn compact pop burst (< 0.45), got {:?}",
            sess.pop_bursts.iter().map(|b| b.scale).collect::<Vec<_>>()
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn strafe_clips_keep_pelvis_upright() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_strafe_pelvis_upright.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        let pelvis_idx = sess.assets.skeleton.bone_index("Pelvis").expect("Pelvis");
        for clip_name in ["stroll_left", "stroll_right", "jog_left", "jog_right"] {
            let clip = sess.assets.clips.get(clip_name).expect(clip_name);
            for i in 0..=12 {
                let t = clip.duration_s * (i as f32 / 12.0);
                let pose = sess.assets.skeleton.sample_clip_pose(Some(clip), t);
                let r = pose.local_rot[pelvis_idx];
                // Local up vector (0,1,0) rotated by quaternion r = [x,y,z,w]
                let up_y = 1.0 - 2.0 * (r[0] * r[0] + r[2] * r[2]);
                assert!(
                    up_y > 0.90,
                    "{clip_name} at t={t:.2}s has flipped Pelvis up_y={up_y:.3}"
                );
            }
        }
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn sprint_bump_does_not_ragdoll_sebile() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_sprint_bump_no_ragdoll.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        let seb_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "sebile_01")
            .unwrap()
            .position;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [seb_pos[0], seb_pos[1], seb_pos[2] + 0.45];
        }
        sess.player_sprinting = true;
        sess.bump_cooldown_s = 0.0;
        sess.input.on_key(KeyCode::KeyW, true);
        sess.input.on_key(KeyCode::ShiftLeft, true);
        sess.step_frame(FIXED_DT);
        sess.input.on_key(KeyCode::KeyW, false);
        sess.input.on_key(KeyCode::ShiftLeft, false);

        let seb_ai = sess
            .xpbd
            .actors
            .iter()
            .position(|a| a.ref_id == "sebile_01")
            .unwrap();
        assert!(
            !sess.xpbd.actors[seb_ai].is_ragdolled(),
            "Sprinting bump must not ragdoll Sebile"
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn grabbing_actor_shows_tug_prompt_and_gently_tugs_without_ragdoll() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_actor_gentle_tug.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // Place visitor close in front of Sebile and verify selection shows Tug (not Lift).
        let seb_start = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "sebile_01")
            .unwrap()
            .position;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [seb_start[0], seb_start[1], seb_start[2] + 1.4];
        }
        sess.camera.yaw = std::f32::consts::PI; // Facing -Z toward Sebile
        sess.camera.pitch = -0.05;
        sess.step_frame(FIXED_DT);
        if let Some(focused) = &sess.selection.focused {
            if focused.host_ref_id == "sebile_01" {
                assert_eq!(focused.item_info.as_deref(), Some("Hold F: Tug"));
            }
        }

        // Latch grab onto Sebile's chest and step while walking away to tug her gently.
        let seb_ai = sess
            .xpbd
            .actors
            .iter()
            .position(|a| a.ref_id == "sebile_01")
            .unwrap();
        let chest_b = sess.xpbd.actors[seb_ai].body_indices[2];
        sess.xpbd.grab_tether = Some(oasis_core::xpbd::GrabTether {
            body_idx: chest_b,
            local_anchor: [0.0; 3],
            target_world: [seb_start[0], seb_start[1] + 1.1, seb_start[2] + 1.2],
            compliance: 0.00005,
            damping: 14.0,
        });
        sess.grab_latched = true;
        sess.grab_dist = 1.2;
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [seb_start[0], seb_start[1], seb_start[2] + 2.0];
        }
        sess.camera.yaw = std::f32::consts::PI; // Facing -Z toward Sebile
        for _ in 0..20 {
            sess.step_frame(FIXED_DT);
        }
        let seb_after = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "sebile_01")
            .unwrap()
            .position;
        assert!(
            !sess.xpbd.actors[seb_ai].is_ragdolled(),
            "Gentle tug must not ragdoll Sebile"
        );
        assert!(
            seb_after[2] > seb_start[2] + 0.05,
            "Gentle tug should pull Sebile toward target_world (+Z): start={seb_start:?}, after={seb_after:?}"
        );
        let seb_clip = sess.anim_players["sebile_01"].active_clip.as_str();
        assert!(
            seb_clip == "stroll_fwd" || seb_clip == "wade_fwd",
            "Tugged actor should step with walking locomotion + foot IK, got clip '{seb_clip}'"
        );

        // Moving too far away (> 2.6m) breaks the tug automatically.
        if let Some(p) = sess.world.entities.iter_mut().find(|e| e.ref_id == "visitor_01") {
            p.position = [seb_after[0], seb_after[1], seb_after[2] + 3.5];
        }
        sess.step_frame(FIXED_DT);
        assert!(
            !sess.grab_latched && sess.xpbd.grab_tether.is_none(),
            "Tug must break when player moves too far away"
        );
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn stone_door_stays_sealed_and_blocks_south_wall() {
        let tmp_opak = std::env::temp_dir().join("oasis_test_stone_door_sealed.opak");
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        assert_eq!(rep.record_counts.get("Cell").copied(), Some(1));
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        let door = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "door_interior_castle")
            .expect("door_interior_castle");
        assert!(!door.state_open, "Sanctuary stone door must start sealed");

        let (blocked_xz, floor_y) = sess.xpbd.clamp_chamber_walkable([0.0, 8.2], 0.0, 0.34);
        assert!(
            blocked_xz[1] < 6.7,
            "Sealed South wall & stone door must keep player inside Sanctuary, got z={}",
            blocked_xz[1]
        );
        assert!(floor_y >= 0.0, "Chamber floor_y must stay >= 0.0, got {floor_y}");
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn all_actors_share_poolside_clip_and_splash_particles() {
        let plugins = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins.join("loadorder.yaml");
        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_opak =
            std::env::temp_dir().join(format!("oasis_{}_{}.opak", std::process::id(), tslug));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // 1. Both visitor and Sebile resolve sit_poolside for sitting_poolside
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.anim_players["sebile_01"].active_clip, "sit_poolside");

        // 2. Sebile entering the pool triggers water splash particles & dries while warming hands
        if let Some(s) = sess.world.entities.iter_mut().find(|e| e.ref_id == "sebile_01") {
            s.controller = None;
            s.pending_seat = None;
            s.posture = "wading".to_string();
            s.position = [0.0, -0.45, -1.0];
        }
        sess.step_frame(FIXED_DT);
        assert!(
            sess.world.particles.len() > 0,
            "Sebile entering pool must spawn water splash particles"
        );
        assert!(sess.actor_wade_states["sebile_01"].was_in_pool);

        let heat = crate::behavior::find_nearest_heat_light(&sess.world.lights, [-4.25, 0.0, -4.25], 4.0)
            .expect("lit brazier light");
        if let Some(s) = sess.world.entities.iter_mut().find(|e| e.ref_id == "sebile_01") {
            s.position = [heat[0], 0.0, heat[2] + 1.0];
            s.rotation_deg[1] = 180.0;
            s.posture = "warming_hands".to_string();
            s.material.wetness_ratio = 0.8;
        }
        sess.ground_non_player_actors(FIXED_DT);
        let wet_after = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "sebile_01")
            .unwrap()
            .material
            .wetness_ratio;
        assert!(wet_after < 0.8, "Sebile warming hands near brazier must dry off, got {wet_after}");

        // 3. Brazier core:warm_hands aura applies to standing NPCs within 1.25m, not outside 1.5m,
        // and never applies to menorah candles.
        if let Some(s) = sess.world.entities.iter_mut().find(|e| e.ref_id == "sebile_01") {
            s.position = [heat[0], 0.0, heat[2] + 1.0];
            s.rotation_deg[1] = 180.0;
            s.posture = "standing".to_string();
        }
        sess.ground_non_player_actors(FIXED_DT);
        assert_eq!(
            sess.world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().posture,
            "warming_hands",
            "standing compatible NPC facing lit brazier within 1.25m must warm hands"
        );
        if let Some(s) = sess.world.entities.iter_mut().find(|e| e.ref_id == "sebile_01") {
            s.position = [heat[0], 0.0, heat[2] + 1.8];
        }
        sess.ground_non_player_actors(FIXED_DT);
        assert_eq!(
            sess.world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().posture,
            "standing",
            "warm_hands aura must require tight 1.25m proximity"
        );
        let candle_pos = sess
            .world
            .entities
            .iter()
            .find(|e| e.base_editor_id == "sanctuary:item_candle_menorah")
            .map(|e| e.position)
            .expect("menorah in cell");
        for l in &mut sess.world.lights {
            if l.source_ref_id.contains("candle") {
                l.enabled = true;
            }
        }
        if let Some(s) = sess.world.entities.iter_mut().find(|e| e.ref_id == "sebile_01") {
            s.position = [candle_pos[0], 0.0, candle_pos[2] + 0.8];
            s.rotation_deg[1] = 180.0;
            s.posture = "standing".to_string();
        }
        sess.ground_non_player_actors(FIXED_DT);
        assert_eq!(
            sess.world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().posture,
            "standing",
            "candles must not trigger warm_hands"
        );

        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn party_companion_follow_sandbox_recall_and_custom_data_work() {
        let shipped_core = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins")
            .join("core.oesm");
        assert!(
            shipped_core.join("plugin.yaml").is_file(),
            "Missing {}",
            shipped_core.display()
        );

        let tslug = std::thread::current()
            .name()
            .unwrap_or("t")
            .replace(':', "_");
        let tmp_root = std::env::temp_dir().join(format!(
            "oasis_companion_test_{}_{}",
            std::process::id(),
            tslug
        ));
        let _ = std::fs::remove_dir_all(&tmp_root);
        let test_plugin = tmp_root.join("companion_test.oesp");
        for sub in [
            "data/companions",
            "scripts",
            "records/monsters",
            "records/prefabs",
            "records/objects",
            "records/actors",
            "records/cells",
        ] {
            std::fs::create_dir_all(test_plugin.join(sub)).unwrap();
        }
        #[cfg(unix)]
        std::os::unix::fs::symlink(&shipped_core, tmp_root.join("core.oesm")).unwrap();
        #[cfg(not(unix))]
        panic!("symlink helper expects unix");

        let loadorder = tmp_root.join("loadorder.yaml");
        std::fs::write(
            &loadorder,
            "schema_version: 1\nactive_plugin: companion_test.oesp\nplugins:\n  - path: core.oesm\n    enabled: true\n  - path: companion_test.oesp\n    enabled: true\n",
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("plugin.yaml"),
            "schema_version: 1\nid: companion_test\nkind: plugin\nversion: 0.1.0\nauthor: Test\ndescription: Generic companion verification plugin\nmasters:\n  - core\n",
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("data/companions/lynx.json"),
            r#"{"codename":"astral_lynx","tier":2,"moves":["Arc Bolt","Blink"]}"#,
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("scripts/steward_mind.rhai"),
            r#"
fn on_tick(ctx) {
    ctx.set("state", "neutral");
    ctx.set("procedure", #{ type: "idle" });
}
fn on_dialogue(ctx) {
    let msg = "";
    let raw = ctx.get("player_message");
    if type_of(raw) == "string" { msg = raw; }
    let lower = msg.to_lower();
    ctx.set("state", "socialize");
    ctx.set("special", true);
    ctx.set("procedure", #{ type: "dialogue_converse" });
    if lower.contains("lynx") || lower.contains("companion") {
        ctx.set("speech", "Astral Lynx carries Arcane Resonance in Slot 1.");
    } else {
        ctx.set("speech", "Welcome to Meridian Hall! Ask about your companion.");
    }
}
"#,
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("records/monsters/companion_test_monster_astral_lynx.yaml"),
            r##"record_type: Monster
local_id: 256
editor_id: companion_test:monster_astral_lynx
data:
  display_name: Astral Lynx
  species_kind: spirit_beast
  mesh_path: meshes/architecture/floor_tile_2m.glb
  dimensions_m: [0.55, 0.55, 0.75]
  max_hp: 120.0
  attack_damage: 18.0
  move_speed_mps: 3.4
  accent_hex: "#38BDF8"
  description: Generic test companion unit.
  data_path: data/companions/lynx.json
  companion_slot: 1
  companion_level: 25
  tags: ["Arcane"]
  traits: ["Resonance"]
  stats:
    HP: 120
    SPD: 95
  actions: ["Arc Bolt", "Blink"]
  parts:
    stone:
      material_mg:
        H2O: 3000000
        Bio: 300000
      surface_coat_mg: {}
      pigment_rgb: [0.4, 0.75, 0.96]
"##,
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("records/prefabs/companion_test_prefab_floor.yaml"),
            r#"record_type: Prefab
local_id: 257
editor_id: companion_test:prefab_floor
data:
  display_name: Hall Floor
  building_role: floor
  collision_flags: 64
  tile_span: [8, 5]
  mesh_archetype: floor
  mesh_path: meshes/architecture/floor_tile_2m.glb
  dimensions_m: [20.0, 0.12, 12.5]
  parts:
    stone:
      material_mg:
        Si: 60000000
        Ca: 30000000
      surface_coat_mg: {}
      pigment_rgb: [0.7, 0.75, 0.8]
  activators: []
  scripts: []
"#,
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("records/objects/companion_test_object_desk.yaml"),
            r#"record_type: Object
local_id: 258
editor_id: companion_test:object_desk
data:
  display_name: Reception Desk
  mesh_archetype: desk
  mesh_path: meshes/architecture/wall_segment_2m.glb
  dimensions_m: [3.2, 1.1, 1.0]
  collision_flags: 1
  colliders:
    - offset_m: [0.0, 0.55, 0.0]
      shape:
        kind: box
        half_extents_m: [1.6, 0.55, 0.5]
  parts:
    wood:
      material_mg:
        Bio: 4000000
      surface_coat_mg: {}
      pigment_rgb: [0.3, 0.4, 0.6]
  scripts: []
"#,
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("records/actors/companion_test_actor_steward.yaml"),
            r#"record_type: Actor
local_id: 259
editor_id: companion_test:actor_steward
data:
  display_name: Hall Steward
  archetype: humanoid
  sex: female
  height_m: 1.68
  skeleton_path: meshes/actors/humanoid/skeleton.glb
  anim_rules_path: meshes/actors/humanoid/animations/replacer_rules.yaml
  skin_albedo_path: textures/actors/humanoid/female_skin_albedo.png
  body_meshes:
    body: meshes/actors/humanoid/female_body.glb
    head: meshes/actors/humanoid/female_head.glb
  body_parts:
    body:
      material_mg:
        Bio: 44000000
        Ca: 3200000
        H2O: 11000000
      surface_coat_mg: {}
      pigment_rgb: [0.95, 0.86, 0.84]
    head:
      material_mg:
        Bio: 4200000
      surface_coat_mg: {}
      pigment_rgb: [0.95, 0.86, 0.84]
  mind:
    controller: program
    program_id: hall_steward
    default_posture: standing
  scripts:
    - id: companion_test:steward_mind
      params: {}
"#,
        )
        .unwrap();
        std::fs::write(
            test_plugin.join("records/cells/companion_test_cell_hall.yaml"),
            r#"record_type: Cell
local_id: 260
editor_id: companion_test:cell_hall
data:
  display_name: Meridian Hall
  interior: true
  ambient_temp_k: 294.15
  bounds_m: [20.0, 6.0, 12.5]
  placed_refs:
    - ref_id: floor_01
      base: companion_test:prefab_floor
      position: [0.0, -0.12, 0.0]
      rotation_deg: [0.0, 0.0, 0.0]
      scale: 1.0
      disabled: false
      plane: 0
      is_roof: false
      state_open: false
    - ref_id: desk_01
      base: companion_test:object_desk
      position: [2.0, 0.0, 1.5]
      rotation_deg: [0.0, 0.0, 0.0]
      scale: 1.0
      disabled: false
      plane: 0
      is_roof: false
      state_open: false
    - ref_id: steward_01
      base: companion_test:actor_steward
      position: [-0.5, 0.0, 1.5]
      rotation_deg: [0.0, 0.0, 0.0]
      scale: 1.0
      posture: standing
    - ref_id: visitor_01
      base: core:actor_visitor
      position: [-0.5, 0.0, 4.0]
      rotation_deg: [0.0, 180.0, 0.0]
      scale: 1.0
      posture: standing
"#,
        )
        .unwrap();

        let tmp_opak = tmp_root.join("test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);

        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "companion_test:cell_hall",
            "http://127.0.0.1:9".to_string(),
        )
        .expect("GameSession::new companion_test:cell_hall");

        // 1. Non-Sanctuary rectangular bounds, Box obstacle, and empty fantasy starter inventory
        assert!(sess.ammo_inventory.is_empty());
        assert!(sess.consumable_inventory.is_empty());
        assert!(sess.known_spells.is_empty());
        assert!(sess.tween_ui.quick_slots.iter().all(|s| s.is_none()));
        assert_eq!(sess.world.cell.bounds_m, [20.0, 6.0, 12.5]);
        assert!(!sess.xpbd.sanctuary_alcoves);
        let (blocked_xz, _) = sess.xpbd.clamp_chamber_walkable([0.0, 8.0], 0.0, 0.34);
        assert!(blocked_xz[1] < 6.25);
        assert!(sess.xpbd.static_obstacles.iter().any(|o| matches!(
            o,
            oasis_core::xpbd::StaticObstacle::Box { center, .. }
                if (center[0] - 2.0).abs() < 0.3 && (center[2] - 1.5).abs() < 0.3
        )));

        // 2. Attendant dialogue works via Rhai on_dialogue
        sess.behavior
            .open_dialogue(&sess.world, "steward_01", "http://127.0.0.1:9");
        assert!(sess.behavior.dialogue.active_speech.contains("Meridian Hall"));
        sess.behavior.dialogue.input_buf = "tell me about my companion".to_string();
        sess.behavior
            .submit_player_message(&mut sess.world, "http://127.0.0.1:9");
        assert!(sess.behavior.dialogue.active_speech.contains("Astral Lynx"));
        sess.behavior.close_dialogue();

        // 3. Generic Slot 1 companion, custom JSON payload, Follow & [P] cycling
        assert_eq!(sess.world.player_party.len(), 1);
        let slot1 = &sess.world.player_party[0];
        assert_eq!(slot1.slot, 1);
        assert_eq!(slot1.unit_id, "astral_lynx");
        assert_eq!(slot1.display_name, "Astral Lynx");
        assert_eq!(slot1.level, Some(25));
        assert_eq!(slot1.tags, vec!["Arcane".to_string()]);
        assert_eq!(slot1.traits, vec!["Resonance".to_string()]);
        assert_eq!(slot1.stats.get("HP").copied(), Some(120));
        assert_eq!(slot1.stats.get("SPD").copied(), Some(95));
        assert_eq!(
            slot1.custom_data.as_ref().and_then(|v| v["tier"].as_i64()),
            Some(2)
        );
        assert_eq!(slot1.companion_mode, oasis_sim::CompanionMode::Follow);
        assert_eq!(slot1.summoned_ref_id.as_deref(), Some("companion_astral_lynx_01"));

        let player_start = sess.current_player_pos();
        let comp_start = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "companion_astral_lynx_01")
            .expect("companion_astral_lynx_01")
            .position;
        sess.input.on_key(KeyCode::KeyD, true);
        for _ in 0..75 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.on_key(KeyCode::KeyD, false);
        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        let player_after = sess.current_player_pos();
        let player_moved = ((player_after[0] - player_start[0]).powi(2)
            + (player_after[2] - player_start[2]).powi(2))
        .sqrt();
        assert!(player_moved > 1.2);
        let comp_follow = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "companion_astral_lynx_01")
            .expect("companion_astral_lynx_01")
            .position;
        let dist_before = ((comp_start[0] - player_after[0]).powi(2)
            + (comp_start[2] - player_after[2]).powi(2))
        .sqrt();
        let dist_after = ((comp_follow[0] - player_after[0]).powi(2)
            + (comp_follow[2] - player_after[2]).powi(2))
        .sqrt();
        assert!(dist_after < dist_before);

        let press_p = |s: &mut GameSession| {
            s.input.on_key(KeyCode::KeyP, true);
            s.step_frame(FIXED_DT);
            s.input.on_key(KeyCode::KeyP, false);
        };
        press_p(&mut sess);
        assert_eq!(
            sess.world.player_party[0].companion_mode,
            oasis_sim::CompanionMode::Sandbox
        );
        for _ in 0..45 {
            sess.step_frame(FIXED_DT);
        }
        let comp_sandbox = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "companion_astral_lynx_01")
            .expect("companion in sandbox")
            .position;
        assert!(comp_sandbox[0].abs() <= 10.0 && comp_sandbox[2].abs() <= 6.25);

        press_p(&mut sess);
        assert!(sess.world.player_party[0].summoned_ref_id.is_none());
        assert!(!sess.world.entities.iter().any(|e| e.ref_id == "companion_astral_lynx_01"));

        press_p(&mut sess);
        assert_eq!(
            sess.world.player_party[0].companion_mode,
            oasis_sim::CompanionMode::Follow
        );
        assert_eq!(
            sess.world.player_party[0].summoned_ref_id.as_deref(),
            Some("companion_astral_lynx_01")
        );
        assert!(sess.world.entities.iter().any(|e| e.ref_id == "companion_astral_lynx_01"));

        let _ = std::fs::remove_dir_all(&tmp_root);
    }
}
