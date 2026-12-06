use crate::records::{ParticleCollisionPolicy, ParticleEmitterDef};
use crate::skeleton::{quat_normalize, quat_rotate_vec3, Quat};
use std::collections::BTreeMap;

pub const MAX_PARTICLE_CAPACITY: usize = 4096;
const PARTICLE_GRAVITY_MPS2: f32 = 9.81;

#[derive(Debug, Clone, Copy)]
pub enum ParticleCollider {
    Box {
        center: [f32; 3],
        half_extents: [f32; 3],
    },
    Sphere {
        center: [f32; 3],
        radius: f32,
    },
}

#[derive(Debug, Clone)]
pub struct ParticleEmitterInstance {
    pub ref_id: String,
    pub definition: ParticleEmitterDef,
    pub position: [f32; 3],
    pub rotation: Quat,
    pub enabled: bool,
    pub seed: u64,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ParticleRenderInstance {
    pub position: [f32; 3],
    pub size_m: f32,
    pub color_rgba: [f32; 4],
    pub emissive: f32,
}

pub struct ParticleSimulation {
    emitters: Vec<EmitterState>,
    templates: BTreeMap<String, usize>,
    positions: Vec<[f32; 3]>,
    velocities: Vec<[f32; 3]>,
    ages_s: Vec<f32>,
    stuck: Vec<bool>,
    emitter_indices: Vec<usize>,
    counts: Vec<usize>,
    random_states: Vec<u64>,
    emission_accumulators: Vec<f32>,
}

struct EmitterState {
    ref_id: String,
    definition: ParticleEmitterDef,
    position: [f32; 3],
    rotation: Quat,
    enabled: bool,
}

impl ParticleSimulation {
    pub fn new(emitters: Vec<ParticleEmitterInstance>) -> Result<Self, String> {
        let capacity = emitters.iter().try_fold(0usize, |total, emitter| {
            if emitter.definition.max_particles == 0
                || !emitter.definition.lifetime_s.is_finite()
                || emitter.definition.lifetime_s <= 0.0
                || !emitter.definition.emission_rate_hz.is_finite()
                || emitter.definition.emission_rate_hz < 0.0
            {
                return Err(format!(
                    "Particle emitter '{}' has invalid rate, lifetime, or capacity",
                    emitter.ref_id
                ));
            }
            total
                .checked_add(emitter.definition.max_particles)
                .filter(|&sum| sum <= MAX_PARTICLE_CAPACITY)
                .ok_or_else(|| {
                    format!(
                        "Particle emitters exceed the global capacity of {MAX_PARTICLE_CAPACITY}"
                    )
                })
        })?;

        let count = emitters.len();
        let mut random_states = Vec::with_capacity(count);
        let states = emitters
            .into_iter()
            .map(|emitter| {
                random_states.push(emitter.seed.max(1));
                EmitterState {
                    ref_id: emitter.ref_id,
                    definition: emitter.definition,
                    position: emitter.position,
                    rotation: quat_normalize(emitter.rotation),
                    enabled: emitter.enabled,
                }
            })
            .collect();

        Ok(Self {
            emitters: states,
            templates: BTreeMap::new(),
            positions: Vec::with_capacity(capacity),
            velocities: Vec::with_capacity(capacity),
            ages_s: Vec::with_capacity(capacity),
            stuck: Vec::with_capacity(capacity),
            emitter_indices: Vec::with_capacity(capacity),
            counts: vec![0; count],
            random_states,
            emission_accumulators: vec![0.0; count],
        })
    }

    pub fn register_template(&mut self, editor_id: String, definition: ParticleEmitterDef) {
        if let Some(&idx) = self.templates.get(&editor_id) {
            self.emitters[idx].definition = definition;
            return;
        }
        let idx = self.emitters.len();
        self.emitters.push(EmitterState {
            ref_id: format!("__template::{editor_id}"),
            definition,
            position: [0.0; 3],
            rotation: [0.0, 0.0, 0.0, 1.0],
            enabled: false,
        });
        self.counts.push(0);
        self.random_states.push(emitter_seed(0x9E37_79B9_7F4A_7C15, &editor_id));
        self.emission_accumulators.push(0.0);
        self.templates.insert(editor_id, idx);
    }

    pub fn spawn_burst(
        &mut self,
        editor_id: &str,
        origin: [f32; 3],
        base_velocity: [f32; 3],
        count: usize,
    ) {
        let Some(&emitter_index) = self.templates.get(editor_id) else {
            return;
        };
        let max_particles = self.emitters[emitter_index].definition.max_particles;
        for _ in 0..count {
            if self.positions.len() >= MAX_PARTICLE_CAPACITY
                || self.counts[emitter_index] >= max_particles
            {
                break;
            }
            let definition = &self.emitters[emitter_index].definition;
            let vel = std::array::from_fn(|axis| {
                base_velocity[axis]
                    + definition.initial_velocity_mps[axis]
                    + definition.velocity_spread_mps[axis]
                        * next_unit(&mut self.random_states[emitter_index])
            });
            self.positions.push(origin);
            self.velocities.push(vel);
            self.ages_s.push(0.0);
            self.stuck.push(false);
            self.emitter_indices.push(emitter_index);
            self.counts[emitter_index] += 1;
        }
    }

    pub fn emitter_enabled(&self, ref_id: &str) -> Result<bool, String> {
        let index = self.emitter_index(ref_id)?;
        Ok(self.emitters[index].enabled)
    }

    /// Every live emitter ref_id (templates excluded).
    pub fn emitter_ref_ids(&self) -> Vec<String> {
        self.emitters
            .iter()
            .filter(|e| !e.ref_id.starts_with("__template::"))
            .map(|e| e.ref_id.clone())
            .collect()
    }

    pub fn set_emitter_enabled(&mut self, ref_id: &str, enabled: bool) -> Result<(), String> {
        let index = self.emitter_index(ref_id)?;
        self.emitters[index].enabled = enabled;
        Ok(())
    }

    pub fn step(&mut self, dt: f32) {
        self.step_with_collision(dt, &[], |_, _| f32::NEG_INFINITY);
    }

    pub fn step_with_collision(
        &mut self,
        dt: f32,
        colliders: &[ParticleCollider],
        ground_y: impl Fn(f32, f32) -> f32,
    ) {
        let dt = dt.clamp(0.0, 0.1);
        let mut index = 0;
        while index < self.positions.len() {
            self.ages_s[index] += dt;
            if self.ages_s[index]
                >= self.emitters[self.emitter_indices[index]]
                    .definition
                    .lifetime_s
            {
                self.remove_particle(index);
                continue;
            }
            if !self.stuck[index] {
                let def = &self.emitters[self.emitter_indices[index]].definition;
                let drag_factor = (1.0 - def.drag.max(0.0) * dt).max(0.0);
                let vel = &mut self.velocities[index];
                vel[0] = (vel[0] + def.acceleration_mps2[0] * dt) * drag_factor;
                vel[1] = (vel[1] + (def.acceleration_mps2[1] - PARTICLE_GRAVITY_MPS2 * def.gravity_scale) * dt)
                    * drag_factor;
                vel[2] = (vel[2] + def.acceleration_mps2[2] * dt) * drag_factor;
                for axis in 0..3 {
                    self.positions[index][axis] += vel[axis] * dt;
                }
                if def.collision_policy != ParticleCollisionPolicy::None {
                    let radius = def.particle_radius_m.max(0.001);
                    let floor = ground_y(self.positions[index][0], self.positions[index][2]);
                    let mut hit_normal = None;
                    let mut hit_push = [0.0f32; 3];
                    if floor.is_finite() && self.positions[index][1] - radius < floor {
                        hit_normal = Some([0.0, 1.0, 0.0]);
                        hit_push = [0.0, floor + radius - self.positions[index][1], 0.0];
                    } else {
                        for col in colliders {
                            if let Some((n, push)) = collide_particle(self.positions[index], radius, *col) {
                                hit_normal = Some(n);
                                hit_push = push;
                                break;
                            }
                        }
                    }
                    if let Some(n) = hit_normal {
                        for axis in 0..3 {
                            self.positions[index][axis] += hit_push[axis];
                        }
                        match def.collision_policy {
                            ParticleCollisionPolicy::None => {}
                            ParticleCollisionPolicy::KillOnHit => {
                                self.remove_particle(index);
                                continue;
                            }
                            ParticleCollisionPolicy::Stick => {
                                self.velocities[index] = [0.0; 3];
                                self.stuck[index] = true;
                            }
                            ParticleCollisionPolicy::Collide => {
                                let v = self.velocities[index];
                                let vn = v[0] * n[0] + v[1] * n[1] + v[2] * n[2];
                                if vn < 0.0 {
                                    let rest = def.restitution.clamp(0.0, 1.0);
                                    let fric = (1.0 - def.friction.clamp(0.0, 1.0)).max(0.0);
                                    let vt = [v[0] - n[0] * vn, v[1] - n[1] * vn, v[2] - n[2] * vn];
                                    self.velocities[index] = [
                                        vt[0] * fric - n[0] * vn * rest,
                                        vt[1] * fric - n[1] * vn * rest,
                                        vt[2] * fric - n[2] * vn * rest,
                                    ];
                                }
                            }
                        }
                    }
                }
            }
            index += 1;
        }

        for emitter_index in 0..self.emitters.len() {
            let emitter = &self.emitters[emitter_index];
            if !emitter.enabled {
                continue;
            }
            let emission_rate_hz = emitter.definition.emission_rate_hz;
            let max_particles = emitter.definition.max_particles;
            self.emission_accumulators[emitter_index] += emission_rate_hz * dt;
            while self.emission_accumulators[emitter_index] >= 1.0
                && self.counts[emitter_index] < max_particles
            {
                self.spawn(emitter_index);
                self.emission_accumulators[emitter_index] -= 1.0;
            }
            if self.counts[emitter_index] == max_particles {
                self.emission_accumulators[emitter_index] =
                    self.emission_accumulators[emitter_index].fract();
            }
        }
    }

    pub fn render_instances(&self) -> Vec<ParticleRenderInstance> {
        self.positions
            .iter()
            .zip(&self.ages_s)
            .zip(&self.emitter_indices)
            .map(|((&position, &age), &emitter_index)| {
                let definition = &self.emitters[emitter_index].definition;
                let t = (age / definition.lifetime_s).clamp(0.0, 1.0);
                ParticleRenderInstance {
                    position,
                    size_m: lerp(definition.size_start_m, definition.size_end_m, t),
                    color_rgba: std::array::from_fn(|axis| {
                        lerp(
                            definition.color_start_rgba[axis],
                            definition.color_end_rgba[axis],
                            t,
                        )
                    }),
                    emissive: definition.emissive,
                }
            })
            .collect()
    }

    pub fn len(&self) -> usize {
        self.positions.len()
    }

    fn emitter_index(&self, ref_id: &str) -> Result<usize, String> {
        let mut matches = self
            .emitters
            .iter()
            .enumerate()
            .filter(|(_, emitter)| emitter.ref_id == ref_id)
            .map(|(index, _)| index);
        let Some(index) = matches.next() else {
            return Err(format!("Particle emitter ref '{ref_id}' was not found"));
        };
        if matches.next().is_some() {
            return Err(format!("Particle emitter ref '{ref_id}' is ambiguous"));
        }
        Ok(index)
    }

    fn spawn(&mut self, emitter_index: usize) {
        let emitter = &self.emitters[emitter_index];
        let definition = &emitter.definition;
        let local_velocity = std::array::from_fn(|axis| {
            definition.initial_velocity_mps[axis]
                + definition.velocity_spread_mps[axis]
                    * next_unit(&mut self.random_states[emitter_index])
        });
        self.positions.push(emitter.position);
        self.velocities
            .push(quat_rotate_vec3(emitter.rotation, local_velocity));
        self.ages_s.push(0.0);
        self.stuck.push(false);
        self.emitter_indices.push(emitter_index);
        self.counts[emitter_index] += 1;
    }

    fn remove_particle(&mut self, index: usize) {
        let emitter_index = self.emitter_indices.swap_remove(index);
        self.positions.swap_remove(index);
        self.velocities.swap_remove(index);
        self.ages_s.swap_remove(index);
        self.stuck.swap_remove(index);
        self.counts[emitter_index] -= 1;
    }
}

fn collide_particle(pos: [f32; 3], radius: f32, col: ParticleCollider) -> Option<([f32; 3], [f32; 3])> {
    match col {
        ParticleCollider::Sphere { center, radius: r } => {
            let d = [pos[0] - center[0], pos[1] - center[1], pos[2] - center[2]];
            let dist_sq = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
            let min_d = radius + r;
            if dist_sq >= min_d * min_d {
                return None;
            }
            let dist = dist_sq.sqrt();
            let n = if dist > 1e-5 { [d[0] / dist, d[1] / dist, d[2] / dist] } else { [0.0, 1.0, 0.0] };
            let pen = min_d - dist;
            Some((n, [n[0] * pen, n[1] * pen, n[2] * pen]))
        }
        ParticleCollider::Box { center, half_extents } => {
            let rel = [pos[0] - center[0], pos[1] - center[1], pos[2] - center[2]];
            let clamped = [
                rel[0].clamp(-half_extents[0], half_extents[0]),
                rel[1].clamp(-half_extents[1], half_extents[1]),
                rel[2].clamp(-half_extents[2], half_extents[2]),
            ];
            let diff = [rel[0] - clamped[0], rel[1] - clamped[1], rel[2] - clamped[2]];
            let dist_sq = diff[0] * diff[0] + diff[1] * diff[1] + diff[2] * diff[2];
            if dist_sq >= radius * radius {
                return None;
            }
            let dist = dist_sq.sqrt();
            if dist > 1e-5 {
                let n = [diff[0] / dist, diff[1] / dist, diff[2] / dist];
                let pen = radius - dist;
                Some((n, [n[0] * pen, n[1] * pen, n[2] * pen]))
            } else {
                let pen_x = half_extents[0] - rel[0].abs();
                let pen_y = half_extents[1] - rel[1].abs();
                let pen_z = half_extents[2] - rel[2].abs();
                if pen_y <= pen_x && pen_y <= pen_z {
                    let s = if rel[1] >= 0.0 { 1.0 } else { -1.0 };
                    Some(([0.0, s, 0.0], [0.0, s * (pen_y + radius), 0.0]))
                } else if pen_x <= pen_z {
                    let s = if rel[0] >= 0.0 { 1.0 } else { -1.0 };
                    Some(([s, 0.0, 0.0], [s * (pen_x + radius), 0.0, 0.0]))
                } else {
                    let s = if rel[2] >= 0.0 { 1.0 } else { -1.0 };
                    Some(([0.0, 0.0, s], [0.0, 0.0, s * (pen_z + radius)]))
                }
            }
        }
    }
}

fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

fn next_unit(state: &mut u64) -> f32 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    let bits = (*state >> 40) as u32;
    (bits as f32 / ((1u32 << 24) as f32)) * 2.0 - 1.0
}

pub fn emitter_seed(world_seed: u64, ref_id: &str) -> u64 {
    ref_id
        .bytes()
        .fold(world_seed ^ 0xcbf29ce484222325, |hash, byte| {
            (hash ^ u64::from(byte)).wrapping_mul(0x100000001b3)
        })
        .max(1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::records::ParticleCollisionPolicy;

    fn emitter(
        ref_id: &str,
        seed: u64,
        enabled: bool,
        max_particles: usize,
    ) -> ParticleEmitterInstance {
        ParticleEmitterInstance {
            ref_id: ref_id.to_string(),
            definition: ParticleEmitterDef {
                emission_rate_hz: 60.0,
                lifetime_s: 0.05,
                initial_velocity_mps: [0.0, 1.0, 0.0],
                velocity_spread_mps: [0.2, 0.1, 0.2],
                acceleration_mps2: [0.0, -0.5, 0.0],
                size_start_m: 0.1,
                size_end_m: 0.02,
                color_start_rgba: [1.0, 0.4, 0.1, 1.0],
                color_end_rgba: [1.0, 0.8, 0.2, 0.0],
                emissive: 2.0,
                temperature_k: 780.0,
                collision_policy: ParticleCollisionPolicy::None,
                max_particles,
                ..ParticleEmitterDef::default()
            },
            position: [1.0, 2.0, 3.0],
            rotation: [0.0, 0.0, 0.0, 1.0],
            enabled,
            seed,
        }
    }

    #[test]
    fn fixed_seed_produces_repeatable_particles_and_lifetimes() {
        let make_sim = || ParticleSimulation::new(vec![emitter("flame", 42, true, 16)]).unwrap();
        let mut a = make_sim();
        let mut b = make_sim();
        for _ in 0..3 {
            a.step(1.0 / 60.0);
            b.step(1.0 / 60.0);
        }
        assert_eq!(a.render_instances(), b.render_instances());
        assert_eq!(a.len(), 3);
        a.set_emitter_enabled("flame", false).unwrap();
        for _ in 0..4 {
            a.step(1.0 / 60.0);
        }
        assert_eq!(a.len(), 0);
    }

    #[test]
    fn particle_capacity_is_bounded_and_emitters_toggle_independently() {
        let mut second = emitter("second", 2, false, 2);
        second.position = [10.0, 2.0, 3.0];
        let mut simulation =
            ParticleSimulation::new(vec![emitter("first", 1, true, 2), second]).unwrap();
        for _ in 0..10 {
            simulation.step(1.0 / 60.0);
        }
        assert_eq!(simulation.len(), 2);
        assert!(!simulation.emitter_enabled("second").unwrap());
        simulation.set_emitter_enabled("first", false).unwrap();
        simulation.set_emitter_enabled("second", true).unwrap();
        for _ in 0..3 {
            simulation.step(1.0 / 60.0);
        }
        assert_eq!(simulation.len(), 2);
        assert!(simulation
            .render_instances()
            .iter()
            .all(|particle| particle.position[0] > 9.0));
    }

    #[test]
    fn rejects_total_capacity_above_global_limit() {
        assert!(ParticleSimulation::new(vec![
            emitter("first", 1, true, MAX_PARTICLE_CAPACITY),
            emitter("second", 2, true, 1),
        ])
        .is_err());
    }

    #[test]
    fn gravity_particles_collide_stick_kill_and_burst() {
        let mut sim = ParticleSimulation::new(vec![]).unwrap();
        let bounce_def = ParticleEmitterDef {
            lifetime_s: 2.0,
            initial_velocity_mps: [0.0, 0.0, 0.0],
            velocity_spread_mps: [0.0; 3],
            gravity_scale: 1.0,
            restitution: 0.5,
            friction: 0.2,
            particle_radius_m: 0.05,
            collision_policy: ParticleCollisionPolicy::Collide,
            max_particles: 16,
            ..ParticleEmitterDef::default()
        };
        sim.register_template("core:bounce".into(), bounce_def);
        sim.spawn_burst("core:bounce", [0.0, 0.3, 0.0], [0.0, 0.0, 0.0], 2);
        assert_eq!(sim.len(), 2);
        for _ in 0..30 {
            sim.step_with_collision(1.0 / 60.0, &[], |_, _| 0.0);
        }
        assert!(sim.render_instances().iter().all(|p| p.position[1] >= 0.049));

        let kill_def = ParticleEmitterDef {
            lifetime_s: 2.0,
            initial_velocity_mps: [0.0, -5.0, 0.0],
            velocity_spread_mps: [0.0; 3],
            gravity_scale: 1.0,
            particle_radius_m: 0.05,
            collision_policy: ParticleCollisionPolicy::KillOnHit,
            max_particles: 8,
            ..ParticleEmitterDef::default()
        };
        sim.register_template("core:kill".into(), kill_def);
        sim.spawn_burst("core:kill", [0.0, 0.2, 0.0], [0.0, -5.0, 0.0], 2);
        for _ in 0..15 {
            sim.step_with_collision(1.0 / 60.0, &[ParticleCollider::Box { center: [0.0, 0.0, 0.0], half_extents: [1.0, 0.05, 1.0] }], |_, _| 0.0);
        }
        assert_eq!(sim.len(), 2);
    }
}
