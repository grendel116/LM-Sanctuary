//! Multi-plane roof culling + walk-surface height sampling (Phase 2).
//!
//! Planes are 3.0m stories (`NAV_PLANE_HEIGHT_M`). Floors on plane 0 are the
//! ground; a roof deck on plane 1 is the top of the first story. When the
//! player stands under a roof (indoors) or the orbit camera's line of sight
//! pierces a roof slab, everything above the highest visible plane is culled
//! so the interior stays readable.

use oasis_sim::navigation::NAV_PLANE_HEIGHT_M;
use oasis_sim::SimEntity;

/// Decide the highest plane still worth rendering.
///
/// * `player_plane` — plane the player currently stands on.
/// * `camera_pitch_deg` — orbit-camera pitch, positive looking down.
/// * `roofs_hidden` — user toggle (cull all planes above the player's).
/// * `player_under_roof` — a roof slab footprint contains the player.
/// * `camera_los_hits_roof` — the camera-to-player segment crosses a roof slab.
///
/// Returns the top visible plane index. Entities with `plane > top` are
/// culled. A high pitch (steep top-down view) hides roof-blocking interiors
/// less often, so it only relaxes culling when no roof test fired.
pub fn compute_top_visible_plane(
    player_plane: u8,
    camera_pitch_deg: f32,
    roofs_hidden: bool,
    player_under_roof: bool,
    camera_los_hits_roof: bool,
) -> u8 {
    let culled_by_roof = player_under_roof || camera_los_hits_roof;
    if roofs_hidden || culled_by_roof {
        // Interiors matter most: show the player's plane, hide everything above.
        // A steep downward camera rarely looks through a roof from outside, so
        // culling stays tied to the roof tests, not to pitch alone.
        let _ = camera_pitch_deg;
        player_plane
    } else {
        // Outdoors with no roof in the way: show the player's plane plus the
        // story above it so second floors and rooflines stay visible while
        // exploring around a building.
        player_plane.saturating_add(1)
    }
}

/// Does the segment from `camera_pos` to `player_pos` pass through any roof
/// slab's footprint between its bottom and top heights?
pub fn camera_segment_hits_roof(
    camera_pos: [f32; 3],
    player_pos: [f32; 3],
    entities: &[SimEntity],
) -> bool {
    let dx = player_pos[0] - camera_pos[0];
    let dy = player_pos[1] - camera_pos[1];
    let dz = player_pos[2] - camera_pos[2];
    let len = (dx * dx + dy * dy + dz * dz).sqrt();
    if len < 1e-4 {
        return false;
    }
    let dir = [dx / len, dy / len, dz / len];
    for ent in entities {
        if ent.kind != "BuildingPiece:Roof" {
            continue;
        }
        let Some(_) = ent.walk_surface else { continue };
        let roof_bottom = ent.position[1];
        let roof_top = ent.position[1] + ent.dimensions_m[1];
        // Solve camera + t*dir for the slab's y band.
        if dir[1].abs() < 1e-4 {
            // Segment is level with the slab band only if camera y is inside.
            if camera_pos[1] < roof_bottom || camera_pos[1] > roof_top {
                continue;
            }
        } else {
            let t_bottom = (roof_bottom - camera_pos[1]) / dir[1];
            let t_top = (roof_top - camera_pos[1]) / dir[1];
            let (t_enter, t_exit) = if t_bottom <= t_top {
                (t_bottom, t_top)
            } else {
                (t_top, t_bottom)
            };
            if t_exit < 0.0 || t_enter > len {
                continue; // Slab band is entirely behind or beyond the segment.
            }
            // Sample the segment inside the band at its midpoint in y.
            let t_mid = ((t_enter.max(0.0)) + (t_exit.min(len))) * 0.5;
            if t_mid < 0.0 || t_mid > len {
                continue;
            }
            let px = camera_pos[0] + dir[0] * t_mid;
            let pz = camera_pos[2] + dir[2] * t_mid;
            if !point_in_footprint(px, pz, ent) {
                continue;
            }
            return true;
        }
        // Level-with-band case: check both endpoints' footprints.
        if point_in_footprint(camera_pos[0], camera_pos[2], ent)
            || point_in_footprint(player_pos[0], player_pos[2], ent)
        {
            return true;
        }
    }
    false
}

/// Yaw-aware footprint containment: the entity's XZ box rotated by its yaw.
/// `dimensions_m` is the box's full size; footprint halves are half that,
/// scaled by `scale`, and axis-swapped for near-90° yaw placements.
fn point_in_footprint(x: f32, z: f32, ent: &SimEntity) -> bool {
    let mut hx = ent.dimensions_m[0] * 0.5 * ent.scale;
    let mut hz = ent.dimensions_m[2] * 0.5 * ent.scale;
    let yaw = ent.rotation_deg[1].rem_euclid(360.0);
    if (90.0..270.0).contains(&yaw) || (270.0..450.0).contains(&yaw) {
        // Quarter turns swap the footprint axes. This covers 90/180/270
        // placements of kit walls and slabs; arbitrary angles fall back to
        // the unswapped box (kits snap to quarter turns).
        std::mem::swap(&mut hx, &mut hz);
        if !(90.0..270.0).contains(&yaw) {
            std::mem::swap(&mut hx, &mut hz); // 270+ is equivalent to 90.
        }
    }
    x >= ent.position[0] - hx
        && x <= ent.position[0] + hx
        && z >= ent.position[2] - hz
        && z <= ent.position[2] + hz
    }

/// Does any roof slab footprint contain this XZ point?
pub fn is_under_roof(x: f32, z: f32, entities: &[SimEntity]) -> bool {
    entities
        .iter()
        .any(|e| e.kind == "BuildingPiece:Roof" && point_in_footprint(x, z, e))
}

/// Height of the walkable surface at (x, z) for an actor based at `base_plane`.
///
/// Walk-surface BuildingPieces (floors, stairs, ramps, bridges, roof decks)
/// contribute their local surface height; the highest surface wins, matching
/// how actors settle onto the top of stacked platforms. Surfaces belonging to
/// planes the actor cannot stand on (other than its base plane and the plane
/// a stair from base_plane reaches, `base_plane + plane_delta`) are ignored so
/// a second-story floor never sinks the ground-level actor.
///
/// `pool` keeps the Sanctuary pool's wading depth (-0.55m inside the basin
/// footprint) — the pool floor only applies when no built surface covers it.
pub fn sample_surface_height(
    x: f32,
    z: f32,
    base_plane: u8,
    pool: Option<&oasis_core::records::WaterPoolSpec>,
    entities: &[SimEntity],
) -> f32 {
    let mut best: f32 = f32::MIN;
    let mut saw_surface = false;
    for ent in entities {
        let Some(ws) = &ent.walk_surface else { continue };
        // Which plane does this surface's base sit on? A piece's position y
        // plus its story index tells us; pieces placed by the Builder sit at
        // y = plane * STORY so this derives the plane from placement.
        let ent_plane = plane_from_y(ent.position[1]);
        // A surface is standable from base_plane if the actor is already on
        // the piece's plane, or the piece climbs/descends from it.
        let delta = ws.plane_delta as i32;
        let climbs_from_base = delta != 0
            && (ent_plane as i32 == base_plane as i32 + delta
                || base_plane as i32 == ent_plane as i32 + delta);
        let standable = ent_plane == base_plane || climbs_from_base;
        if !standable {
            continue;
        }
        if !point_in_footprint(x, z, ent) {
            continue;
        }
        let h = surface_height_in_footprint(x, z, ws, ent);
        if h > best {
            best = h;
            saw_surface = true;
        }
    }
    if saw_surface {
        return best;
    }
    if let Some(wp) = pool {
        if (x - wp.center[0]).abs() <= wp.size[0] * 0.5
            && (z - wp.center[2]).abs() <= wp.size[2] * 0.5
        {
            return -0.55;
        }
    }
    0.0
}

/// Plane index for a world Y (mirrors `CollisionMap::plane_of_y`).
fn plane_from_y(y_m: f32) -> u8 {
    (y_m / NAV_PLANE_HEIGHT_M).round().max(0.0) as u8
}

/// Public floor-plane helper for callers holding a player Y (game_state).
pub fn plane_of_y_floor(y_m: f32) -> u8 {
    plane_from_y(y_m)
}

/// Height of the walk surface at (x, z) inside the piece's footprint.
/// Stairs/ramps lerp from `start_y_m` to `end_y_m` along the piece's local
/// footprint depth; flat surfaces return their constant height.
fn surface_height_in_footprint(
    x: f32,
    z: f32,
    ws: &oasis_core::records::WalkSurfaceDef,
    ent: &SimEntity,
) -> f32 {
    let world_y = ent.position[1] + ws.start_y_m;
    if ws.start_y_m == ws.end_y_m {
        return world_y;
    }
    // Progress 0..1 along the piece's run. The run axis is the footprint's
    // deeper side (stairs are 1x2 tiles => 2.0m+ runs), in the piece's local
    // frame so yaw-rotated stairs still climb the right way.
    let (mut run_h, run_axis_is_x) = if ent.dimensions_m[0] >= ent.dimensions_m[2] {
        (ent.dimensions_m[0], true)
    } else {
        (ent.dimensions_m[2], false)
    };
    run_h *= ent.scale;
    if run_h <= 1e-4 {
        return world_y;
    }
    let yaw = ent.rotation_deg[1].rem_euclid(360.0);
    let quarter_turn = ((yaw - 90.0).rem_euclid(180.0)) < 1e-3;
    let axis_x = run_axis_is_x ^ quarter_turn;
    let progress = if axis_x {
        ((x - ent.position[0]) / run_h + 0.5).clamp(0.0, 1.0)
    } else {
        ((z - ent.position[2]) / run_h + 0.5).clamp(0.0, 1.0)
    };
    world_y + (ws.end_y_m - ws.start_y_m) * progress
}

#[cfg(test)]
mod tests {
    use super::*;
    use oasis_core::records::WalkSurfaceDef;
    use oasis_sim::MaterialGpuState;

    fn piece(
        ref_id: &str,
        kind: &str,
        pos: [f32; 3],
        dims: [f32; 3],
        yaw_deg: f32,
        ws: Option<WalkSurfaceDef>,
    ) -> SimEntity {
        SimEntity {
            entity_id: 1,
            ref_id: ref_id.to_string(),
            base_editor_id: "core:test".to_string(),
            form_id: oasis_core::form_id::FormId(0),
            display_name: ref_id.to_string(),
            kind: kind.to_string(),
            mesh_archetype: "box".to_string(),
            mesh_path: None,
            skeleton_path: None,
            body_meshes: Default::default(),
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
            position: pos,
            rotation_deg: [0.0, yaw_deg, 0.0],
            rotation_quat: [0.0, 0.0, 0.0, 1.0],
            mass_kg: 1.0,
            volume_m3: 1.0,
            dimensions_m: dims,
            activators: vec![],
            scripts: vec![],
            collision_flags: 0,
            plane: 0,
            state_open: false,
            scale: 1.0,
            posture: "static".to_string(),
            controller: None,
            program_id: None,
            packages: vec![],
            active_package_id: None,
            pending_seat: None,
            accent_hex: None,
            wing_span_m: None,
            move_target: None,
            move_gait: Default::default(),
            move_speed_mps: 0.0,
            route_waypoints: vec![],
            stuck_ticks: 0,
            last_progress_pos: pos,
            look_target_id: None,
            last_speech: None,
            target_exotic_boost: 0.0,
            composition_mg: Default::default(),
            actor_parts: Default::default(),
            walk_surface: ws,
            material: MaterialGpuState::default(),
        }
    }

    #[test]
    fn flat_floor_sets_height_for_base_plane() {
        let ents = vec![piece(
            "floor1",
            "BuildingPiece:Floor",
            [0.0, 0.0, 0.0],
            [2.0, 0.2, 2.0],
            0.0,
            Some(WalkSurfaceDef {
                start_y_m: 0.2,
                end_y_m: 0.2,
                plane_delta: 0,
            }),
        )];
        assert_eq!(sample_surface_height(0.0, 0.0, 0, None, &ents), 0.2);
        // Outside the footprint: ground.
        assert_eq!(sample_surface_height(5.0, 5.0, 0, None, &ents), 0.0);
    }

    #[test]
    fn stair_lerps_end_to_end() {
        let ents = vec![piece(
            "stair1",
            "BuildingPiece:Stair",
            [0.0, 0.0, 0.0],
            [3.35, 3.0, 2.0],
            0.0,
            Some(WalkSurfaceDef {
                start_y_m: 0.25,
                end_y_m: 3.0,
                plane_delta: 1,
            }),
        )];
        // Start edge (x = -1.6 of the 3.35m run): bottom of the flight.
        assert!((sample_surface_height(-1.6, 0.0, 0, None, &ents) - 0.25).abs() < 0.3);
        // End edge (x = +1.6): top of the flight.
        assert!((sample_surface_height(1.6, 0.0, 0, None, &ents) - 3.0).abs() < 0.3);
        // Midpoint: halfway up.
        let mid = sample_surface_height(0.0, 0.0, 0, None, &ents);
        assert!(mid > 1.0 && mid < 2.3, "mid {mid}");
    }

    #[test]
    fn stair_from_upper_plane_descends() {
        let ents = vec![piece(
            "stair1",
            "BuildingPiece:Stair",
            [0.0, 3.0, 0.0],
            [3.35, 3.0, 2.0],
            0.0,
            Some(WalkSurfaceDef {
                start_y_m: 0.25,
                end_y_m: 3.0,
                plane_delta: -1,
            }),
        )];
        let h = sample_surface_height(0.0, 0.0, 1, None, &ents);
        assert!(h > 3.0 && h < 6.3, "descend-from-1 {h}");
    }

    #[test]
    fn upper_floor_does_not_sink_ground_actor() {
        let ents = vec![piece(
            "floor2",
            "BuildingPiece:Floor",
            [0.0, 3.0, 0.0],
            [2.0, 0.2, 2.0],
            0.0,
            Some(WalkSurfaceDef {
                start_y_m: 0.2,
                end_y_m: 0.2,
                plane_delta: 0,
            }),
        )];
        // Actor on plane 0 under a plane-1 floor: ground.
        assert_eq!(sample_surface_height(0.0, 0.0, 0, None, &ents), 0.0);
        // Actor on plane 1: stands on the floor.
        assert_eq!(sample_surface_height(0.0, 0.0, 1, None, &ents), 3.2);
    }

    #[test]
    fn roof_culling_rules() {
        use super::compute_top_visible_plane as f;
        // Indoors: only the player's plane shows.
        assert_eq!(f(0, 30.0, false, true, false), 0);
        assert_eq!(f(1, 30.0, false, false, true), 1);
        // Toggle: cull above the player's plane anywhere.
        assert_eq!(f(2, 30.0, true, false, false), 2);
        // Outdoors, no roof interference: one story of headroom stays visible.
        assert_eq!(f(0, 30.0, false, false, false), 1);
        assert_eq!(f(3, 80.0, false, false, false), 4);
        // High pitch alone does not cull a roofless scene.
        assert_eq!(f(0, 89.0, false, false, false), 1);
    }

    #[test]
    fn camera_los_through_roof_slab() {
        let roof = piece(
            "roof1",
            "BuildingPiece:Roof",
            [0.0, 3.0, 0.0],
            [2.0, 0.24, 2.0],
            0.0,
            Some(WalkSurfaceDef {
                start_y_m: 0.24,
                end_y_m: 0.24,
                plane_delta: 0,
            }),
        );
        // Camera high above, player below the slab: LOS pierces the roof.
        assert!(camera_segment_hits_roof(
            [0.0, 8.0, 0.0],
            [0.0, 0.0, 0.0],
            &[roof.clone()]
        ));
        // Camera level with the player outside the footprint: no hit.
        assert!(!camera_segment_hits_roof(
            [6.0, 1.6, 6.0],
            [0.0, 0.0, 0.0],
            &[roof]
        ));
    }

    #[test]
    fn under_roof_footprint_test() {
        let roof = piece(
            "roof1",
            "BuildingPiece:Roof",
            [0.0, 3.0, 0.0],
            [2.0, 0.24, 2.0],
            0.0,
            None,
        );
        assert!(is_under_roof(0.5, 0.5, &[roof.clone()]));
        assert!(!is_under_roof(5.0, 5.0, &[roof]));
    }

    #[test]
    fn yaw_swapped_footprint() {
        let mut wall = piece(
            "wall1",
            "BuildingPiece:Wall",
            [0.0, 0.0, 0.0],
            [2.0, 3.0, 0.28],
            90.0,
            None,
        );
        // After a 90° yaw, the 2.0m side lies along z, not x.
        assert!(point_in_footprint(0.0, 0.9, &wall));
        assert!(!point_in_footprint(0.9, 0.0, &wall));
        wall.rotation_deg[1] = 0.0;
        assert!(point_in_footprint(0.9, 0.0, &wall));
        assert!(!point_in_footprint(0.0, 0.9, &wall));
    }

    #[test]
    fn stone_chamber_floor_stays_ground() {
        // The sanctuary stone chamber floor is a plain Object with no
        // walk_surface: sampling must return 0.0 (ground), not f32::MIN.
        let mut obj = piece(
            "stone_floor",
            "Item",
            [0.0, 0.0, 0.0],
            [2.0, 0.2, 2.0],
            0.0,
            None,
        );
        obj.kind = "Item".to_string();
        assert_eq!(sample_surface_height(0.0, 0.0, 0, None, &[obj]), 0.0);
    }
}
