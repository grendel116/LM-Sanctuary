use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct AudioMixerConfig {
    #[serde(default = "default_schema_v1")]
    pub schema_version: u32,
    #[serde(default = "default_gain")]
    pub master: f32,
    #[serde(default = "default_gain")]
    pub sfx: f32,
    #[serde(default = "default_ambient")]
    pub ambient: f32,
    #[serde(default = "default_gain")]
    pub dialogue: f32,
    #[serde(default = "default_ui")]
    pub ui: f32,
}

fn default_schema_v1() -> u32 {
    1
}
fn default_gain() -> f32 {
    1.0
}
fn default_ambient() -> f32 {
    0.75
}
fn default_ui() -> f32 {
    0.85
}

impl Default for AudioMixerConfig {
    fn default() -> Self {
        Self {
            schema_version: 1,
            master: 1.0,
            sfx: 1.0,
            ambient: 0.75,
            dialogue: 1.0,
            ui: 0.85,
        }
    }
}

impl AudioMixerConfig {
    pub fn validate(&self) -> Result<(), String> {
        if self.schema_version != 1 {
            return Err(format!("Unsupported audio_mixer schema_version {}", self.schema_version));
        }
        for (name, v) in [
            ("master", self.master),
            ("sfx", self.sfx),
            ("ambient", self.ambient),
            ("dialogue", self.dialogue),
            ("ui", self.ui),
        ] {
            if !v.is_finite() || !(0.0..=2.0).contains(&v) {
                return Err(format!("audio_mixer.{name} ({v}) must be in [0.0, 2.0]"));
            }
        }
        Ok(())
    }

    pub fn from_yaml_str(raw: &str) -> Result<Self, String> {
        let cfg: Self = serde_yaml::from_str(raw)
            .map_err(|e| format!("Invalid audio_mixer.yaml: {e}"))?;
        cfg.validate()?;
        Ok(cfg)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PhysicsConfig {
    #[serde(default = "default_schema_v1")]
    pub schema_version: u32,
    #[serde(default = "default_tick_hz")]
    pub tick_hz: u32,
    #[serde(default = "default_gravity")]
    pub gravity_mps2: f32,
    #[serde(default = "default_solver_iters")]
    pub solver_iterations: u32,
    #[serde(default = "default_sleep_lin")]
    pub sleep_linear_threshold: f32,
    #[serde(default = "default_sleep_ang")]
    pub sleep_angular_threshold: f32,
}

fn default_tick_hz() -> u32 {
    60
}
fn default_gravity() -> f32 {
    -9.81
}
fn default_solver_iters() -> u32 {
    6
}
fn default_sleep_lin() -> f32 {
    0.02
}
fn default_sleep_ang() -> f32 {
    0.04
}

impl Default for PhysicsConfig {
    fn default() -> Self {
        Self {
            schema_version: 1,
            tick_hz: 60,
            gravity_mps2: -9.81,
            solver_iterations: 6,
            sleep_linear_threshold: 0.02,
            sleep_angular_threshold: 0.04,
        }
    }
}

impl PhysicsConfig {
    pub fn validate(&self) -> Result<(), String> {
        if self.schema_version != 1 {
            return Err(format!("Unsupported physics_config schema_version {}", self.schema_version));
        }
        if !(15..=240).contains(&self.tick_hz) {
            return Err(format!("physics_config.tick_hz ({}) must be in [15, 240]", self.tick_hz));
        }
        if !self.gravity_mps2.is_finite() || self.gravity_mps2.abs() > 100.0 {
            return Err(format!("physics_config.gravity_mps2 ({}) out of bounds", self.gravity_mps2));
        }
        if !(1..=32).contains(&self.solver_iterations) {
            return Err(format!(
                "physics_config.solver_iterations ({}) must be in [1, 32]",
                self.solver_iterations
            ));
        }
        if !self.sleep_linear_threshold.is_finite() || self.sleep_linear_threshold < 0.0 {
            return Err("physics_config.sleep_linear_threshold must be >= 0".to_string());
        }
        if !self.sleep_angular_threshold.is_finite() || self.sleep_angular_threshold < 0.0 {
            return Err("physics_config.sleep_angular_threshold must be >= 0".to_string());
        }
        Ok(())
    }

    pub fn from_yaml_str(raw: &str) -> Result<Self, String> {
        let cfg: Self = serde_yaml::from_str(raw)
            .map_err(|e| format!("Invalid physics_config.yaml: {e}"))?;
        cfg.validate()?;
        Ok(cfg)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Default)]
pub struct ControlsBindingsFile {
    #[serde(default = "default_schema_v1")]
    pub schema_version: u32,
    #[serde(default)]
    pub bindings: BTreeMap<String, String>,
    #[serde(default)]
    pub gamepad: BTreeMap<String, String>,
}
