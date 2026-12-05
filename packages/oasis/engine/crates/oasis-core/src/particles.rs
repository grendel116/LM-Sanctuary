use crate::records::ParticleEmitterDef;
use crate::skeleton::{quat_normalize, quat_rotate_vec3, Quat};

pub const MAX_PARTICLE_CAPACITY: usize = 4096;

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
    positions: Vec<[f32; 3]>,
    velocities: Vec<[f32; 3]>,
    ages_s: Vec<f32>,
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
            positions: Vec::with_capacity(capacity),
            velocities: Vec::with_capacity(capacity),
            ages_s: Vec::with_capacity(capacity),
            emitter_indices: Vec::with_capacity(capacity),
            counts: vec![0; count],
            random_states,
            emission_accumulators: vec![0.0; count],
        })
    }

    pub fn emitter_enabled(&self, ref_id: &str) -> Result<bool, String> {
        let index = self.emitter_index(ref_id)?;
        Ok(self.emitters[index].enabled)
    }

    pub fn set_emitter_enabled(&mut self, ref_id: &str, enabled: bool) -> Result<(), String> {
        let index = self.emitter_index(ref_id)?;
        self.emitters[index].enabled = enabled;
        Ok(())
    }

    pub fn step(&mut self, dt: f32) {
        let dt = dt.clamp(0.0, 0.1);
        let mut index = 0;
        while index < self.positions.len() {
            self.ages_s[index] += dt;
            if self.ages_s[index]
                >= self.emitters[self.emitter_indices[index]]
                    .definition
                    .lifetime_s
            {
                let emitter_index = self.emitter_indices.swap_remove(index);
                self.positions.swap_remove(index);
                self.velocities.swap_remove(index);
                self.ages_s.swap_remove(index);
                self.counts[emitter_index] -= 1;
            } else {
                let emitter = &self.emitters[self.emitter_indices[index]];
                let velocity = &mut self.velocities[index];
                for axis in 0..3 {
                    velocity[axis] += emitter.definition.acceleration_mps2[axis] * dt;
                    self.positions[index][axis] += velocity[axis] * dt;
                }
                index += 1;
            }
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
        self.emitter_indices.push(emitter_index);
        self.counts[emitter_index] += 1;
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
}
