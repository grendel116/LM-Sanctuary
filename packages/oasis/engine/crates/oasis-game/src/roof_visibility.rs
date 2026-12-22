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
        if ent.kind != "Prefab:Roof" {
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
        .any(|e| e.kind == "Prefab:Roof" && point_in_footprint(x, z, e))
}

/// Height of the walkable surface at (x, z) for an actor based at `base_plane`.
///
/// Walk-surface Prefabs (floors, stairs, ramps, bridges, roof decks)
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

/// Height and surface normal of the highest standable `walk_surface` Prefab at `(x, z)`.
/// Computes finite-difference slope strictly within the winning entity's footprint so
/// tile-to-tile seams never generate fake vertical-step normals.
pub fn sample_walk_surface_height_and_normal(
    x: f32,
    z: f32,
    base_plane: u8,
    entities: &[SimEntity],
) -> Option<(f32, [f32; 3])> {
    let mut best: Option<(f32, &SimEntity, &oasis_core::records::WalkSurfaceDef)> = None;
    for ent in entities {
        let Some(ws) = &ent.walk_surface else { continue };
        let ent_plane = plane_from_y(ent.position[1]);
        let delta = ws.plane_delta as i32;
        let climbs_from_base = delta != 0
            && (ent_plane as i32 == base_plane as i32 + delta
                || base_plane as i32 == ent_plane as i32 + delta);
        if ent_plane != base_plane && !climbs_from_base {
            continue;
        }
        if !point_in_footprint(x, z, ent) {
            continue;
        }
        let h = surface_height_in_footprint(x, z, ws, ent);
        if best.is_none_or(|(bh, _, _)| h > bh) {
            best = Some((h, ent, ws));
        }
    }
    let (h, ent, ws) = best?;
    if ws.start_y_m == ws.end_y_m {
        return Some((h, [0.0, 1.0, 0.0]));
    }
    let eps = 0.04f32;
    let hx1 = surface_height_in_footprint(x + eps, z, ws, ent);
    let hx0 = surface_height_in_footprint(x - eps, z, ws, ent);
    let hz1 = surface_height_in_footprint(x, z + eps, ws, ent);
    let hz0 = surface_height_in_footprint(x, z - eps, ws, ent);
    let sx = ((hx1 - hx0) / (2.0 * eps)).clamp(-0.55, 0.55);
    let sz = ((hz1 - hz0) / (2.0 * eps)).clamp(-0.55, 0.55);
    let len = (sx * sx + 1.0 + sz * sz).sqrt().max(1e-5);
    Some((h, [-sx / len, 1.0 / len, -sz / len]))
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

    #[test]
    fn walk_surface_height_and_normal_returns_flat_tile_top() {
        let ws = oasis_core::records::WalkSurfaceDef {
            start_y_m: 0.15,
            end_y_m: 0.15,
            plane_delta: 0,
        };
        let mut tile: SimEntity = serde_json::from_value(serde_json::json!({
            "entity_id": 1,
            "ref_id": "floor_01",
            "base_editor_id": "synth:floor",
            "form_id": 1,
            "display_name": "Floor",
            "kind": "Prefab:Floor",
            "mesh_archetype": "floor",
            "body_meshes": {},
            "body_morphs": {},
            "position": [0.0, 0.0, 0.0],
            "rotation_deg": [0.0, 0.0, 0.0],
            "dimensions_m": [2.0, 0.15, 2.0],
            "scale": 1.0,
            "posture": "standing",
            "target_exotic_boost": 0.0,
            "composition_mg": {},
            "material": serde_json::to_value(oasis_sim::MaterialGpuState::default()).unwrap()
        }))
        .expect("synthetic SimEntity");
        tile.walk_surface = Some(ws);
        let hit = sample_walk_surface_height_and_normal(0.1, -0.2, 0, &[tile]);
        assert_eq!(hit, Some((0.15, [0.0, 1.0, 0.0])));
    }
}

