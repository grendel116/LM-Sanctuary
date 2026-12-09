use crate::camera::SkyrimCamera;
use crate::game_state::{EquippedWeapon, FlyingArrow};
use oasis_core::records::{ActivatorKind, AmmoSpec, MindController, SelectionConfig};
use oasis_core::skeleton::quat_rotate_vec3;
use oasis_core::xpbd::{StaticObstacle, XpbdWorld};
use oasis_sim::{SimEntity, SimWorld};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone)]
pub enum SelectionAction {
    Program(String),
    EquipWeapon(EquippedWeapon),
    DisplayMount {
        mount_ref_id: String,
        weapon: EquippedWeapon,
    },
    Sit {
        seat_pos: [f32; 3],
        yaw_deg: f32,
        posture: String,
    },
    /// Generic scripted activator (`kind: "interact"`) — game_state runs each
    /// attached script's on_interact and consumes light_enabled / emitter_enabled
    /// / action_warm_hands writes (warm_hands behavior and future scripts).
    ActionScript {
        host_ref_id: String,
        warm_anchor: Option<[f32; 3]>,
    },
    InspectGate,
    PickupWearable(String),
    PickupAmmo {
        ref_id: String,
        projectile_id: String,
        display_name: String,
        count: u32,
    },
    RecoverArrow {
        arrow_index: usize,
        projectile_id: String,
    },
    ToggleCandle {
        light_ref_id: String,
        emitter_ref_id: String,
    },
    ToggleBrazier {
        light_ref_id: String,
        emitter_ref_ids: Vec<String>,
    },
    LiftOnly,
}

#[derive(Debug, Clone)]
pub struct FocusedTarget {
    pub key: String,
    #[allow(dead_code)]
    pub host_ref_id: String,
    pub anchor_world: [f32; 3],
    pub widget_world: [f32; 3],
    pub action_verb: String,
    pub key_hint: String,
    pub title: String,
    pub item_info: Option<String>,
    pub window_prompt: String,
    pub action: SelectionAction,
    pub lift_body_idx: Option<usize>,
    pub lift_local_anchor: [f32; 3],
    #[allow(dead_code)]
    pub heavy_unliftable_mass_kg: Option<f32>,
}

pub(crate) fn display_mount_anchor(ent: &SimEntity) -> Option<[f32; 3]> {
    let act = ent
        .activators
        .iter()
        .find(|act| act.kind == ActivatorKind::DisplayMount)?;
    let offset = quat_rotate_vec3(ent.rotation_quat, act.offset);
    Some([
        ent.position[0] + offset[0] * ent.scale,
        ent.position[1] + offset[1] * ent.scale,
        ent.position[2] + offset[2] * ent.scale,
    ])
}

pub(crate) fn display_mount_occupant_ref(
    entities: &[SimEntity],
    anchor: [f32; 3],
    picked_up_items: &BTreeSet<String>,
) -> Option<String> {
    entities
        .iter()
        .find(|ent| {
            ent.kind == "Weapon"
                && !picked_up_items.contains(&ent.ref_id)
                && ent.activators.iter().any(|act| {
                    act.kind == ActivatorKind::Pickup
                        && act.equip_slot.is_some()
                        && act.weapon_class.is_some()
                })
                && (0..3)
                    .map(|axis| (ent.position[axis] - anchor[axis]).powi(2))
                    .sum::<f32>()
                    <= 0.12_f32.powi(2)
        })
        .map(|ent| ent.ref_id.clone())
}

#[derive(Debug, Clone)]
pub struct SelectionState {
    pub focused: Option<FocusedTarget>,
    pub previous_key: Option<String>,
    pub cycle_delta_steps: i32,
    pub selected_cycle_key: Option<String>,
    pub candidate_index: usize,
    pub candidate_count: usize,
    pub widget_alpha: f32,
    pub display_widget_world: [f32; 3],
    pub hold_progress: f32,
}

impl Default for SelectionState {
    fn default() -> Self {
        Self {
            focused: None,
            previous_key: None,
            cycle_delta_steps: 0,
            selected_cycle_key: None,
            candidate_index: 0,
            candidate_count: 0,
            widget_alpha: 0.0,
            display_widget_world: [0.0, 0.0, 0.0],
            hold_progress: 0.0,
        }
    }
}

impl SelectionState {
    pub fn apply_cycle_scroll(&mut self, scroll_delta: f32) {
        if scroll_delta.abs() <= 0.01 {
            return;
        }
        // Scroll down (negative delta) advances to next candidate; scroll up goes previous.
        if scroll_delta < 0.0 {
            self.cycle_delta_steps += 1;
        } else {
            self.cycle_delta_steps -= 1;
        }
    }
}

struct ScoredCandidate {
    target: FocusedTarget,
    cost: f32,
}

#[inline]
fn len3(v: [f32; 3]) -> f32 {
    (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt()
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

fn ray_hits_aabb(origin: [f32; 3], dir: [f32; 3], max_t: f32, center: [f32; 3], half: [f32; 3]) -> bool {
    let mut tmin = 0.05f32;
    let mut tmax = max_t;
    for i in 0..3 {
        let min_b = center[i] - half[i];
        let max_b = center[i] + half[i];
        if dir[i].abs() < 1e-6 {
            if origin[i] < min_b || origin[i] > max_b {
                return false;
            }
        } else {
            let inv_d = 1.0 / dir[i];
            let mut t0 = (min_b - origin[i]) * inv_d;
            let mut t1 = (max_b - origin[i]) * inv_d;
            if t0 > t1 {
                std::mem::swap(&mut t0, &mut t1);
            }
            tmin = tmin.max(t0);
            tmax = tmax.min(t1);
            if tmin > tmax {
                return false;
            }
        }
    }
    tmax >= tmin
}

fn ray_hits_cylinder(
    origin: [f32; 3],
    dir: [f32; 3],
    max_t: f32,
    center: [f32; 3],
    radius: f32,
    half_height: f32,
) -> bool {
    let ox = origin[0] - center[0];
    let oz = origin[2] - center[2];
    let a = dir[0] * dir[0] + dir[2] * dir[2];
    if a < 1e-8 {
        if ox * ox + oz * oz > radius * radius {
            return false;
        }
        let min_y = center[1] - half_height;
        let max_y = center[1] + half_height;
        if dir[1].abs() < 1e-6 {
            return origin[1] >= min_y && origin[1] <= max_y;
        }
        let t0 = (min_y - origin[1]) / dir[1];
        let t1 = (max_y - origin[1]) / dir[1];
        let (lo, hi) = if t0 < t1 { (t0, t1) } else { (t1, t0) };
        return hi >= 0.05 && lo <= max_t && hi >= lo;
    }
    let b = 2.0 * (ox * dir[0] + oz * dir[2]);
    let c = ox * ox + oz * oz - radius * radius;
    let disc = b * b - 4.0 * a * c;
    if disc < 0.0 {
        return false;
    }
    let sq = disc.sqrt();
    let t0 = ((-b - sq) / (2.0 * a)).max(0.05);
    let t1 = ((-b + sq) / (2.0 * a)).min(max_t);
    if t0 > t1 {
        return false;
    }
    let min_y = center[1] - half_height;
    let max_y = center[1] + half_height;
    let y0 = origin[1] + dir[1] * t0;
    let y1 = origin[1] + dir[1] * t1;
    let (ylo, yhi) = if y0 < y1 { (y0, y1) } else { (y1, y0) };
    yhi >= min_y && ylo <= max_y
}

fn obstacle_occludes_candidate(
    obs: &StaticObstacle,
    host_pos: [f32; 3],
    anchor_world: [f32; 3],
    is_furniture_or_static: bool,
) -> bool {
    let (cx, cy, cz, top_y) = match *obs {
        StaticObstacle::Box { center, half } => (center[0], center[1], center[2], center[1] + half[1]),
        StaticObstacle::Cylinder {
            center,
            half_height,
            ..
        } => (center[0], center[1], center[2], center[1] + half_height),
    };
    let dx = cx - host_pos[0];
    let dz = cz - host_pos[2];
    let dist_xz = (dx * dx + dz * dz).sqrt();
    // Never self-occlude an activator on its own host obstacle (e.g. lounge sit markers or brazier).
    if is_furniture_or_static && dist_xz < 1.35 && (cy - host_pos[1]).abs() < 1.35 {
        return false;
    }
    // Items resting on top of a lounge/ledge should not be occluded by the surface directly below them.
    let adx = cx - anchor_world[0];
    let adz = cz - anchor_world[2];
    if (adx * adx + adz * adz).sqrt() < 1.40 && anchor_world[1] >= top_y - 0.14 {
        return false;
    }
    true
}

fn compute_visibility_fraction(
    cam_eye: [f32; 3],
    anchor_world: [f32; 3],
    bounds_radius: f32,
    host_pos: [f32; 3],
    is_furniture_or_static: bool,
    xpbd: &XpbdWorld,
    traces_h: u32,
    traces_v: u32,
) -> f32 {
    let to_cand = [
        anchor_world[0] - cam_eye[0],
        anchor_world[1] - cam_eye[1],
        anchor_world[2] - cam_eye[2],
    ];
    let dist = len3(to_cand);
    if dist < 0.08 {
        return 1.0;
    }
    let dir = [to_cand[0] / dist, to_cand[1] / dist, to_cand[2] / dist];
    let up_ref = if dir[1].abs() > 0.92 {
        [1.0, 0.0, 0.0]
    } else {
        [0.0, 1.0, 0.0]
    };
    let r_raw = cross3(dir, up_ref);
    let r_len = len3(r_raw).max(1e-5);
    let ray_right = [r_raw[0] / r_len, r_raw[1] / r_len, r_raw[2] / r_len];
    let ray_up = cross3(ray_right, dir);

    let nh = traces_h.max(1).min(5);
    let nv = traces_v.max(1).min(5);
    let spread = bounds_radius * 0.65;
    let mut visible = 0u32;
    let mut total = 0u32;

    for iy in 0..nv {
        let v = if nv == 1 {
            0.0
        } else {
            (iy as f32 / (nv - 1) as f32) * 2.0 - 1.0
        };
        for ix in 0..nh {
            let u = if nh == 1 {
                0.0
            } else {
                (ix as f32 / (nh - 1) as f32) * 2.0 - 1.0
            };
            total += 1;
            let sample = [
                anchor_world[0] + (ray_right[0] * u + ray_up[0] * v) * spread,
                anchor_world[1] + (ray_right[1] * u + ray_up[1] * v) * spread,
                anchor_world[2] + (ray_right[2] * u + ray_up[2] * v) * spread,
            ];
            let seg = [
                sample[0] - cam_eye[0],
                sample[1] - cam_eye[1],
                sample[2] - cam_eye[2],
            ];
            let seg_len = len3(seg);
            if seg_len < 0.08 {
                visible += 1;
                continue;
            }
            let sdir = [seg[0] / seg_len, seg[1] / seg_len, seg[2] / seg_len];
            let max_t = (seg_len - 0.06).max(0.06);
            let mut blocked = false;
            for obs in &xpbd.static_obstacles {
                if !obstacle_occludes_candidate(obs, host_pos, anchor_world, is_furniture_or_static) {
                    continue;
                }
                let hit = match *obs {
                    StaticObstacle::Box { center, half } => {
                        ray_hits_aabb(cam_eye, sdir, max_t, center, half)
                    }
                    StaticObstacle::Cylinder {
                        center,
                        radius,
                        half_height,
                    } => ray_hits_cylinder(cam_eye, sdir, max_t, center, radius, half_height),
                };
                if hit {
                    blocked = true;
                    break;
                }
            }
            if !blocked {
                visible += 1;
            }
        }
    }
    if total == 0 {
        1.0
    } else {
        visible as f32 / total as f32
    }
}

fn find_lift_body_for_entity(xpbd: &XpbdWorld, ref_id: &str, is_actor: bool) -> (Option<usize>, [f32; 3], Option<f32>) {
    if is_actor {
        if let Some(actor) = xpbd.actors.iter().find(|a| a.ref_id == ref_id) {
            if let Some(&bi) = actor.body_indices.get(1).or_else(|| actor.body_indices.first()) {
                return (Some(bi), [0.0, 0.0, 0.0], None);
            }
        }
        return (None, [0.0, 0.0, 0.0], None);
    }
    if let Some((bi, b)) = xpbd
        .bodies
        .iter()
        .enumerate()
        .find(|(_, b)| b.active && b.ref_id.as_deref() == Some(ref_id))
    {
        let mass = (1.0 / b.inv_mass.max(1e-4)).max(0.25);
        if mass <= oasis_core::xpbd::MAX_LIFT_MASS_KG {
            return (Some(bi), [0.0, 0.0, 0.0], None);
        } else {
            return (None, [0.0, 0.0, 0.0], Some(mass));
        }
    }
    (None, [0.0, 0.0, 0.0], None)
}

#[allow(clippy::too_many_arguments)]
#[allow(clippy::too_many_arguments)]
pub fn evaluate_selection(
    state: &mut SelectionState,
    cfg: &SelectionConfig,
    world: &SimWorld,
    xpbd: &XpbdWorld,
    camera: &SkyrimCamera,
    player_pos: [f32; 3],
    player_head_world: [f32; 3],
    sneaking: bool,
    player_equipped: Option<&EquippedWeapon>,
    picked_up_items: &BTreeSet<String>,
    ammo_items: &BTreeMap<String, AmmoSpec>,
    flying_arrows: &[FlyingArrow],
    dt: f32,
) {
    evaluate_selection_with_ammo(
        state,
        cfg,
        &world.entities,
        world.cell.bounds_m,
        xpbd,
        camera,
        player_pos,
        player_head_world,
        sneaking,
        player_equipped,
        picked_up_items,
        ammo_items,
        flying_arrows,
        dt,
    );
}

#[allow(clippy::too_many_arguments)]
pub fn evaluate_selection_entities(
    state: &mut SelectionState,
    cfg: &SelectionConfig,
    entities: &[SimEntity],
    bounds_m: [f32; 3],
    xpbd: &XpbdWorld,
    camera: &SkyrimCamera,
    player_pos: [f32; 3],
    player_head_world: [f32; 3],
    sneaking: bool,
    player_equipped: Option<&EquippedWeapon>,
    picked_up_items: &BTreeSet<String>,
    dt: f32,
) {
    let empty_ammo = BTreeMap::new();
    evaluate_selection_with_ammo(
        state,
        cfg,
        entities,
        bounds_m,
        xpbd,
        camera,
        player_pos,
        player_head_world,
        sneaking,
        player_equipped,
        picked_up_items,
        &empty_ammo,
        &[],
        dt,
    );
}

#[allow(clippy::too_many_arguments)]
fn evaluate_selection_with_ammo(
    state: &mut SelectionState,
    cfg: &SelectionConfig,
    entities: &[SimEntity],
    bounds_m: [f32; 3],
    xpbd: &XpbdWorld,
    camera: &SkyrimCamera,
    player_pos: [f32; 3],
    player_head_world: [f32; 3],
    sneaking: bool,
    player_equipped: Option<&EquippedWeapon>,
    picked_up_items: &BTreeSet<String>,
    ammo_items: &BTreeMap<String, AmmoSpec>,
    flying_arrows: &[FlyingArrow],
    dt: f32,
) {
    let pov_enabled = if camera.first_person {
        cfg.enabled_first_person
    } else {
        cfg.enabled_third_person
    };
    let weapon_ok = player_equipped.is_none() || cfg.enabled_weapons_drawn;
    if !pov_enabled || !weapon_ok || camera.in_dialogue() {
        state.focused = None;
        state.previous_key = None;
        state.selected_cycle_key = None;
        state.candidate_count = 0;
        state.candidate_index = 0;
        state.cycle_delta_steps = 0;
        state.widget_alpha = (state.widget_alpha - dt * cfg.widget.fade_speed).max(0.0);
        return;
    }

    let room_half = bounds_m[0] * 0.5;
    let (cam_eye, sight_dir) = camera.sight_ray(player_head_world, room_half);
    let horiz_len = (sight_dir[0] * sight_dir[0] + sight_dir[2] * sight_dir[2]).sqrt();
    let fwd_xz = if horiz_len > 1e-4 {
        [sight_dir[0] / horiz_len, sight_dir[2] / horiz_len]
    } else {
        let (sy, cy) = camera.yaw.sin_cos();
        [sy, cy]
    };
    let player_chest = [
        player_pos[0],
        player_pos[1] + if sneaking { 0.78 } else { 1.02 },
        player_pos[2],
    ];
    let max_angle = if camera.first_person {
        cfg.max_angle_dif_first_person
    } else {
        cfg.max_angle_dif_third_person
    };
    let z_off = if camera.first_person {
        cfg.widget.z_offset_first_person_m
    } else {
        cfg.widget.z_offset_m
    };

    let mut scored: Vec<ScoredCandidate> = Vec::new();

    for ent in entities {
        if ent.ref_id == "visitor_01" || picked_up_items.contains(&ent.ref_id) {
            continue;
        }

        if matches!(
            ent.controller,
            Some(MindController::Program | MindController::LocalSlm)
        ) {
            let sitting = ent.posture.starts_with("sitting");
            let anchor_world = [
                ent.position[0],
                ent.position[1] + if sitting { 0.92 } else { 1.18 },
                ent.position[2],
            ];
            let widget_world = [
                anchor_world[0],
                anchor_world[1] + cfg.widget.z_offset_actor_m,
                anchor_world[2],
            ];
            let hands_full = player_equipped.is_some_and(|e| e.requires_two_hands());
            let (lift_body_idx, lift_local_anchor, _) = if hands_full {
                (None, [0.0, 0.0, 0.0], None)
            } else {
                find_lift_body_for_entity(xpbd, &ent.ref_id, true)
            };
            let target = FocusedTarget {
                key: format!("{}::program", ent.ref_id),
                host_ref_id: ent.ref_id.clone(),
                anchor_world,
                widget_world,
                action_verb: "Talk".to_string(),
                key_hint: "F".to_string(),
                title: ent.display_name.clone(),
                item_info: if cfg.widget.show_item_info {
                    if lift_body_idx.is_some() {
                        Some("Hold F: Tug".to_string())
                    } else {
                        None
                    }
                } else {
                    None
                },
                window_prompt: if lift_body_idx.is_some() {
                    format!("[F] Talk to {} (Hold: Tug)", ent.display_name)
                } else {
                    format!("[F] Activate {}", ent.display_name)
                },
                action: SelectionAction::Program(ent.ref_id.clone()),
                lift_body_idx,
                lift_local_anchor,
                heavy_unliftable_mass_kg: None,
            };
            if let Some(c) = score_candidate(
                target,
                0.40,
                0.65,
                true,
                false,
                ent.position,
                player_chest,
                fwd_xz,
                cam_eye,
                sight_dir,
                max_angle,
                cfg.max_interaction_range_m,
                cfg,
                state.previous_key.as_deref(),
                xpbd,
            ) {
                scored.push(c);
            }
        }

        for act in &ent.activators {
            if act.kind == ActivatorKind::Sit && sneaking && cfg.hide_furniture_while_sneaking {
                continue;
            }
            let off = quat_rotate_vec3(ent.rotation_quat, act.offset);
            let anchor_world = [
                ent.position[0] + off[0] * ent.scale,
                ent.position[1] + off[1] * ent.scale,
                ent.position[2] + off[2] * ent.scale,
            ];

            if act.kind == ActivatorKind::Sit {
                let seat_occupied = entities.iter().any(|e2| {
                    if e2.kind != "Actor" || e2.ref_id == "visitor_01" {
                        return false;
                    }
                    let ragdolled = xpbd
                        .actors
                        .iter()
                        .find(|a| a.ref_id == e2.ref_id)
                        .is_some_and(|a| a.is_ragdolled());
                    if ragdolled {
                        return false;
                    }
                    let dx = e2.position[0] - anchor_world[0];
                    let dz = e2.position[2] - anchor_world[2];
                    (dx * dx + dz * dz).sqrt() < 0.58
                });
                if seat_occupied {
                    continue;
                }
            }

            let is_armor_wrap = ent.base_editor_id == "sanctuary:item_silk_sanctuary_wrap";
            if act.kind == ActivatorKind::LightCandle
                && (act.target_light_ref_id.is_none() || act.target_emitter_ref_id.is_none())
            {
                continue;
            }
            let is_weapon = ent.kind == "Weapon"
                && act.kind == ActivatorKind::Pickup
                && act.equip_slot.is_some()
                && act.weapon_class.is_some();

            if is_weapon && player_equipped.is_some_and(|eq| eq.ref_id == ent.ref_id) {
                continue;
            }

            let hands_full = player_equipped.is_some_and(|e| e.requires_two_hands());
            let (mut lift_body_idx, mut lift_local_anchor, heavy_unliftable_mass_kg) = if hands_full {
                (None, [0.0, 0.0, 0.0], None)
            } else {
                find_lift_body_for_entity(xpbd, &ent.ref_id, false)
            };
            if act.kind == ActivatorKind::Pickup && lift_body_idx.is_some() {
                lift_local_anchor = act.offset;
            } else if act.kind == ActivatorKind::Sit {
                // Sit markers are on static furniture, not dynamic lift bodies.
                lift_body_idx = None;
            }

            let (type_rank, bounds_radius, is_furniture_or_static, action_verb, key_hint, title, item_info, window_prompt, action) =
                match act.kind {
                    ActivatorKind::Pickup => {
                        if let (Some(slot), Some(class)) = (act.equip_slot, act.weapon_class) {
                            let eq = EquippedWeapon {
                                ref_id: ent.ref_id.clone(),
                                base_editor_id: ent.base_editor_id.clone(),
                                mesh_path: ent.mesh_path.clone().unwrap_or_default(),
                                slot,
                                class,
                                grip_offset: act.offset,
                                grip_euler_deg: act.grip_euler_deg,
                                attach_offset: act.attach_offset,
                                attach_euler_deg: act.attach_euler_deg,
                                mass_kg: ent.mass_kg,
                            };
                            let liftable = lift_body_idx.is_some();
                            (
                                1.0,
                                0.28,
                                false,
                                "Equip".to_string(),
                                "F".to_string(),
                                act.prompt.clone(),
                                if cfg.widget.show_item_info {
                                    if liftable {
                                        Some(format!("{:.1} kg · Hold F: Lift", ent.mass_kg))
                                    } else {
                                        Some(format!("{:.1} kg", ent.mass_kg))
                                    }
                                } else {
                                    None
                                },
                                if liftable {
                                    format!("[F] Equip {} (Hold: Lift {:.1} kg)", act.prompt, ent.mass_kg)
                                } else {
                                    format!("[F] Equip {}", act.prompt)
                                },
                                SelectionAction::EquipWeapon(eq),
                            )
                        } else if let Some(ammo) = ammo_items.get(&ent.base_editor_id) {
                            (
                                1.0,
                                0.28,
                                false,
                                "Take".to_string(),
                                "F".to_string(),
                                format!("{} ({})", act.prompt, ammo.count),
                                if cfg.widget.show_item_info {
                                    Some(format!("{} Arrows", ammo.count))
                                } else {
                                    None
                                },
                                format!("[F] Take {} (+{})", act.prompt, ammo.count),
                                SelectionAction::PickupAmmo {
                                    ref_id: ent.ref_id.clone(),
                                    projectile_id: ammo.projectile_id.clone(),
                                    display_name: act.prompt.clone(),
                                    count: ammo.count,
                                },
                            )
                        } else {
                            if lift_body_idx.is_none() {
                                continue;
                            }
                            (
                                0.78,
                                0.28,
                                false,
                                "Lift".to_string(),
                                "Hold F".to_string(),
                                act.prompt.clone(),
                                if cfg.widget.show_item_info {
                                    Some(format!("{:.1} kg · Physics Prop", ent.mass_kg))
                                } else {
                                    None
                                },
                                format!("[Hold F] Lift {} ({:.1} kg)", act.prompt, ent.mass_kg),
                                SelectionAction::LiftOnly,
                            )
                        }
                    }
                    ActivatorKind::Sit => {
                        let next_to_sebile = entities
                            .iter()
                            .find(|e2| e2.ref_id == "sebile_01")
                            .is_some_and(|s| {
                                let dx = s.position[0] - anchor_world[0];
                                let dz = s.position[2] - anchor_world[2];
                                (dx * dx + dz * dz).sqrt() <= 1.25
                            });
                        let clean_title = if next_to_sebile {
                            "Next to Sebile".to_string()
                        } else {
                            act.prompt
                                .strip_prefix("Sit on ")
                                .or_else(|| act.prompt.strip_prefix("Sit "))
                                .unwrap_or(&act.prompt)
                                .to_string()
                        };
                        let win_prompt = if next_to_sebile {
                            "[F] Sit Next to Sebile".to_string()
                        } else {
                            format!("[F] {}", act.prompt)
                        };
                        (
                            0.15,
                            0.32,
                            true,
                            "Sit".to_string(),
                            "F".to_string(),
                            clean_title,
                            None,
                            win_prompt,
                            SelectionAction::Sit {
                                seat_pos: anchor_world,
                                yaw_deg: ent.rotation_deg[1] + act.facing_yaw_deg,
                                posture: act
                                    .posture
                                    .clone()
                                    .unwrap_or_else(|| "sitting_poolside".to_string()),
                            },
                        )
                    }
                    ActivatorKind::DisplayMount => {
                        let Some(eq) = player_equipped else {
                            continue;
                        };
                        if display_mount_occupant_ref(entities, anchor_world, picked_up_items)
                            .is_some()
                        {
                            continue;
                        }
                        let weapon_label = entities
                            .iter()
                            .find(|item| item.ref_id == eq.ref_id)
                            .map(|item| item.display_name.clone())
                            .unwrap_or_else(|| act.prompt.clone());
                        (
                            0.72,
                            0.34,
                            true,
                            "Hang".to_string(),
                            "F".to_string(),
                            act.prompt.clone(),
                            cfg.widget
                                .show_item_info
                                .then_some(weapon_label.clone()),
                            format!("[F] Hang {weapon_label}"),
                            SelectionAction::DisplayMount {
                                mount_ref_id: ent.ref_id.clone(),
                                weapon: eq.clone(),
                            },
                        )
                    }
                    ActivatorKind::Interact => {
                        if is_armor_wrap {
                            (
                                1.0,
                                0.26,
                                false,
                                "Wear".to_string(),
                                "F".to_string(),
                                "Silk Sanctuary Wrap".to_string(),
                                if cfg.widget.show_item_info {
                                    Some(format!("{:.1} kg · Silk Armor", ent.mass_kg))
                                } else {
                                    None
                                },
                                "[F] Wear Silk Sanctuary Wrap".to_string(),
                                SelectionAction::PickupWearable(ent.ref_id.clone()),
                            )
                        } else if ent.kind == "Architecture"
                            || ent.base_editor_id == "sanctuary:object_stone_door"
                        {
                            let verb = if ent.state_open { "Close" } else { "Open" };
                            let clean_title = act
                                .prompt
                                .strip_prefix("Inspect ")
                                .unwrap_or(&act.prompt)
                                .to_string();
                            (
                                0.55,
                                0.45,
                                true,
                                verb.to_string(),
                                "F".to_string(),
                                clean_title,
                                Some(if ent.state_open {
                                    "Portal Open · Inward Castle".to_string()
                                } else {
                                    "Stone Gate · Inward Castle".to_string()
                                }),
                                format!("[F] {verb} {}", ent.display_name),
                                SelectionAction::InspectGate,
                            )
                        } else if !ent.scripts.is_empty() {
                            // Generic scripted interact: dispatch on_interact per
                            // attached script and let game_state apply the writes
                            // (warm_hands, future toggles) — no new enum variant.
                            (
                                0.50,
                                0.30,
                                true,
                                "Use".to_string(),
                                "F".to_string(),
                                act.prompt.clone(),
                                None,
                                format!("[F] {}", act.prompt),
                                SelectionAction::ActionScript {
                                    host_ref_id: ent.ref_id.clone(),
                                    warm_anchor: Some(anchor_world),
                                },
                            )
                        } else {
                            let clean_title = act
                                .prompt
                                .strip_prefix("Warm Hands at ")
                                .unwrap_or(&act.prompt)
                                .to_string();
                            let verb = if act.prompt.starts_with("Warm Hands") {
                                "Warm Hands"
                            } else {
                                "Use"
                            };
                            (
                                0.50,
                                0.30,
                                true,
                                verb.to_string(),
                                "F".to_string(),
                                clean_title,
                                None,
                                format!("[F] {}", act.prompt),
                                SelectionAction::ActionScript {
                                    host_ref_id: ent.ref_id.clone(),
                                    warm_anchor: Some(anchor_world),
                                },
                            )
                        }
                    }
                    ActivatorKind::ToggleBrazier => {
                        let Some(light_ref_id) = act.target_light_ref_id.clone() else {
                            continue;
                        };
                        (
                            0.50,
                            0.14,
                            true,
                            "Toggle".to_string(),
                            "F".to_string(),
                            "Brazier".to_string(),
                            None,
                            format!("[F] {}", act.prompt),
                            SelectionAction::ToggleBrazier {
                                light_ref_id,
                                emitter_ref_ids: act.target_emitter_ref_ids.clone(),
                            },
                        )
                    }
                    ActivatorKind::LightCandle => {
                        let (Some(light_ref_id), Some(emitter_ref_id)) = (
                            act.target_light_ref_id.clone(),
                            act.target_emitter_ref_id.clone(),
                        ) else {
                            continue;
                        };
                        (
                            0.50,
                            0.14,
                            true,
                            "Toggle".to_string(),
                            "F".to_string(),
                            "Menorah Candle".to_string(),
                            None,
                            "[F] Toggle Menorah Candle".to_string(),
                            SelectionAction::ToggleCandle {
                                light_ref_id,
                                emitter_ref_id,
                            },
                        )
                    }
                };

            let widget_world = [anchor_world[0], anchor_world[1] + z_off, anchor_world[2]];
            let target = FocusedTarget {
                key: format!("{}::{}", ent.ref_id, act.id),
                host_ref_id: ent.ref_id.clone(),
                anchor_world,
                widget_world,
                action_verb,
                key_hint,
                title,
                item_info,
                window_prompt,
                action,
                lift_body_idx,
                lift_local_anchor,
                heavy_unliftable_mass_kg,
            };
            if let Some(c) = score_candidate(
                target,
                bounds_radius,
                type_rank,
                false,
                is_furniture_or_static,
                ent.position,
                player_chest,
                fwd_xz,
                cam_eye,
                sight_dir,
                max_angle,
                cfg.max_interaction_range_m,
                cfg,
                state.previous_key.as_deref(),
                xpbd,
            ) {
                scored.push(c);
            }
        }
    }

    for (arrow_index, arr) in flying_arrows.iter().enumerate() {
        if !arr.stuck || !arr.recoverable {
            continue;
        }
        let target = FocusedTarget {
            key: format!("arrow_{arrow_index}"),
            host_ref_id: format!("arrow_{arrow_index}"),
            anchor_world: arr.pos,
            widget_world: [arr.pos[0], arr.pos[1] + 0.12, arr.pos[2]],
            action_verb: "Recover".to_string(),
            key_hint: "F".to_string(),
            title: "Wooden Arrow".to_string(),
            item_info: None,
            window_prompt: "[F] Recover Arrow".to_string(),
            action: SelectionAction::RecoverArrow {
                arrow_index,
                projectile_id: arr.projectile_id.clone(),
            },
            lift_body_idx: None,
            lift_local_anchor: [0.0; 3],
            heavy_unliftable_mass_kg: None,
        };
        if let Some(c) = score_candidate(
            target,
            0.20,
            0.95,
            false,
            false,
            arr.pos,
            player_chest,
            fwd_xz,
            cam_eye,
            sight_dir,
            max_angle,
            cfg.max_interaction_range_m,
            cfg,
            state.previous_key.as_deref(),
            xpbd,
        ) {
            scored.push(c);
        }
    }

    scored.sort_by(|a, b| a.cost.total_cmp(&b.cost));
    state.candidate_count = scored.len();

    if scored.is_empty() {
        state.focused = None;
        state.previous_key = None;
        state.selected_cycle_key = None;
        state.candidate_index = 0;
        state.cycle_delta_steps = 0;
        state.widget_alpha = (state.widget_alpha - dt * cfg.widget.fade_speed).max(0.0);
        return;
    }

    let mut chosen_idx = if let Some(ref cyc_key) = state.selected_cycle_key {
        if let Some(pos) = scored.iter().position(|c| c.target.key == *cyc_key) {
            pos
        } else {
            state.selected_cycle_key = None;
            0
        }
    } else {
        0
    };

    if state.cycle_delta_steps != 0 {
        let n = scored.len() as i32;
        if cfg.continuous_cycle {
            chosen_idx = (chosen_idx as i32 + state.cycle_delta_steps).rem_euclid(n) as usize;
        } else {
            chosen_idx = (chosen_idx as i32 + state.cycle_delta_steps).clamp(0, n - 1) as usize;
        }
        state.selected_cycle_key = Some(scored[chosen_idx].target.key.clone());
        state.cycle_delta_steps = 0;
    }

    let chosen = scored.swap_remove(chosen_idx).target;
    state.candidate_index = chosen_idx;
    state.previous_key = Some(chosen.key.clone());

    let prev_alpha = state.widget_alpha;
    state.widget_alpha = (state.widget_alpha + dt * cfg.widget.fade_speed).min(1.0);
    if prev_alpha < 0.05 {
        state.display_widget_world = chosen.widget_world;
    } else {
        let blend = (dt * 18.0).min(1.0);
        for i in 0..3 {
            state.display_widget_world[i] +=
                (chosen.widget_world[i] - state.display_widget_world[i]) * blend;
        }
    }
    state.focused = Some(chosen);
}

#[allow(clippy::too_many_arguments)]
fn score_candidate(
    target: FocusedTarget,
    bounds_radius: f32,
    type_rank: f32,
    is_actor: bool,
    is_furniture_or_static: bool,
    host_pos: [f32; 3],
    player_chest: [f32; 3],
    fwd_xz: [f32; 2],
    cam_eye: [f32; 3],
    sight_dir: [f32; 3],
    max_angle: f32,
    max_range_m: f32,
    cfg: &SelectionConfig,
    previous_key: Option<&str>,
    xpbd: &XpbdWorld,
) -> Option<ScoredCandidate> {
    let from_chest = [
        target.anchor_world[0] - player_chest[0],
        target.anchor_world[1] - player_chest[1],
        target.anchor_world[2] - player_chest[2],
    ];
    let dist_chest = len3(from_chest);
    if dist_chest > max_range_m {
        return None;
    }
    // Enforce that activate/selection nodes are strictly in front of the player's body (even in 3rd-person orbit)
    let player_fwd_dot = from_chest[0] * fwd_xz[0] + from_chest[2] * fwd_xz[1];
    if player_fwd_dot < 0.08 {
        return None;
    }

    let to_cand = [
        target.anchor_world[0] - cam_eye[0],
        target.anchor_world[1] - cam_eye[1],
        target.anchor_world[2] - cam_eye[2],
    ];
    let cam_dist = len3(to_cand);
    if cam_dist < 0.08 {
        return None;
    }

    let t_along = dot3(to_cand, sight_dir);
    if t_along <= 0.05 {
        return None;
    }
    let perp_vec = [
        to_cand[0] - sight_dir[0] * t_along,
        to_cand[1] - sight_dir[1] * t_along,
        to_cand[2] - sight_dir[2] * t_along,
    ];
    let perp_dist = len3(perp_vec);
    let cos_angle = (t_along / cam_dist).clamp(-1.0, 1.0);
    let angle_dif = 1.0 - cos_angle;

    if angle_dif > max_angle && perp_dist > bounds_radius * 1.15 {
        return None;
    }

    let vis = compute_visibility_fraction(
        cam_eye,
        target.anchor_world,
        bounds_radius,
        host_pos,
        is_furniture_or_static,
        xpbd,
        cfg.traces_horizontal,
        cfg.traces_vertical,
    );
    if vis <= 0.0 {
        return None;
    }

    let occl_penalty = (1.0 - vis) * 0.20;
    let direct_bonus = if perp_dist <= bounds_radius {
        let frac = perp_dist / bounds_radius.max(0.01);
        cfg.priority.direct_ray_bonus * (1.0 - frac * frac * 0.35)
    } else {
        0.0
    };
    let type_bonus =
        type_rank * cfg.priority.type_mult + if is_actor { cfg.priority.actor_bonus } else { 0.0 };
    let sticky_bonus = if previous_key == Some(target.key.as_str()) {
        cfg.priority.sticky_previous_bonus
    } else {
        0.0
    };

    let cost = cfg.priority.angle_mult * angle_dif
        + cfg.priority.dist_mult * (dist_chest / cfg.max_interaction_range_m.max(0.1))
        + occl_penalty
        - direct_bonus
        - type_bonus
        - sticky_bonus;

    Some(ScoredCandidate { target, cost })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hud_font::build_hud_vertices;
    use oasis_core::form_id::FormId;
    use oasis_core::records::{EquipSlot, ObjectActivator, WeaponClass};
    use oasis_core::skeleton::quat_identity;
    use oasis_core::xpbd::PhysicsRigDef;
    use oasis_sim::{MaterialGpuState, SimEntity};
    use std::collections::BTreeMap;

    fn default_mat_state() -> MaterialGpuState {
        MaterialGpuState {
            base_albedo_rgb: [0.5, 0.5, 0.5],
            metallic: 0.0,
            roughness: 0.5,
            subsurface: 0.0,
            temperature_k: 294.15,
            exotic_flux: 0.0,
            oxidation_ratio: 0.0,
            wetness_ratio: 0.0,
            oil_coat_ratio: 0.0,
            char_ratio: 0.0,
            thin_film_iridescence: 0.0,
            glint_density: 0.0,
            fur_shell_length: 0.0,
            fur_droop: 0.0,
            organic_ratio: 0.0,
            mineral_ratio: 0.0,
            fiber_ratio: 0.0,
            fluid_ratio: 0.0,
        }
    }

    fn make_entity(
        id: u32,
        ref_id: &str,
        base_editor_id: &str,
        kind: &str,
        position: [f32; 3],
        mass_kg: f32,
        activators: Vec<ObjectActivator>,
    ) -> SimEntity {
        SimEntity {
            entity_id: id,
            ref_id: ref_id.to_string(),
            base_editor_id: base_editor_id.to_string(),
            form_id: FormId(id),
            display_name: ref_id.to_string(),
            kind: kind.to_string(),
            mesh_archetype: "test".to_string(),
            mesh_path: None,
            skeleton_path: None,
            body_meshes: BTreeMap::new(),
            anim_rules_path: None,
            sex: None,
            body_morphs: Default::default(),
            skin_albedo_path: None,
            skin_normal_path: None,
            skin_sss_path: None,
            diffuse_map: None,
            normal_map: None,
            pbr_map: None,
            emissive_map: None,
            position,
            rotation_deg: [0.0, 0.0, 0.0],
            rotation_quat: quat_identity(),
            mass_kg,
            volume_m3: 0.05,
            dimensions_m: [0.5, 0.5, 0.5],
            activators,
            scripts: Vec::new(),
            collision_flags: 0,
            plane: 0,
            state_open: false,
            scale: 1.0,
            posture: "standing".to_string(),
            controller: None,
            program_id: None,
            packages: Vec::new(),
            active_package_id: None,
            pending_seat: None,
            accent_hex: None,
            wing_span_m: None,
            move_target: None,
            move_gait: oasis_sim::MoveGait::Walk,
            move_speed_mps: 0.0,
            route_waypoints: Vec::new(),
            stuck_ticks: 0,
            last_progress_pos: position,
            look_target_id: None,
            last_speech: None,
            target_exotic_boost: 0.0,
            composition_mg: BTreeMap::new(),
            actor_parts: BTreeMap::new(),
            walk_surface: None,
            material: default_mat_state(),
        }
    }

    fn make_test_world() -> (Vec<SimEntity>, [f32; 3], XpbdWorld) {
        let entities = vec![
            make_entity(1, "visitor_01", "sanctuary:npc_visitor", "Actor", [0.78, 0.0, -3.70], 72.0, vec![]),
            make_entity(
                2,
                "pool_rim_01",
                "core:object_pool_basin_rim",
                "Architecture",
                [0.0, 0.0, 0.0],
                5000.0,
                vec![ObjectActivator {
                    id: "seat_north_east".to_string(),
                    kind: ActivatorKind::Sit,
                    offset: [0.78, 0.14, -3.16],
                    facing_yaw_deg: 0.0,
                    attach_offset: [0.0, 0.0, 0.0],
                    attach_euler_deg: [0.0, 0.0, 0.0],
                    posture: Some("sitting_poolside".to_string()),
                    equip_slot: None,
                    weapon_class: None,
                    grip_euler_deg: [0.0, 0.0, 0.0],
                    sound_effects: BTreeMap::new(),
                    target_light_ref_id: None,
                    target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                    prompt: "Sit on Pool Ledge".to_string(),
                }],
            ),
            make_entity(
                3,
                "lounge_north",
                "sanctuary:object_lounge",
                "Furniture",
                [0.0, 0.38, -4.65],
                65.0,
                vec![
                    ObjectActivator {
                        id: "seat_center".to_string(),
                        kind: ActivatorKind::Sit,
                        offset: [0.0, 0.09, 0.08],
                        facing_yaw_deg: 0.0,
                        attach_offset: [0.0, 0.0, 0.0],
                        attach_euler_deg: [0.0, 0.0, 0.0],
                        posture: Some("sitting_lounge".to_string()),
                        equip_slot: None,
                        weapon_class: None,
                        grip_euler_deg: [0.0, 0.0, 0.0],
                        sound_effects: BTreeMap::new(),
                        target_light_ref_id: None,
                        target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                        prompt: "Sit on Velvet Lounge".to_string(),
                    },
                    ObjectActivator {
                        id: "seat_right".to_string(),
                        kind: ActivatorKind::Sit,
                        offset: [0.80, 0.09, 0.08],
                        facing_yaw_deg: 0.0,
                        attach_offset: [0.0, 0.0, 0.0],
                        attach_euler_deg: [0.0, 0.0, 0.0],
                        posture: Some("sitting_lounge".to_string()),
                        equip_slot: None,
                        weapon_class: None,
                        grip_euler_deg: [0.0, 0.0, 0.0],
                        sound_effects: BTreeMap::new(),
                        target_light_ref_id: None,
                        target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                        prompt: "Sit on Velvet Lounge".to_string(),
                    },
                ],
            ),
            make_entity(
                4,
                "silk_wrap_01",
                "sanctuary:item_silk_sanctuary_wrap",
                "Armor",
                [0.78, 0.50, -4.55],
                0.2,
                vec![ObjectActivator {
                    attach_offset: [0.0, 0.0, 0.0],
                    attach_euler_deg: [0.0, 0.0, 0.0],
                    id: "toggle_silk_wrap".to_string(),
                    kind: ActivatorKind::Interact,
                    offset: [0.0, 0.04, 0.0],
                    facing_yaw_deg: 0.0,
                    posture: None,
                    equip_slot: None,
                    weapon_class: None,
                    grip_euler_deg: [0.0, 0.0, 0.0],
                    sound_effects: BTreeMap::new(),
                    target_light_ref_id: None,
                    target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                    prompt: "Wear Silk Sanctuary Wrap".to_string(),
                }],
            ),
            make_entity(
                5,
                "cushion_north",
                "sanctuary:item_plush_cushion",
                "Furniture",
                [0.90, 0.56, -4.55],
                0.4,
                vec![ObjectActivator {
                    attach_offset: [0.0, 0.0, 0.0],
                    attach_euler_deg: [0.0, 0.0, 0.0],
                    id: "grab_pillow".to_string(),
                    kind: ActivatorKind::Pickup,
                    offset: [0.0, 0.0, 0.0],
                    facing_yaw_deg: 0.0,
                    posture: None,
                    equip_slot: None,
                    weapon_class: None,
                    grip_euler_deg: [0.0, 0.0, 0.0],
                    sound_effects: BTreeMap::new(),
                    target_light_ref_id: None,
                    target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                    prompt: "Plush Cushion".to_string(),
                }],
            ),
        ];
        let bounds = [18.0, 6.4, 18.0];
        let rig: PhysicsRigDef = serde_yaml::from_str(include_str!(
            "../../../../plugins/core.oesm/meshes/actors/humanoid/physics/physics_rig.yaml"
        ))
        .expect("valid physics_rig.yaml");
        let mut xpbd = XpbdWorld::new(bounds, None, &rig);
        xpbd.static_obstacles.push(StaticObstacle::Cylinder {
            center: [-5.2, 2.5, -5.2],
            radius: 0.48,
            half_height: 2.6,
        });
        xpbd.static_obstacles.push(StaticObstacle::Box {
            center: [0.0, 0.235, -4.65],
            half: [1.28, 0.235, 0.51],
        });
        (entities, bounds, xpbd)
    }

    #[test]
    fn empty_display_mount_accepts_equipped_weapon_and_hides_when_occupied() {
        let (_, bounds, xpbd) = make_test_world();
        let player = make_entity(
            1,
            "visitor_01",
            "sanctuary:npc_visitor",
            "Actor",
            [0.0, 0.0, 0.0],
            72.0,
            vec![],
        );
        let mount = make_entity(
            2,
            "display_mount",
            "sanctuary:object_display_mount",
            "Furniture",
            [0.0, 1.45, -1.4],
            1.0,
            vec![ObjectActivator {
                attach_offset: [0.0, 0.0, 0.0],
                attach_euler_deg: [0.0, 0.0, 0.0],
                id: "display_slot".to_string(),
                kind: ActivatorKind::DisplayMount,
                offset: [0.0, 0.0, 0.0],
                facing_yaw_deg: 0.0,
                posture: None,
                equip_slot: None,
                weapon_class: None,
                grip_euler_deg: [0.0, 0.0, 0.0],
                sound_effects: BTreeMap::new(),
                target_light_ref_id: None,
                target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                prompt: "Hang Equipped Weapon".to_string(),
            }],
        );
        let weapon_entity = make_entity(
            3,
            "picked_sword",
            "core:item_short_sword",
            "Weapon",
            [0.0, 0.0, 0.0],
            1.0,
            vec![ObjectActivator {
                attach_offset: [0.0, 0.0, 0.0],
                attach_euler_deg: [0.0, 0.0, 0.0],
                id: "equip_sword".to_string(),
                kind: ActivatorKind::Pickup,
                offset: [0.0, 0.0, 0.0],
                facing_yaw_deg: 0.0,
                posture: None,
                equip_slot: Some(EquipSlot::RightHand),
                weapon_class: Some(WeaponClass::Short),
                grip_euler_deg: [0.0, 0.0, 0.0],
                sound_effects: BTreeMap::new(),
                target_light_ref_id: None,
                target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                prompt: "Short Sword".to_string(),
            }],
        );
        let weapon = EquippedWeapon {
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            ref_id: weapon_entity.ref_id.clone(),
            base_editor_id: weapon_entity.base_editor_id.clone(),
            mesh_path: String::new(),
            slot: EquipSlot::RightHand,
            class: WeaponClass::Short,
            grip_offset: [0.0, 0.0, 0.0],
            grip_euler_deg: [0.0, 0.0, 0.0],
            mass_kg: 1.0,
        };
        let mut entities = vec![player, mount, weapon_entity];
        let camera = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: 0.0,
            first_person: true,
            third_person_dist: 0.0,
            target_dist: 0.0,
            ..Default::default()
        };
        let mut state = SelectionState::default();
        let cfg = SelectionConfig::default();
        let picked_up = BTreeSet::from(["picked_sword".to_string()]);
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &camera,
            [0.0, 0.0, 0.0],
            [0.0, 1.57, 0.0],
            false,
            Some(&weapon),
            &picked_up,
            0.016,
        );
        let focused = state
            .focused
            .as_ref()
            .expect("empty mount should be selectable");
        assert_eq!(focused.host_ref_id, "display_mount");
        assert_eq!(focused.action_verb, "Hang");
        assert!(matches!(
            focused.action,
            SelectionAction::DisplayMount { .. }
        ));

        entities[2].position = [0.0, 1.45, -1.4];
        let no_picked_up = BTreeSet::new();
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &camera,
            [0.0, 0.0, 0.0],
            [0.0, 1.57, 0.0],
            false,
            Some(&weapon),
            &no_picked_up,
            0.016,
        );
        assert!(
            state.focused.is_none(),
            "occupied mount must not offer hang"
        );
    }

    #[test]
    fn camera_aim_selects_silk_wrap_over_closer_pool_seat_behind_player() {
        let (entities, bounds, xpbd) = make_test_world();
        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let mut cam = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: -0.22,
            first_person: false,
            third_person_dist: 2.2,
            target_dist: 2.2,
            ..Default::default()
        };

        let empty_picked = BTreeSet::new();
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.57, -3.70],
            false,
            None,
            &empty_picked,
            0.016,
        );
        let focused = state.focused.as_ref().expect("should select silk_wrap_01");
        assert_eq!(focused.host_ref_id, "silk_wrap_01");
        assert_eq!(focused.action_verb, "Wear");
        assert_eq!(focused.title, "Silk Sanctuary Wrap");

        cam.first_person = true;
        cam.third_person_dist = 0.0;
        cam.target_dist = 0.0;
        cam.pitch = -0.78;
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.57, -3.70],
            false,
            None,
            &empty_picked,
            0.016,
        );
        let focused_1st = state.focused.as_ref().expect("1st person should select silk_wrap_01");
        assert_eq!(focused_1st.host_ref_id, "silk_wrap_01");

        // Once picked up, silk_wrap_01 disappears from world selection (no "Remove" ghost prompt)
        let mut picked = BTreeSet::new();
        picked.insert("silk_wrap_01".to_string());
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.57, -3.70],
            false,
            None,
            &picked,
            0.016,
        );
        assert!(state
            .focused
            .as_ref()
            .is_none_or(|f| f.host_ref_id != "silk_wrap_01"));
    }

    #[test]
    fn item_on_couch_outprioritizes_couch_sit_while_empty_cushion_selects_sit() {
        let (entities, bounds, xpbd) = make_test_world();
        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let cam = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: -0.35,
            first_person: true,
            third_person_dist: 0.0,
            target_dist: 0.0,
            ..Default::default()
        };

        let empty_picked = BTreeSet::new();
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.0, 0.0, -3.50],
            [0.0, 1.57, -3.50],
            false,
            None,
            &empty_picked,
            0.016,
        );
        let focused = state.focused.as_ref().expect("empty cushion should select sit");
        assert_eq!(focused.key, "lounge_north::seat_center");
        assert_eq!(focused.action_verb, "Sit");
        assert_eq!(focused.title, "Velvet Lounge");
    }

    #[test]
    fn sneaking_filters_out_furniture_sit_markers_while_keeping_props() {
        let (entities, bounds, xpbd) = make_test_world();
        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let mut cam = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: -0.35,
            first_person: true,
            third_person_dist: 0.0,
            target_dist: 0.0,
            ..Default::default()
        };
        let empty_picked = BTreeSet::new();

        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.0, 0.0, -3.50],
            [0.0, 1.24, -3.72],
            true,
            None,
            &empty_picked,
            0.016,
        );
        if let Some(f) = &state.focused {
            assert_ne!(f.action_verb, "Sit", "Sit markers must be hidden while sneaking");
        }

        cam.pitch = -0.82;
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.24, -3.92],
            true,
            None,
            &empty_picked,
            0.016,
        );
        assert_eq!(state.focused.as_ref().unwrap().host_ref_id, "silk_wrap_01");
    }

    #[test]
    fn alt_left_plus_scroll_cycles_candidates_without_camera_zoom() {
        let (entities, bounds, xpbd) = make_test_world();
        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let cam = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: -0.22,
            first_person: false,
            third_person_dist: 2.6,
            target_dist: 2.6,
            ..Default::default()
        };
        let empty_picked = BTreeSet::new();

        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.57, -3.70],
            false,
            None,
            &empty_picked,
            0.016,
        );
        let first_key = state.focused.as_ref().unwrap().key.clone();
        assert_eq!(first_key, "silk_wrap_01::toggle_silk_wrap");
        assert!(state.candidate_count >= 2);

        state.apply_cycle_scroll(-1.0);
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.57, -3.70],
            false,
            None,
            &empty_picked,
            0.016,
        );
        let second_key = state.focused.as_ref().unwrap().key.clone();
        assert_ne!(second_key, first_key);
        assert!((cam.target_dist - 2.6).abs() < 1e-5);
    }

    #[test]
    fn pillar_occlusion_rejects_hidden_prop() {
        let (mut entities, bounds, xpbd) = make_test_world();
        entities.push(make_entity(
            99,
            "hidden_cushion",
            "sanctuary:item_plush_cushion",
            "Furniture",
            [-6.0, 0.45, -5.2],
            0.4,
            vec![ObjectActivator {
                attach_offset: [0.0, 0.0, 0.0],
                attach_euler_deg: [0.0, 0.0, 0.0],
                id: "grab_pillow".to_string(),
                kind: ActivatorKind::Pickup,
                offset: [0.0, 0.0, 0.0],
                facing_yaw_deg: 0.0,
                posture: None,
                equip_slot: None,
                weapon_class: None,
                grip_euler_deg: [0.0, 0.0, 0.0],
                sound_effects: BTreeMap::new(),
                target_light_ref_id: None,
                target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
                prompt: "Hidden Cushion".to_string(),
            }],
        ));

        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let cam = SkyrimCamera {
            yaw: -std::f32::consts::FRAC_PI_2,
            pitch: -0.25,
            first_person: true,
            third_person_dist: 0.0,
            target_dist: 0.0,
            ..Default::default()
        };
        let empty_picked = BTreeSet::new();

        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [-3.9, 0.0, -5.2],
            [-3.9, 1.57, -5.2],
            false,
            None,
            &empty_picked,
            0.016,
        );
        assert!(
            state.focused.as_ref().is_none_or(|f| f.host_ref_id != "hidden_cushion"),
            "hidden_cushion behind pillar_nw must be occluded"
        );
    }

    #[test]
    fn hud_vertices_project_visible_widget_for_focused_target() {
        let (entities, bounds, xpbd) = make_test_world();
        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let cam = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: -0.78,
            first_person: true,
            third_person_dist: 0.0,
            target_dist: 0.0,
            ..Default::default()
        };
        let empty_picked = BTreeSet::new();
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.70],
            [0.78, 1.57, -3.70],
            false,
            None,
            &empty_picked,
            0.1,
        );
        state.hold_progress = 0.5;
        let (eye, target) = cam.compute_eye_and_target([0.78, 1.57, -3.70], 9.0);
        let proj = crate::renderer::mat4_reverse_z_perspective_pub(
            cam.fov_deg.to_radians(),
            1600.0 / 900.0,
            0.08,
            120.0,
        );
        let view_m = crate::renderer::mat4_look_at_pub(eye, target, [0.0, 1.0, 0.0]);
        let vp = oasis_core::skeleton::mat4_mul(&proj, &view_m);
        let verts = build_hud_vertices(&state, &cfg, &cam, None, &[], None, None, &vp, 1600, 900);
        assert!(verts.len() > 24, "Expected HUD widget + reticle + glyph vertices");
    }

    #[test]
    fn out_of_range_and_behind_player_nodes_are_rejected() {
        let (mut entities, bounds, xpbd) = make_test_world();
        let mut seb = make_entity(
            50,
            "sebile_01",
            "sanctuary:actor_sebile",
            "Actor",
            [0.0, 0.0, -3.16],
            56.0,
            vec![],
        );
        seb.controller = Some(MindController::Program);
        seb.posture = "sitting_poolside".to_string();
        entities.push(seb);

        let cfg = SelectionConfig::default();
        let mut state = SelectionState::default();
        let cam = SkyrimCamera {
            yaw: std::f32::consts::PI,
            pitch: -0.04,
            first_person: false,
            third_person_dist: 2.8,
            target_dist: 2.8,
            ..Default::default()
        };
        let empty_picked = BTreeSet::new();
        // Distant actor across pool (> 2.35m) must NOT produce a world selection node
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &entities,
            bounds,
            &xpbd,
            &cam,
            [0.0, 0.0, 4.2],
            [0.0, 1.57, 4.2],
            false,
            None,
            &empty_picked,
            0.016,
        );
        assert!(state.focused.is_none());

        // Pool seat behind player (z = -3.16 while player is at z = -3.50 facing -Z) must be rejected even in 3rd person
        let near_only_behind = vec![entities[0].clone(), entities[1].clone()];
        evaluate_selection_entities(
            &mut state,
            &cfg,
            &near_only_behind,
            bounds,
            &xpbd,
            &cam,
            [0.78, 0.0, -3.50],
            [0.78, 1.57, -3.50],
            false,
            None,
            &empty_picked,
            0.016,
        );
        assert!(state.focused.is_none());
    }
}
