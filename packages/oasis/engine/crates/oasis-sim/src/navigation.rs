use crate::{CellEnvironmentSnapshot, SimEntity};
use serde::{Deserialize, Serialize};
use std::cmp::Ordering;
use std::collections::BinaryHeap;

pub const NAV_CELL_M: f32 = 0.40;
pub const WALL_INSET_M: f32 = 0.48;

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
enum NavObstacle {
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
        let half_x = (cell.bounds_m[0] * 0.5 - WALL_INSET_M).max(2.0);
        let half_z = (cell.bounds_m[2] * 0.5 - WALL_INSET_M).max(2.0);
        let nx = ((half_x * 2.0) / NAV_CELL_M).ceil().max(4.0) as usize + 1;
        let nz = ((half_z * 2.0) / NAV_CELL_M).ceil().max(4.0) as usize + 1;
        let min_x = -half_x;
        let min_z = -half_z;

        let mut obstacles = Vec::new();
        for ent in entities {
            if ent.ref_id == mover_ref_id {
                continue;
            }
            if ent.base_editor_id == "core:item_basalt_pillar" {
                let r = 0.46 * ent.scale + 0.36;
                obstacles.push(NavObstacle::Circle {
                    x: ent.position[0],
                    z: ent.position[2],
                    r2: r * r,
                });
            } else if ent.base_editor_id == "core:item_poolside_lounge" {
                let hx = 1.28 * ent.scale + 0.34;
                let hz = 0.51 * ent.scale + 0.34;
                obstacles.push(NavObstacle::Box2D {
                    min_x: ent.position[0] - hx,
                    max_x: ent.position[0] + hx,
                    min_z: ent.position[2] - hz,
                    max_z: ent.position[2] + hz,
                });
            } else if ent.kind == "Light" && ent.position[1] < 1.3 && ent.dimensions_m[1] > 0.25 {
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
            }),
            location_grade: None,
            weather_profile: None,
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
}
