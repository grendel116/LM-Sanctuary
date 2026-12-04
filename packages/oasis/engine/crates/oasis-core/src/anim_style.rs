use serde::{Deserialize, Serialize};

use crate::skeleton::{
    quat_conj, quat_from_axis_angle, quat_mul, quat_normalize, quat_slerp, AnimationClip,
    BoneKeyframe, Quat,
};

fn quat_to_axis_angle(q: Quat) -> ([f32; 3], f32) {
    let mut q = quat_normalize(q);
    if q[3] < 0.0 {
        q = [-q[0], -q[1], -q[2], -q[3]];
    }
    let w = q[3].clamp(-1.0, 1.0);
    let angle = 2.0 * w.acos();
    let s = (1.0 - w * w).max(0.0).sqrt();
    if s < 1e-6 {
        ([0.0, 1.0, 0.0], 0.0)
    } else {
        ([q[0] / s, q[1] / s, q[2] / s], angle)
    }
}

/// Import-time animation styling presets applied to retargeted HKX clips.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ClipStyle {
    Natural,
    Lively,
    Toon,
    Snappy,
    Heavy,
}

#[derive(Debug, Clone, Copy)]
struct StyleParams {
    amp_scale: f32,
    rate_scale: f32,
    trim_s: f32,
    timing_snap: f32,
    smooth_passes: u32,
}

impl ClipStyle {
    fn params(self) -> StyleParams {
        match self {
            Self::Natural => StyleParams {
                amp_scale: 1.0,
                rate_scale: 1.0,
                trim_s: 1.0,
                timing_snap: 0.0,
                smooth_passes: 0,
            },
            Self::Lively => StyleParams {
                amp_scale: 1.12,
                rate_scale: 1.05,
                trim_s: 1.0,
                timing_snap: 0.15,
                smooth_passes: 0,
            },
            Self::Toon => StyleParams {
                amp_scale: 1.35,
                rate_scale: 1.0,
                trim_s: 1.0,
                timing_snap: 0.45,
                smooth_passes: 0,
            },
            Self::Snappy => StyleParams {
                amp_scale: 0.60,
                rate_scale: 1.60,
                trim_s: 0.65,
                timing_snap: 0.25,
                smooth_passes: 0,
            },
            Self::Heavy => StyleParams {
                amp_scale: 1.12,
                rate_scale: 0.78,
                trim_s: 1.0,
                timing_snap: 0.10,
                smooth_passes: 2,
            },
        }
    }
}

fn mean_quat(keys: &[BoneKeyframe]) -> Quat {
    let first = keys[0].rotation_quat();
    let mut sum = [0.0f32; 4];
    for k in keys {
        let mut q = k.rotation_quat();
        let dot = q[0] * first[0] + q[1] * first[1] + q[2] * first[2] + q[3] * first[3];
        if dot < 0.0 {
            q = [-q[0], -q[1], -q[2], -q[3]];
        }
        sum[0] += q[0];
        sum[1] += q[1];
        sum[2] += q[2];
        sum[3] += q[3];
    }
    quat_normalize(sum)
}

fn mean_pos(keys: &[BoneKeyframe]) -> [f32; 3] {
    let n = keys.len() as f32;
    let mut sum = [0.0f32; 3];
    for k in keys {
        sum[0] += k.pos_offset[0];
        sum[1] += k.pos_offset[1];
        sum[2] += k.pos_offset[2];
    }
    [sum[0] / n, sum[1] / n, sum[2] / n]
}

fn scale_quat_around_mean(q: Quat, q_mean: Quat, amp_scale: f32) -> Quat {
    if (amp_scale - 1.0).abs() < 1e-4 {
        return quat_normalize(q);
    }
    let rel = quat_mul(quat_conj(q_mean), q);
    let (axis, angle) = quat_to_axis_angle(rel);
    let scaled_angle = (angle * amp_scale).clamp(-std::f32::consts::PI * 0.92, std::f32::consts::PI * 0.92);
    quat_normalize(quat_mul(q_mean, quat_from_axis_angle(axis, scaled_angle)))
}

/// Applies a `ClipStyle` in place to a retargeted `AnimationClip`.
pub fn apply_clip_style(clip: &mut AnimationClip, style: ClipStyle) {
    if style == ClipStyle::Natural {
        return;
    }
    let p = style.params();
    let mut dur = clip.duration_s.max(1e-4);

    if p.trim_s < 1.0 {
        let trim_end = dur * p.trim_s.clamp(0.05, 1.0);
        for track in clip.tracks.values_mut() {
            if track.len() <= 1 {
                continue;
            }
            let mut trimmed: Vec<BoneKeyframe> = track
                .iter()
                .filter(|k| k.time_s <= trim_end + 1e-5)
                .cloned()
                .collect();
            if trimmed.is_empty() {
                trimmed.push(track[0].clone());
            }
            *track = trimmed;
        }
        dur = trim_end;
    }

    for track in clip.tracks.values_mut() {
        if track.is_empty() {
            continue;
        }
        let q_mean = mean_quat(track);
        let p_mean = mean_pos(track);

        for k in track.iter_mut() {
            let scaled_q = scale_quat_around_mean(k.rotation_quat(), q_mean, p.amp_scale);
            k.rot_quat = Some(scaled_q);
            k.rot_deg = [0.0; 3];
            k.pos_offset = [
                p_mean[0] + (k.pos_offset[0] - p_mean[0]) * p.amp_scale,
                p_mean[1] + (k.pos_offset[1] - p_mean[1]) * p.amp_scale,
                p_mean[2] + (k.pos_offset[2] - p_mean[2]) * p.amp_scale,
            ];

            if p.timing_snap > 0.0 && dur > 1e-4 {
                let u = (k.time_s / dur).clamp(0.0, 1.0);
                let smooth = u * u * (3.0 - 2.0 * u);
                let warped = (1.0 - p.timing_snap) * u + p.timing_snap * smooth;
                k.time_s = warped * dur;
            }

            if (p.rate_scale - 1.0).abs() > 1e-4 {
                k.time_s /= p.rate_scale;
            }
        }

        for _ in 0..p.smooth_passes {
            if track.len() >= 3 {
                let prev_quats: Vec<Quat> = track.iter().map(|k| k.rotation_quat()).collect();
                for i in 1..(track.len() - 1) {
                    let lr = quat_slerp(prev_quats[i - 1], prev_quats[i + 1], 0.5);
                    track[i].rot_quat = Some(quat_normalize(quat_slerp(prev_quats[i], lr, 0.5)));
                }
            }
        }
    }

    if (p.rate_scale - 1.0).abs() > 1e-4 {
        dur /= p.rate_scale;
    }
    clip.duration_s = dur;
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn sample_clip() -> AnimationClip {
        let mut tracks = BTreeMap::new();
        tracks.insert(
            "upper_arm_r".to_string(),
            vec![
                BoneKeyframe {
                    time_s: 0.0,
                    rot_deg: [0.0, 0.0, 0.0],
                    rot_quat: Some(quat_from_axis_angle([0.0, 0.0, 1.0], -0.4)),
                    pos_offset: [0.0, 0.0, 0.0],
                },
                BoneKeyframe {
                    time_s: 0.25,
                    rot_deg: [0.0, 0.0, 0.0],
                    rot_quat: Some(quat_from_axis_angle([0.0, 0.0, 1.0], 0.0)),
                    pos_offset: [0.0, 0.1, 0.0],
                },
                BoneKeyframe {
                    time_s: 0.50,
                    rot_deg: [0.0, 0.0, 0.0],
                    rot_quat: Some(quat_from_axis_angle([0.0, 0.0, 1.0], 0.4)),
                    pos_offset: [0.0, 0.2, 0.0],
                },
                BoneKeyframe {
                    time_s: 1.00,
                    rot_deg: [0.0, 0.0, 0.0],
                    rot_quat: Some(quat_from_axis_angle([0.0, 0.0, 1.0], 0.0)),
                    pos_offset: [0.0, 0.0, 0.0],
                },
            ],
        );
        AnimationClip {
            schema_version: 1,
            name: "test".to_string(),
            duration_s: 1.0,
            looping: false,
            tracks,
        }
    }

    #[test]
    fn toon_exaggerates_amplitude_and_warps_timing() {
        let mut clip = sample_clip();
        apply_clip_style(&mut clip, ClipStyle::Toon);
        let keys = &clip.tracks["upper_arm_r"];
        let (_, angle_0) = quat_to_axis_angle(keys[0].rotation_quat());
        assert!(angle_0.abs() > 0.4, "toon should exaggerate angle, got {angle_0}");
        assert!((clip.duration_s - 1.0).abs() < 1e-4);
        assert!(keys[1].time_s < 0.25, "smoothstep warp should pull 0.25 earlier");
    }

    #[test]
    fn snappy_trims_speeds_up_and_dampens() {
        let mut clip = sample_clip();
        apply_clip_style(&mut clip, ClipStyle::Snappy);
        let keys = &clip.tracks["upper_arm_r"];
        assert!(clip.duration_s < 0.5, "snappy should trim and speed up duration: {}", clip.duration_s);
        assert_eq!(keys.len(), 3, "last key at 1.0s should be trimmed");
    }

    #[test]
    fn heavy_slows_and_smooths_jitter() {
        let mut clip = sample_clip();
        clip.tracks.get_mut("upper_arm_r").unwrap()[1].rot_quat =
            Some(quat_from_axis_angle([0.0, 0.0, 1.0], 0.85));
        apply_clip_style(&mut clip, ClipStyle::Heavy);
        assert!(clip.duration_s > 1.2, "heavy should slow playback: {}", clip.duration_s);
        let (_, angle_1) = quat_to_axis_angle(clip.tracks["upper_arm_r"][1].rotation_quat());
        assert!(angle_1 < 0.75, "heavy should smooth out spike jitter, got {angle_1}");
    }
}
