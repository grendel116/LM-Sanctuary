use crate::{CellEnvironmentSnapshot, SimEntity};
use oasis_core::records::collision::{blocks_los, blocks_nav, yaw_quadrant};
use serde::{Deserialize, Serialize};
use std::cmp::Ordering;
use std::collections::BinaryHeap;

pub const NAV_CELL_M: f32 = 0.40;
pub const WALL_INSET_M: f32 = 0.48;
pub const NAV_PLANE_HEIGHT_M: f32 = 3.0;
/// Actor-body clearance padded around blocking footprints during pathing,
/// matching the clearance the old hardcoded pillar/lounge radii carried.
pub const NAV_PAD_M: f32 = 0.34;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum MoveGait {
    #[default]
    Walk,
    Run,
}

impl MoveGait {
    pub fn target_speed_mps(self) -> f32 {
        match self {
            MoveGait::Walk => 1.65,
            MoveGait::Run => 3.75,
        }
    }

    pub fn posture_str(self) -> &'static str {
        match self {
            MoveGait::Walk => "walking",
            MoveGait::Run => "running",
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub(crate) enum NavObstacle {
    Circle { x: f32, z: f32, r2: f32 },
    Box2D { min_x: f32, max_x: f32, min_z: f32, max_z: f32 },
}

impl NavObstacle {
    fn contains(self, x: f32, z: f32) -> bool {
        match self {
            NavObstacle::Circle { x: cx, z: cz, r2 } => {
                let dx = x - cx;
                let dz = z - cz;
                dx * dx + dz * dz <= r2
            }
            NavObstacle::Box2D {
                min_x,
                max_x,
                min_z,
                max_z,
            } => x >= min_x && x <= max_x && z >= min_z && z <= max_z,
        }
    }
}

/// Data-driven multi-plane collision world derived from Form `CollisionFlags`.
/// Each entry is a placed ref whose flags block movement or sight on its plane.
#[derive(Debug, Clone)]
pub struct CollisionMap {
    entries: Vec<CollisionEntry>,
}

#[derive(Debug, Clone)]
struct CollisionEntry {
    /// World-space box footprint on the entry's plane.
    min_x: f32,
    max_x: f32,
    min_z: f32,
    max_z: f32,
    plane: u8,
    /// Yaw-rotated flags (WALL_* bits rotated by placement yaw at spawn).
    flags: u32,
    state_open: bool,
}

impl CollisionMap {
    /// Build from the entity list. Entities without blocker flags contribute nothing,
    /// so plain props and decorations pass through untouched. The mover itself is
    /// skipped so actors never collide with their own body. Flags on `SimEntity`
    /// are already yaw-rotated at spawn (`lib.rs`), so no re-rotation here.
    pub fn from_entities(entities: &[SimEntity], mover_ref_id: &str) -> Self {
        let mut entries = Vec::new();
        for ent in entities {
            if ent.ref_id == mover_ref_id {
                continue;
            }
            if !blocks_nav(ent.collision_flags, false) && !blocks_los(ent.collision_flags, false) {
                continue;
            }
            let (hx, hz) = collision_half_extents(ent);
            entries.push(CollisionEntry {
                min_x: ent.position[0] - hx,
                max_x: ent.position[0] + hx,
                min_z: ent.position[2] - hz,
                max_z: ent.position[2] + hz,
                plane: ent.plane,
                flags: ent.collision_flags,
                state_open: ent.state_open,
            });
        }
        Self { entries }
    }

    /// Plane index for a world Y height (0 = ground, 1 = second story, ...).
    pub fn plane_of_y(y_m: f32) -> u8 {
        (y_m / NAV_PLANE_HEIGHT_M).round().max(0.0) as u8
    }

    /// Nav footprint query: does any entry block actor movement at (x, z, plane)?
    pub fn blocks_nav_at(&self, x: f32, z: f32, plane: u8) -> bool {
        self.entries.iter().any(|e| {
            e.plane == plane
                && blocks_nav(e.flags, e.state_open)
                && x >= e.min_x
                && x <= e.max_x
                && z >= e.min_z
                && z <= e.max_z
        })
    }

    /// Flag-driven blockers on one plane, converted to padded `NavObstacle`s for
    /// the A* grid. The pad gives actors body clearance, matching the clearance
    /// the old hardcoded pillar/lounge radii carried.
    pub(crate) fn nav_obstacles_on(&self, plane: u8) -> Vec<NavObstacle> {
        let mut out = Vec::new();
        for e in &self.entries {
            if e.plane != plane || !blocks_nav(e.flags, e.state_open) {
                continue;
            }
            let pad = NAV_PAD_M.min(NAV_CELL_M * 0.5);
            out.push(NavObstacle::Box2D {
                min_x: e.min_x - pad,
                max_x: e.max_x + pad,
                min_z: e.min_z - pad,
                max_z: e.max_z + pad,
            });
        }
        out
    }

    /// Line of sight: BLOCKS_PROJECTILE stops sight; windows, open doorways, and
    /// non-blocking pieces are see-through. Works on a single plane.
    pub fn blocks_los_at(&self, x: f32, z: f32, plane: u8) -> bool {
        self.entries.iter().any(|e| {
            e.plane == plane
                && blocks_los(e.flags, e.state_open)
                && x >= e.min_x
                && x <= e.max_x
                && z >= e.min_z
                && z <= e.max_z
        })
    }
}

/// Segment walk for `has_line_of_sight`: steps a 2D segment and asks the
/// collision map whether any projectile-stopping footprint covers the sample.
pub fn has_line_of_sight(
    from: [f32; 3],
    to: [f32; 3],
    plane: u8,
    collision: &CollisionMap,
) -> bool {
    let dx = to[0] - from[0];
    let dz = to[2] - from[2];
    let dist = (dx * dx + dz * dz).sqrt();
    if dist < 0.05 {
        return true;
    }
    // Sample fine enough that a 0.28m-thick wall cannot slip between steps.
    let steps = (dist / 0.14).ceil().max(2.0) as usize;
    for s in 1..steps {
        let t = s as f32 / steps as f32;
        let px = from[0] + dx * t;
        let pz = from[2] + dz * t;
        if collision.blocks_los_at(px, pz, plane) {
            return false;
        }
    }
    true
}

/// World-space blocking half-extents of an entity, swapping X/Z when the placed
/// yaw is an odd 90-degree quadrant (a 2m wall rotated to face east spans Z).
fn collision_half_extents(ent: &SimEntity) -> (f32, f32) {
    let half_x = ent.dimensions_m[0] * 0.5 * ent.scale;
    let half_z = ent.dimensions_m[2] * 0.5 * ent.scale;
    if yaw_quadrant(ent.rotation_deg[1]) % 2 == 1 {
        (half_z, half_x)
    } else {
        (half_x, half_z)
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
struct AStarNode {
    idx: usize,
    f_cost: f32,
}

impl Eq for AStarNode {}

impl Ord for AStarNode {
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .f_cost
            .partial_cmp(&self.f_cost)
            .unwrap_or(Ordering::Equal)
            .then_with(|| self.idx.cmp(&other.idx))
    }
}

impl PartialOrd for AStarNode {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

pub struct NavGrid {
    nx: usize,
    nz: usize,
    min_x: f32,
    min_z: f32,
    half_x: f32,
    half_z: f32,
    obstacles: Vec<NavObstacle>,
    pool_bounds: Option<[f32; 4]>, // [min_x, max_x, min_z, max_z]
    blocked: Vec<bool>,
    in_pool: Vec<bool>,
    goal_in_pool: bool,
}

impl NavGrid {
    pub fn from_world(
        cell: &CellEnvironmentSnapshot,
        entities: &[SimEntity],
        mover_ref_id: &str,
        goal: [f32; 3],
        goal_in_pool: bool,
    ) -> Self {
        let plane = CollisionMap::plane_of_y(goal[1]);
        Self::from_world_on_plane(cell, entities, mover_ref_id, goal, goal_in_pool, plane)
    }

    /// Plane-aware grid build. Callers without a plane contract default to the
    /// plane under the goal's feet, preserving single-story behavior exactly.
    pub fn from_world_on_plane(
        cell: &CellEnvironmentSnapshot,
        entities: &[SimEntity],
        mover_ref_id: &str,
        goal: [f32; 3],
        goal_in_pool: bool,
        plane: u8,
    ) -> Self {
        let half_x = (cell.bounds_m[0] * 0.5 - WALL_INSET_M).max(2.0);
        let half_z = (cell.bounds_m[2] * 0.5 - WALL_INSET_M).max(2.0);
        let nx = ((half_x * 2.0) / NAV_CELL_M).ceil().max(4.0) as usize + 1;
        let nz = ((half_z * 2.0) / NAV_CELL_M).ceil().max(4.0) as usize + 1;
        let min_x = -half_x;
        let min_z = -half_z;

        // Flag-driven blockers, plane-filtered and padded for actor clearance.
        // Replaces the hardcoded `sanctuary:object_basalt_pillar` / `sanctuary:object_lounge`
        // editor-id checks: any Form carrying SOLID_OBJECT/BLOCKS_ACTORS_ONLY now blocks.
        let collision = CollisionMap::from_entities(entities, mover_ref_id);
        let mut obstacles = collision.nav_obstacles_on(plane);
        for ent in entities {
            if ent.ref_id == mover_ref_id {
                continue;
            }
            // Flag blockers already contributed above; skip them here so the
            // legacy heuristics below only catch lights and live actors.
            if blocks_nav(ent.collision_flags, ent.state_open) {
                continue;
            }
            if ent.kind == "Light" && ent.position[1] < 1.3 && ent.dimensions_m[1] > 0.25 {
                let r = 0.38 * ent.scale + 0.34;
                obstacles.push(NavObstacle::Circle {
                    x: ent.position[0],
                    z: ent.position[2],
                    r2: r * r,
                });
            } else if ent.kind == "Actor" {
                let d_goal = ((ent.position[0] - goal[0]).powi(2)
                    + (ent.position[2] - goal[2]).powi(2))
                .sqrt();
                if d_goal > 0.65 {
                    let r = 0.48;
                    obstacles.push(NavObstacle::Circle {
                        x: ent.position[0],
                        z: ent.position[2],
                        r2: r * r,
                    });
                }
            }
        }

        let pool_bounds = cell.water_pool.as_ref().map(|wp| {
            let hx = wp.size[0] * 0.5 + 0.22;
            let hz = wp.size[2] * 0.5 + 0.22;
            [
                wp.center[0] - hx,
                wp.center[0] + hx,
                wp.center[2] - hz,
                wp.center[2] + hz,
            ]
        });

        let total = nx * nz;
        let mut blocked = vec![false; total];
        let mut in_pool = vec![false; total];
        for gz in 0..nz {
            let wz = min_z + gz as f32 * NAV_CELL_M;
            for gx in 0..nx {
                let wx = min_x + gx as f32 * NAV_CELL_M;
                let idx = gz * nx + gx;
                if wx.abs() > half_x || wz.abs() > half_z || obstacles.iter().any(|o| o.contains(wx, wz)) {
                    blocked[idx] = true;
                }
                if let Some(pb) = pool_bounds {
                    if wx >= pb[0] && wx <= pb[1] && wz >= pb[2] && wz <= pb[3] {
                        in_pool[idx] = true;
                    }
                }
            }
        }

        Self {
            nx,
            nz,
            min_x,
            min_z,
            half_x,
            half_z,
            obstacles,
            pool_bounds,
            blocked,
            in_pool,
            goal_in_pool,
        }
    }

    #[inline]
    fn world_to_cell(&self, x: f32, z: f32) -> (usize, usize) {
        let gx = ((x - self.min_x) / NAV_CELL_M)
            .round()
            .clamp(0.0, (self.nx - 1) as f32) as usize;
        let gz = ((z - self.min_z) / NAV_CELL_M)
            .round()
            .clamp(0.0, (self.nz - 1) as f32) as usize;
        (gx, gz)
    }

    #[inline]
    fn cell_to_world(&self, gx: usize, gz: usize) -> [f32; 3] {
        [
            self.min_x + gx as f32 * NAV_CELL_M,
            0.0,
            self.min_z + gz as f32 * NAV_CELL_M,
        ]
    }

    fn snap_to_passable(&self, gx: usize, gz: usize) -> Option<(usize, usize)> {
        let idx = gz * self.nx + gx;
        if !self.blocked[idx] && (self.goal_in_pool || !self.in_pool[idx]) {
            return Some((gx, gz));
        }
        let mut best: Option<(f32, usize, usize)> = None;
        for rad in 1..=5isize {
            for dz in -rad..=rad {
                for dx in -rad..=rad {
                    let nx_i = gx as isize + dx;
                    let nz_i = gz as isize + dz;
                    if nx_i < 0 || nz_i < 0 || nx_i >= self.nx as isize || nz_i >= self.nz as isize {
                        continue;
                    }
                    let ux = nx_i as usize;
                    let uz = nz_i as usize;
                    let cidx = uz * self.nx + ux;
                    if self.blocked[cidx] {
                        continue;
                    }
                    let penalty = if !self.goal_in_pool && self.in_pool[cidx] {
                        25.0
                    } else {
                        0.0
                    };
                    let d2 = (dx * dx + dz * dz) as f32 + penalty;
                    if best.is_none_or(|b| d2 < b.0) {
                        best = Some((d2, ux, uz));
                    }
                }
            }
            if best.is_some() {
                break;
            }
        }
        best.map(|(_, ux, uz)| (ux, uz))
    }

    pub fn is_point_clear(&self, x: f32, z: f32, avoid_pool: bool) -> bool {
        if x.abs() > self.half_x || z.abs() > self.half_z {
            return false;
        }
        if self.obstacles.iter().any(|o| o.contains(x, z)) {
            return false;
        }
        if avoid_pool {
            if let Some(pb) = self.pool_bounds {
                if x >= pb[0] && x <= pb[1] && z >= pb[2] && z <= pb[3] {
                    return false;
                }
            }
        }
        true
    }

    fn segment_clear(&self, a: [f32; 3], b: [f32; 3]) -> bool {
        let dx = b[0] - a[0];
        let dz = b[2] - a[2];
        let dist = (dx * dx + dz * dz).sqrt();
        if dist < 0.05 {
            return true;
        }
        let steps = (dist / 0.16).ceil().max(2.0) as usize;
        let avoid_pool = !self.goal_in_pool;
        for s in 1..steps {
            let t = s as f32 / steps as f32;
            let px = a[0] + dx * t;
            let pz = a[2] + dz * t;
            if !self.is_point_clear(px, pz, avoid_pool) {
                return false;
            }
        }
        true
    }
}

pub fn plan_foot_route(
    cell: &CellEnvironmentSnapshot,
    entities: &[SimEntity],
    mover_ref_id: &str,
    start: [f32; 3],
    goal: [f32; 3],
    goal_in_pool: bool,
) -> Vec<[f32; 3]> {
    let final_goal = [goal[0], 0.0, goal[2]];
    let grid = NavGrid::from_world(cell, entities, mover_ref_id, final_goal, goal_in_pool);

    let (sx0, sz0) = grid.world_to_cell(start[0], start[2]);
    let (gx0, gz0) = grid.world_to_cell(final_goal[0], final_goal[2]);
    let Some((sx, sz)) = grid.snap_to_passable(sx0, sz0) else {
        return vec![final_goal];
    };
    let Some((gx, gz)) = grid.snap_to_passable(gx0, gz0) else {
        return vec![final_goal];
    };

    let start_idx = sz * grid.nx + sx;
    let goal_idx = gz * grid.nx + gx;
    if start_idx == goal_idx {
        return vec![final_goal];
    }

    let total = grid.nx * grid.nz;
    let mut g_score = vec![f32::INFINITY; total];
    let mut came_from = vec![usize::MAX; total];
    let mut closed = vec![false; total];
    let mut open = BinaryHeap::new();

    let heuristic = |cx: usize, cz: usize| -> f32 {
        let dx = (cx as f32 - gx as f32).abs();
        let dz = (cz as f32 - gz as f32).abs();
        let diag = dx.min(dz);
        let straight = dx.max(dz) - diag;
        (diag * 1.4142 + straight) * NAV_CELL_M
    };

    g_score[start_idx] = 0.0;
    open.push(AStarNode {
        idx: start_idx,
        f_cost: heuristic(sx, sz),
    });

    const DIRS: [(isize, isize, f32); 8] = [
        (1, 0, 1.0),
        (-1, 0, 1.0),
        (0, 1, 1.0),
        (0, -1, 1.0),
        (1, 1, 1.4142),
        (1, -1, 1.4142),
        (-1, 1, 1.4142),
        (-1, -1, 1.4142),
    ];

    let mut reached = false;
    while let Some(cur) = open.pop() {
        if cur.idx == goal_idx {
            reached = true;
            break;
        }
        if closed[cur.idx] {
            continue;
        }
        closed[cur.idx] = true;
        let cx = cur.idx % grid.nx;
        let cz = cur.idx / grid.nx;

        for &(dx, dz, step_mul) in &DIRS {
            let nx_i = cx as isize + dx;
            let nz_i = cz as isize + dz;
            if nx_i < 0 || nz_i < 0 || nx_i >= grid.nx as isize || nz_i >= grid.nz as isize {
                continue;
            }
            let ux = nx_i as usize;
            let uz = nz_i as usize;
            let n_idx = uz * grid.nx + ux;
            if closed[n_idx] || grid.blocked[n_idx] {
                continue;
            }
            if dx != 0 && dz != 0 {
                let adj1 = cz * grid.nx + ux;
                let adj2 = uz * grid.nx + cx;
                if grid.blocked[adj1] || grid.blocked[adj2] {
                    continue;
                }
            }
            let terrain_mul = if !grid.goal_in_pool && grid.in_pool[n_idx] {
                6.5
            } else {
                1.0
            };
            let tentative_g = g_score[cur.idx] + step_mul * NAV_CELL_M * terrain_mul;
            if tentative_g < g_score[n_idx] {
                came_from[n_idx] = cur.idx;
                g_score[n_idx] = tentative_g;
                open.push(AStarNode {
                    idx: n_idx,
                    f_cost: tentative_g + heuristic(ux, uz),
                });
            }
        }
    }

    if !reached {
        return vec![final_goal];
    }

    let mut raw_pts = Vec::new();
    let mut cur = goal_idx;
    while cur != start_idx && cur != usize::MAX {
        raw_pts.push(grid.cell_to_world(cur % grid.nx, cur / grid.nx));
        cur = came_from[cur];
    }
    raw_pts.reverse();
    if raw_pts.is_empty() {
        return vec![final_goal];
    }

    // String-pull intermediate waypoints along clear corridors
    let mut smoothed = Vec::new();
    let mut anchor = [start[0], 0.0, start[2]];
    let mut i = 0;
    while i < raw_pts.len() {
        let mut furthest = i;
        for j in (i + 1)..raw_pts.len() {
            if grid.segment_clear(anchor, raw_pts[j]) {
                furthest = j;
            }
        }
        let wp = raw_pts[furthest];
        smoothed.push(wp);
        anchor = wp;
        i = furthest + 1;
    }

    if let Some(last) = smoothed.last_mut() {
        let d = ((last[0] - final_goal[0]).powi(2) + (last[2] - final_goal[2]).powi(2)).sqrt();
        if d < 0.45 {
            *last = final_goal;
        } else {
            smoothed.push(final_goal);
        }
    } else {
        smoothed.push(final_goal);
    }
    smoothed
}

pub fn pick_roam_point(
    cell: &CellEnvironmentSnapshot,
    entities: &[SimEntity],
    mover_ref_id: &str,
    origin: [f32; 3],
    radius_m: f32,
    seed_step: usize,
) -> Option<([f32; 3], f32)> {
    const PROMENADE_CANDIDATES: [[f32; 3]; 10] = [
        [-4.0, 0.0, -2.0],
        [-4.0, 0.0, 2.0],
        [4.0, 0.0, -2.0],
        [4.0, 0.0, 2.0],
        [-2.2, 0.0, 3.85],
        [2.2, 0.0, 3.85],
        [-2.2, 0.0, -3.85],
        [2.2, 0.0, -3.85],
        [-3.2, 0.0, -3.3],
        [3.2, 0.0, 3.3],
    ];
    let grid = NavGrid::from_world(cell, entities, mover_ref_id, origin, false);
    let n = PROMENADE_CANDIDATES.len();
    for offset in 0..n {
        let cand = PROMENADE_CANDIDATES[(seed_step + offset) % n];
        let d_origin = ((cand[0] - origin[0]).powi(2) + (cand[2] - origin[2]).powi(2)).sqrt();
        if d_origin < 1.8 || d_origin > radius_m.max(4.0) + 3.0 {
            continue;
        }
        if grid.is_point_clear(cand[0], cand[2], true) {
            let yaw = (-cand[0]).atan2(-cand[2]).to_degrees();
            return Some((cand, yaw));
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::WaterPoolSpec;
    use std::collections::BTreeMap;

    fn test_cell() -> CellEnvironmentSnapshot {
        CellEnvironmentSnapshot {
            cell_editor_id: "sanctuary:cell_sanctuary_pool".to_string(),
            display_name: "The Sanctuary".to_string(),
            interior: true,
            ambient_temp_k: 294.15,
            bounds_m: [14.0, 6.0, 14.0],
            water_pool: Some(WaterPoolSpec {
                center: [0.0, -0.55, 0.0],
                size: [6.0, 1.1, 6.0],
                temp_k: 301.15,
                clarity: 0.92,
                initial_fill: 1.0,
            }),
            soundscape: None,
            location_grade: None,
            weather_profile: None,
        }
    }

    /// Minimal prop entity for collision tests: a 2m wall piece or solid item.
    fn blocker(
        ref_id: &str,
        pos: [f32; 3],
        rot_yaw_deg: f32,
        dims: [f32; 3],
        flags: u32,
    ) -> SimEntity {
        SimEntity {
            entity_id: 1,
            ref_id: ref_id.to_string(),
            base_editor_id: "core:bldg_wall_segment_2m".to_string(),
            form_id: oasis_core::form_id::FormId(0x01010100),
            display_name: ref_id.to_string(),
            kind: "Prefab:Wall".to_string(),
            mesh_archetype: "wall".to_string(),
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
            position: pos,
            rotation_deg: [0.0, rot_yaw_deg, 0.0],
            rotation_quat: [0.0, 0.0, 0.0, 1.0],
            mass_kg: 1000.0,
            volume_m3: 1.0,
            dimensions_m: dims,
            activators: Vec::new(),
            scripts: Vec::new(),
            collision_flags: flags,
            plane: CollisionMap::plane_of_y(pos[1]),
            state_open: false,
            scale: 1.0,
            posture: "static".to_string(),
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
            last_progress_pos: pos,
            look_target_id: None,
            last_speech: None,
            target_exotic_boost: 0.0,
            composition_mg: BTreeMap::new(),
            actor_parts: BTreeMap::new(),
            walk_surface: None,
            material: crate::MaterialGpuState::default(),
        }
    }

    #[test]
    fn route_around_pool_avoids_water_when_goal_is_dry() {
        let cell = test_cell();
        let route = plan_foot_route(
            &cell,
            &[],
            "sebile_01",
            [0.0, 0.0, -3.9],
            [0.0, 0.0, 3.9],
            false,
        );
        assert!(route.len() >= 2, "Expected multi-waypoint detour around pool");
        for wp in &route {
            let inside_pool = wp[0].abs() < 2.95 && wp[2].abs() < 2.95;
            assert!(!inside_pool, "Waypoint {:?} cut through the water pool", wp);
        }
    }

    /// SOLID_OBJECT|BLOCKS_PROJECTILE|WALL_NORTH, same bits forge-pack authored
    /// for `core:bldg_wall_segment_2m` in building_kit.yaml.
    const WALL_FLAGS: u32 = oasis_core::records::collision::SOLID_OBJECT
        | oasis_core::records::collision::BLOCKS_PROJECTILE
        | oasis_core::records::collision::WALL_NORTH;
    /// SOLID_OBJECT|WALL_NORTH — projectiles pass through the framed opening.
    const WINDOW_FLAGS: u32 = oasis_core::records::collision::SOLID_OBJECT
        | oasis_core::records::collision::WALL_NORTH;

    #[test]
    fn wall_blocks_nav_and_los_but_window_passes_sight() {
        // Wall spanning X at z = 0, 2m wide, blocking a north-south sightline.
        let wall = blocker("wall_n", [0.0, 0.0, 0.0], 0.0, [2.0, 3.0, 0.28], WALL_FLAGS);
        // Window wall in the same position: same footprint, no BLOCKS_PROJECTILE.
        let window = blocker("win_n", [0.0, 0.0, 0.0], 0.0, [2.0, 3.0, 0.28], WINDOW_FLAGS);

        let cmap_wall = CollisionMap::from_entities(&[wall], "mover");
        let cmap_win = CollisionMap::from_entities(&[window], "mover");

        // Nav: both block movement (SOLID_OBJECT), identical footprints.
        assert!(cmap_wall.blocks_nav_at(0.0, 0.0, 0));
        assert!(cmap_win.blocks_nav_at(0.0, 0.0, 0));

        // LoS: wall stops sight; window lets it through.
        let a = [0.0, 1.5, -2.0];
        let b = [0.0, 1.5, 2.0];
        assert!(
            !has_line_of_sight(a, b, 0, &cmap_wall),
            "Solid wall must block line of sight"
        );
        assert!(
            has_line_of_sight(a, b, 0, &cmap_win),
            "WallWindow must pass line of sight (no BLOCKS_PROJECTILE)"
        );
    }

    #[test]
    fn open_state_clears_blocking_and_planes_are_isolated() {
        // Same wall placed on the second story (y=3 -> plane 1).
        let wall_upstairs = blocker("wall_up", [0.0, 3.0, 0.0], 0.0, [2.0, 3.0, 0.28], WALL_FLAGS);
        let mut open_gate = blocker("gate", [0.0, 0.0, 0.0], 0.0, [2.0, 3.0, 0.28], WALL_FLAGS);
        open_gate.state_open = true;

        let cmap = CollisionMap::from_entities(&[wall_upstairs, open_gate], "mover");

        // Ground plane is clear: the only wall there is open, the other is upstairs.
        assert!(!cmap.blocks_nav_at(0.0, 0.0, 0), "Open gate must not block nav");
        assert!(has_line_of_sight([0.0, 1.5, -2.0], [0.0, 1.5, 2.0], 0, &cmap));
        // Upstairs plane is blocked and stops sight.
        assert!(cmap.blocks_nav_at(0.0, 0.0, 1), "Upstairs wall must block its own plane");
        assert!(!has_line_of_sight([0.0, 4.5, -2.0], [0.0, 4.5, 2.0], 1, &cmap));
    }

    #[test]
    fn rotated_wall_swaps_footprint_axes_and_wall_bits() {
        use oasis_core::records::collision::rotate_yaw_deg;

        // A north wall spans X (2m wide, 0.28m thick). Rotated 90deg to face
        // east, its footprint must span Z instead.
        let wall = blocker("wall_rot", [0.0, 0.0, 0.0], 90.0, [2.0, 3.0, 0.28], WALL_FLAGS);
        let cmap = CollisionMap::from_entities(&[wall], "mover");

        assert!(
            !cmap.blocks_nav_at(1.2, 0.0, 0),
            "Rotated wall footprint must not extend along X"
        );
        assert!(
            cmap.blocks_nav_at(0.0, 1.0, 0),
            "Rotated wall footprint must extend along Z"
        );

        // Directional bits: WALL_NORTH at yaw 90 becomes WALL_EAST.
        let rotated = rotate_yaw_deg(WALL_FLAGS, 90.0);
        assert_eq!(rotated & oasis_core::records::collision::WALL_NORTH, 0);
        assert!(rotated & oasis_core::records::collision::WALL_EAST != 0);
        assert_eq!(rotated & !oasis_core::records::collision::ALL, 0);
    }
}
