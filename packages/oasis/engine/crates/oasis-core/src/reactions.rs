use serde::{Deserialize, Serialize};

use crate::skeleton::BehaviourWeights;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReactionEvent {
    JumpLand,
    MoveStop,
    HeavySwing,
    BodyBump,
    TurnPivot,
    WaterEntry,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum BehaviourKind {
    Lean,
    ArmsSpread,
    HeadBob,
    SquashStretch,
    Reach,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ReactionRow {
    pub event: ReactionEvent,
    pub intensity: f32,
    pub impulse_local: [f32; 3],
    pub duration_s: f32,
    pub behaviours: Vec<BehaviourKind>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ReactionsDef {
    pub schema_version: u32,
    pub rows: Vec<ReactionRow>,
}

#[derive(Debug, Clone)]
struct ActiveReaction {
    row: ReactionRow,
    remaining_s: f32,
    scale: f32,
    reach_dir_local: [f32; 3],
}

#[derive(Debug, Clone, Default)]
pub struct ReactionPlayer {
    active: Vec<ActiveReaction>,
}

impl ReactionPlayer {
    pub fn new() -> Self {
        Self { active: Vec::new() }
    }

    pub fn has_active(&self, event: ReactionEvent) -> bool {
        self.active.iter().any(|a| a.row.event == event)
    }

    pub fn trigger(&mut self, def: &ReactionsDef, event: ReactionEvent, scale: f32, reach_dir_local: [f32; 3]) -> Option<[f32; 3]> {
        let row = def.rows.iter().find(|r| r.event == event)?.clone();
        let s = scale.clamp(0.1, 2.5);
        let imp = [
            row.impulse_local[0] * s,
            row.impulse_local[1] * s,
            row.impulse_local[2] * s,
        ];
        self.active.push(ActiveReaction {
            remaining_s: row.duration_s.max(0.05),
            row,
            scale: s,
            reach_dir_local,
        });
        Some(imp)
    }

    pub fn step_and_weights(&mut self, dt: f32) -> BehaviourWeights {
        let mut out = BehaviourWeights::default();
        self.active.retain_mut(|a| {
            a.remaining_s -= dt;
            a.remaining_s > 0.0
        });
        for a in &self.active {
            let t = (a.remaining_s / a.row.duration_s.max(0.05)).clamp(0.0, 1.0);
            let w = a.row.intensity * a.scale * t;
            for b in &a.row.behaviours {
                match b {
                    BehaviourKind::Lean => out.lean += w,
                    BehaviourKind::ArmsSpread => out.arms_spread += w,
                    BehaviourKind::HeadBob => out.head_bob += w,
                    BehaviourKind::SquashStretch => out.squash_stretch += w,
                    BehaviourKind::Reach => {
                        out.reach_weight = (out.reach_weight + w).min(1.0);
                        out.reach_dir = a.reach_dir_local;
                    }
                }
            }
        }
        out.lean = out.lean.clamp(0.0, 1.5);
        out.arms_spread = out.arms_spread.clamp(0.0, 1.5);
        out.head_bob = out.head_bob.clamp(0.0, 1.5);
        out.squash_stretch = out.squash_stretch.clamp(0.0, 1.5);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reactions_yaml_parses_and_decays() {
        let yaml = r#"
schema_version: 1
rows:
  - event: jump_land
    intensity: 0.9
    impulse_local: [0.0, -2.4, 0.2]
    duration_s: 0.36
    behaviours: [squash_stretch, arms_spread, head_bob]
"#;
        let def: ReactionsDef = serde_yaml::from_str(yaml).unwrap();
        let mut player = ReactionPlayer::new();
        let imp = player
            .trigger(&def, ReactionEvent::JumpLand, 1.0, [0.0, 0.0, 1.0])
            .expect("jump_land row");
        assert!(imp[1] < -2.0);
        let w0 = player.step_and_weights(0.05);
        assert!(w0.squash_stretch > 0.5);
        assert!(w0.arms_spread > 0.5);
        let w1 = player.step_and_weights(0.40);
        assert_eq!(w1.squash_stretch, 0.0);
    }
}
