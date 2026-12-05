//! Rest-volume fluids: Basins hold liters of a Substance; FluidEmitters drain
//! a fixed budget into the Basin below them. Liters are conserved exactly
//! (tank + basins is constant) except for the explicit `add_liters` API.

use oasis_core::records::{BasinDef, FluidEmitterDef, SubstanceDef};
use std::collections::BTreeMap;

/// Basins are axis-aligned boxes. shortcut: no rotation or non-box shapes;
/// revisit when open-top meshes (buckets with tapered walls) are authored.
#[derive(Debug, Clone)]
pub struct Basin {
    pub ref_id: String,
    pub center: [f32; 3],
    pub size: [f32; 3],
    pub substance: String,
    pub volume_l: f32,
    /// Migrated `water_pool`: its box height tracks this basin's fill level.
    pub drives_legacy_pool: bool,
}

impl Basin {
    pub fn from_def(ref_id: String, center: [f32; 3], def: &BasinDef) -> Self {
        let mut b = Self {
            ref_id,
            center,
            size: def.size,
            substance: def.substance.clone(),
            volume_l: 0.0,
            drives_legacy_pool: false,
        };
        b.volume_l = b.capacity_l() * def.initial_fill.clamp(0.0, 1.0);
        b
    }

    pub fn capacity_l(&self) -> f32 {
        self.size[0] * self.size[1] * self.size[2] * 1000.0
    }

    pub fn floor_y(&self) -> f32 {
        self.center[1] - self.size[1] * 0.5
    }

    pub fn level_m(&self) -> f32 {
        self.volume_l / 1000.0 / (self.size[0] * self.size[2])
    }

    pub fn surface_y(&self) -> f32 {
        self.floor_y() + self.level_m()
    }

    pub fn contains_xz(&self, x: f32, z: f32) -> bool {
        (x - self.center[0]).abs() <= self.size[0] * 0.5 && (z - self.center[2]).abs() <= self.size[2] * 0.5
    }

    pub fn free_l(&self) -> f32 {
        (self.capacity_l() - self.volume_l).max(0.0)
    }
}

#[derive(Debug, Clone)]
pub struct FluidEmitterState {
    pub ref_id: String,
    pub position: [f32; 3],
    pub substance: String,
    pub flow_lps: f32,
    pub tank_l: f32,
    /// Liters taken from the tank but not yet turned into a particle.
    pub pending_l: f32,
    pub initial_velocity_mps: [f32; 3],
    pub enabled: bool,
}

impl FluidEmitterState {
    pub fn from_def(ref_id: String, position: [f32; 3], def: &FluidEmitterDef, enabled: bool) -> Self {
        Self {
            ref_id,
            position,
            substance: def.substance.clone(),
            flow_lps: def.flow_lps,
            tank_l: def.budget_l,
            pending_l: 0.0,
            initial_velocity_mps: def.initial_velocity_mps,
            enabled,
        }
    }
}

pub const MAX_FLUID_PARTICLES: usize = 2000;
const GRAVITY: f32 = 9.81;
/// Flat ground at y = 0. shortcut: ignores entity colliders; sample the
/// collision world once fluids must land on furniture.
const GROUND_Y: f32 = 0.0;
/// Below this speed a particle inside a full basin settles onto its surface.
const REST_SPEED_MPS: f32 = 0.25;
/// Pours shorter than this skip particles and move liters straight across.
const MIN_VISIBLE_DROP_M: f32 = 0.25;

#[derive(Debug, Clone)]
pub struct FluidParticle {
    pub pos: [f32; 3],
    pub vel: [f32; 3],
    pub substance: String,
    pub liters: f32,
    /// Seconds spent resting on the ground while a basin could take it back.
    pub rest_s: f32,
}

/// Resting ground drops fade over this long, then rejoin the nearest basin.
pub const DRAIN_FADE_S: f32 = 1.2;

#[derive(Debug, Default)]
pub struct ParticlePool {
    pub particles: Vec<FluidParticle>,
    rng: u64,
}

impl ParticlePool {
    pub fn liters(&self) -> f32 {
        self.particles.iter().map(|p| p.liters).sum()
    }

    pub fn is_full(&self) -> bool {
        self.particles.len() >= MAX_FLUID_PARTICLES
    }

    fn rand(&mut self) -> f32 {
        self.rng = self.rng.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407) | 1;
        ((self.rng >> 40) as f32 / (1u64 << 24) as f32) * 2.0 - 1.0
    }
}

fn particle_liters(def: &SubstanceDef) -> f32 {
    4.0 / 3.0 * std::f32::consts::PI * def.particle_radius_m.powi(3) * 1000.0
}

/// Index of the basin an emitter pours into: the highest same-substance basin
/// under the emitter whose footprint contains it and whose surface is below it.
pub fn target_basin(basins: &[Basin], e: &FluidEmitterState) -> Option<usize> {
    basins
        .iter()
        .enumerate()
        .filter(|(_, b)| {
            b.substance == e.substance && b.contains_xz(e.position[0], e.position[2]) && b.surface_y() <= e.position[1]
        })
        .max_by(|(_, a), (_, b)| a.floor_y().total_cmp(&b.floor_y()))
        .map(|(i, _)| i)
}

/// Emitters shed liters as particles that fall and merge into basins on
/// contact. Short drops, or a full particle pool, move liters straight into
/// the basin below instead. Liters never appear or vanish.
pub fn step_fluids(
    basins: &mut [Basin],
    emitters: &mut [FluidEmitterState],
    pool: &mut ParticlePool,
    substances: &BTreeMap<String, SubstanceDef>,
    dt: f32,
) {
    for ei in 0..emitters.len() {
        if !emitters[ei].enabled || emitters[ei].tank_l <= 0.0 {
            continue;
        }
        let target = target_basin(basins, &emitters[ei]);
        if target.is_some_and(|i| basins[i].free_l() <= 0.0) {
            continue;
        }
        let moved = (emitters[ei].flow_lps * dt).min(emitters[ei].tank_l);
        emitters[ei].tank_l -= moved;
        emitters[ei].pending_l += moved;
        let drop = target.map_or(f32::INFINITY, |i| emitters[ei].position[1] - basins[i].surface_y());
        let def = substances.get(&emitters[ei].substance);
        if let (Some(def), true) = (def, drop >= MIN_VISIBLE_DROP_M) {
            let each = particle_liters(def);
            while emitters[ei].pending_l >= each && !pool.is_full() {
                emitters[ei].pending_l -= each;
                let jitter = [pool.rand() * 0.03, 0.0, pool.rand() * 0.03];
                let e = &emitters[ei];
                pool.particles.push(FluidParticle {
                    pos: [e.position[0] + jitter[0], e.position[1], e.position[2] + jitter[2]],
                    vel: e.initial_velocity_mps,
                    substance: e.substance.clone(),
                    liters: each,
                    rest_s: 0.0,
                });
            }
        }
        // Whatever could not become particles goes where it would have landed.
        let e = &mut emitters[ei];
        match target {
            Some(i) if def.is_none() || drop < MIN_VISIBLE_DROP_M || pool.is_full() => {
                let put = e.pending_l.min(basins[i].free_l());
                e.pending_l -= put;
                basins[i].volume_l += put;
                e.tank_l += e.pending_l;
                e.pending_l = 0.0;
            }
            None if pool.is_full() => {
                e.tank_l += e.pending_l;
                e.pending_l = 0.0;
            }
            _ => {}
        }
    }
    step_particles(basins, pool, substances, dt);
}

fn step_particles(basins: &mut [Basin], pool: &mut ParticlePool, substances: &BTreeMap<String, SubstanceDef>, dt: f32) {
    let mut kept = Vec::with_capacity(pool.particles.len());
    for mut p in std::mem::take(&mut pool.particles) {
        let prev_y = p.pos[1];
        // Viscosity damps velocity exponentially: water barely, honey a lot.
        let visc = substances.get(&p.substance).map_or(0.001, |d| d.viscosity_pa_s);
        let damp = (-visc * 20.0 * dt).exp();
        p.vel[1] -= GRAVITY * dt;
        for v in &mut p.vel {
            *v *= damp;
        }
        for k in 0..3 {
            p.pos[k] += p.vel[k] * dt;
        }
        // Falling past the surface in one step counts as entering the basin.
        let basin = basins.iter_mut().find(|b| {
            b.substance == p.substance
                && b.contains_xz(p.pos[0], p.pos[2])
                && p.pos[1] <= b.surface_y()
                && prev_y >= b.floor_y()
        });
        if let Some(b) = basin {
            if b.free_l() >= p.liters {
                b.volume_l += p.liters;
                continue;
            }
            // Full basin: the drop rebounds off the surface and eventually runs over.
            p.pos[1] = b.surface_y() + 0.001;
            p.vel[1] = p.vel[1].abs() * 0.3;
        } else if p.pos[1] <= GROUND_Y {
            p.pos[1] = GROUND_Y;
            p.vel = [p.vel[0] * 0.6, p.vel[1].abs() * 0.2, p.vel[2] * 0.6];
            if p.vel.iter().map(|v| v * v).sum::<f32>().sqrt() < REST_SPEED_MPS {
                p.vel = [0.0; 3];
                // Resting drops fade, then drain back into the nearest basin that can take them.
                let nearest = basins
                    .iter_mut()
                    .filter(|b| b.substance == p.substance && b.free_l() >= p.liters)
                    .min_by(|a, b| {
                        let d = |b: &Basin| (b.center[0] - p.pos[0]).powi(2) + (b.center[2] - p.pos[2]).powi(2);
                        d(a).total_cmp(&d(b))
                    });
                if let Some(b) = nearest {
                    p.rest_s += dt;
                    if p.rest_s >= DRAIN_FADE_S {
                        b.volume_l += p.liters;
                        continue;
                    }
                }
            }
        }
        kept.push(p);
    }
    pool.particles = kept;
}

/// Knocks `speed`-proportional droplets out of the basin surface at `pos`.
/// Returns how many droplets were shed (liters move basin -> particles).
pub fn splash(
    basin: &mut Basin,
    pool: &mut ParticlePool,
    def: &SubstanceDef,
    pos: [f32; 3],
    speed: f32,
) -> usize {
    let each = particle_liters(def);
    let wanted = ((speed * 6.0) as usize).min(40);
    let n = wanted
        .min(MAX_FLUID_PARTICLES.saturating_sub(pool.particles.len()))
        .min((basin.volume_l / each) as usize);
    for _ in 0..n {
        let (rx, rz, ry) = (pool.rand(), pool.rand(), pool.rand().abs());
        pool.particles.push(FluidParticle {
            pos: [pos[0], basin.surface_y() + 0.02, pos[2]],
            vel: [rx * speed * 0.5, 1.0 + ry * speed * 0.6, rz * speed * 0.5],
            substance: basin.substance.clone(),
            liters: each,
            rest_s: 0.0,
        });
    }
    basin.volume_l -= n as f32 * each;
    n
}

/// Bow wave: low droplets thrown ahead of and beside a body moving through the basin.
/// `dir` is the horizontal unit heading.
pub fn wade_splash(
    basin: &mut Basin,
    pool: &mut ParticlePool,
    def: &SubstanceDef,
    pos: [f32; 3],
    dir: [f32; 2],
    speed: f32,
) -> usize {
    let each = particle_liters(def);
    let n = ((speed * 3.0).ceil() as usize)
        .min(MAX_FLUID_PARTICLES.saturating_sub(pool.particles.len()))
        .min((basin.volume_l / each) as usize);
    let side = [-dir[1], dir[0]];
    for _ in 0..n {
        let (lat, fwd, up) = (pool.rand(), pool.rand().abs(), pool.rand().abs());
        let off = 0.3 + fwd * 0.2;
        pool.particles.push(FluidParticle {
            pos: [
                pos[0] + dir[0] * off + side[0] * lat * 0.25,
                basin.surface_y() + 0.02,
                pos[2] + dir[1] * off + side[1] * lat * 0.25,
            ],
            vel: [
                dir[0] * speed * (0.8 + fwd * 0.4) + side[0] * lat * speed * 0.7,
                0.5 + up * 0.6,
                dir[1] * speed * (0.8 + fwd * 0.4) + side[1] * lat * speed * 0.7,
            ],
            substance: basin.substance.clone(),
            liters: each,
            rest_s: 0.0,
        });
    }
    basin.volume_l -= n as f32 * each;
    n
}

pub fn total_liters(basins: &[Basin], emitters: &[FluidEmitterState], pool: &ParticlePool) -> f32 {
    basins.iter().map(|b| b.volume_l).sum::<f32>()
        + emitters.iter().map(|e| e.tank_l + e.pending_l).sum::<f32>()
        + pool.liters()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bucket(fill: f32) -> Basin {
        Basin::from_def(
            "bucket".into(),
            [0.0, 0.2, 0.0],
            &BasinDef { size: [0.4, 0.4, 0.4], substance: "core:substance_water".into(), initial_fill: fill },
        )
    }

    fn water() -> BTreeMap<String, SubstanceDef> {
        let def = SubstanceDef {
            state: oasis_core::records::SubstanceState::Fluid,
            density_kg_m3: 1000.0,
            color_rgba: [0.2, 0.6, 0.9, 0.7],
            particle_radius_m: 0.04,
            material_mg_per_liter: [("H2O".to_string(), 1_000_000u64)].into(),
            viscosity_pa_s: 0.001,
            surface_tension_n_m: 0.072,
            friction_angle_deg: 0.0,
            cohesion: 0.0,
        };
        [("core:substance_water".to_string(), def)].into()
    }

    fn tap(tank_l: f32, y: f32) -> FluidEmitterState {
        FluidEmitterState {
            ref_id: "tap".into(),
            position: [0.0, y, 0.0],
            substance: "core:substance_water".into(),
            flow_lps: 2.0,
            tank_l,
            pending_l: 0.0,
            initial_velocity_mps: [0.0; 3],
            enabled: true,
        }
    }

    fn run(basins: &mut [Basin], emitters: &mut [FluidEmitterState], pool: &mut ParticlePool, secs: f32) {
        let subs = water();
        for _ in 0..(secs * 60.0) as usize {
            step_fluids(basins, emitters, pool, &subs, 1.0 / 60.0);
        }
    }

    #[test]
    fn pour_becomes_particles_that_merge_and_conserve_liters() {
        let mut basins = vec![bucket(0.0)];
        let mut emitters = vec![tap(100.0, 1.0)];
        let mut pool = ParticlePool::default();
        let before = total_liters(&basins, &emitters, &pool);
        let subs = water();
        let mut saw_airborne = false;
        for _ in 0..120 {
            step_fluids(&mut basins, &mut emitters, &mut pool, &subs, 1.0 / 60.0);
            saw_airborne |= !pool.particles.is_empty();
            assert!((total_liters(&basins, &emitters, &pool) - before).abs() < 0.01);
        }
        assert!(saw_airborne, "a 1 m pour must show particles");
        run(&mut basins, &mut emitters, &mut pool, 60.0);
        assert!((basins[0].volume_l - 64.0).abs() < 0.3, "bucket full, got {}", basins[0].volume_l);
        assert!((total_liters(&basins, &emitters, &pool) - before).abs() < 0.01);
    }

    #[test]
    fn pouring_with_no_basin_puddles_on_the_ground_up_to_the_particle_cap() {
        let mut basins: Vec<Basin> = vec![];
        let mut emitters = vec![tap(10_000.0, 1.0)];
        emitters[0].flow_lps = 200.0;
        let mut pool = ParticlePool::default();
        run(&mut basins, &mut emitters, &mut pool, 20.0);
        assert_eq!(pool.particles.len(), MAX_FLUID_PARTICLES);
        assert!(pool.particles.iter().all(|p| p.pos[1] >= GROUND_Y));
        assert!(emitters[0].tank_l > 0.0, "excess held in the tank");
        let landed = pool.particles.iter().filter(|p| p.vel == [0.0; 3]).count();
        assert!(landed > 100, "only {landed} settled");
    }

    #[test]
    fn splash_moves_liters_from_basin_to_airborne_particles_that_return() {
        let subs = water();
        let mut basin = bucket(1.0);
        let mut pool = ParticlePool::default();
        let before = basin.volume_l;
        let n = splash(&mut basin, &mut pool, &subs["core:substance_water"],         [0.0, 0.4, 0.0], 1.0);
                assert!(n >= 5);
        assert!((basin.volume_l + pool.liters() - before).abs() < 1e-3);
        let mut basins = vec![basin];
        let airborne_total = basins[0].volume_l + pool.liters();
        run(&mut basins, &mut [], &mut pool, 10.0);
        assert!((basins[0].volume_l + pool.liters() - airborne_total).abs() < 1e-3);
        assert!(basins[0].volume_l > before - n as f32 * particle_liters(&subs["core:substance_water"]) + 1.0, "some droplets rejoin");
        assert!(pool.particles.iter().all(|p| p.pos[1] >= GROUND_Y));
        assert!(pool.particles.is_empty(), "ground drops fade and drain back to the basin");
        assert!((basins[0].volume_l - before).abs() < 1e-3);
    }

    #[test]
    fn viscosity_slows_a_thick_fluid_more_than_water() {
        let mut subs = water();
        let mut honey = subs["core:substance_water"].clone();
        honey.viscosity_pa_s = 10.0;
        subs.insert("honey".into(), honey);
        let mut pool = ParticlePool::default();
        for s in ["core:substance_water", "honey"] {
            pool.particles.push(FluidParticle { pos: [3.0, 5.0, 3.0], vel: [4.0, 0.0, 0.0], substance: s.into(), liters: 0.1, rest_s: 0.0 });
        }
        step_particles(&mut [], &mut pool, &subs, 0.5);
        assert!(pool.particles[1].vel[0] < pool.particles[0].vel[0] * 0.2);
    }

    #[test]
    fn short_drop_transfers_directly_and_mismatched_substance_never_enters() {
        let mut basins = vec![bucket(0.0)];
        let mut emitters = vec![tap(10.0, 0.1)];
        let mut pool = ParticlePool::default();
        run(&mut basins, &mut emitters, &mut pool, 1.0);
        assert!(pool.particles.is_empty());
        assert!((basins[0].volume_l - 2.0).abs() < 0.01);

        let mut basins = vec![bucket(0.5)];
        let mut sand = tap(10.0, 1.0);
        sand.substance = "core:substance_sand".into();
        let mut emitters = vec![sand];
        let before = basins[0].volume_l;
        run(&mut basins, &mut emitters, &mut ParticlePool::default(), 3.0);
        assert_eq!(basins[0].volume_l, before);
    }
}
