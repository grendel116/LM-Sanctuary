use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const MAX_BONES: usize = 128;

pub type Mat4 = [f32; 16];
/// Unit quaternion `[x, y, z, w]`.
pub type Quat = [f32; 4];

pub fn mat4_identity() -> Mat4 {
    [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]
}

pub fn mat4_mul(a: &Mat4, b: &Mat4) -> Mat4 {
    let mut out = [0.0f32; 16];
    for c in 0..4 {
        for r in 0..4 {
            out[c * 4 + r] = a[r] * b[c * 4]
                + a[4 + r] * b[c * 4 + 1]
                + a[8 + r] * b[c * 4 + 2]
                + a[12 + r] * b[c * 4 + 3];
        }
    }
    out
}

pub fn mat4_translation(t: [f32; 3]) -> Mat4 {
    [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        t[0], t[1], t[2], 1.0,
    ]
}

pub fn mat4_from_euler_xyz_deg(deg: [f32; 3]) -> Mat4 {
    mat4_from_quat_pos(quat_from_euler_xyz_deg(deg), [0.0, 0.0, 0.0])
}

#[inline]
pub fn quat_identity() -> Quat {
    [0.0, 0.0, 0.0, 1.0]
}

#[inline]
pub fn quat_normalize(q: Quat) -> Quat {
    let len2 = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3];
    if len2 <= 1e-12 {
        return quat_identity();
    }
    let inv = 1.0 / len2.sqrt();
    [q[0] * inv, q[1] * inv, q[2] * inv, q[3] * inv]
}

#[inline]
pub fn quat_conj(q: Quat) -> Quat {
    [-q[0], -q[1], -q[2], q[3]]
}

#[inline]
pub fn quat_mul(a: Quat, b: Quat) -> Quat {
    [
        a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
        a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
        a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
        a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
    ]
}

#[inline]
pub fn quat_rotate_vec3(q: Quat, v: [f32; 3]) -> [f32; 3] {
    let qv = [q[0], q[1], q[2]];
    let t = [
        2.0 * (qv[1] * v[2] - qv[2] * v[1]),
        2.0 * (qv[2] * v[0] - qv[0] * v[2]),
        2.0 * (qv[0] * v[1] - qv[1] * v[0]),
    ];
    [
        v[0] + q[3] * t[0] + (qv[1] * t[2] - qv[2] * t[1]),
        v[1] + q[3] * t[1] + (qv[2] * t[0] - qv[0] * t[2]),
        v[2] + q[3] * t[2] + (qv[0] * t[1] - qv[1] * t[0]),
    ]
}

pub fn quat_from_axis_angle(axis: [f32; 3], rad: f32) -> Quat {
    let len = (axis[0] * axis[0] + axis[1] * axis[1] + axis[2] * axis[2]).sqrt();
    if len <= 1e-6 || rad.abs() <= 1e-7 {
        return quat_identity();
    }
    let half = 0.5 * rad;
    let s = half.sin() / len;
    quat_normalize([axis[0] * s, axis[1] * s, axis[2] * s, half.cos()])
}

/// Intrinsic Z * Y * X rotation matching `mat4_from_euler_xyz_deg`.
pub fn quat_from_euler_xyz_deg(deg: [f32; 3]) -> Quat {
    let qx = quat_from_axis_angle([1.0, 0.0, 0.0], deg[0].to_radians());
    let qy = quat_from_axis_angle([0.0, 1.0, 0.0], deg[1].to_radians());
    let qz = quat_from_axis_angle([0.0, 0.0, 1.0], deg[2].to_radians());
    quat_normalize(quat_mul(qz, quat_mul(qy, qx)))
}

pub fn quat_between_vectors(from_v: [f32; 3], to_v: [f32; 3]) -> Quat {
    let fl = (from_v[0] * from_v[0] + from_v[1] * from_v[1] + from_v[2] * from_v[2]).sqrt();
    let tl = (to_v[0] * to_v[0] + to_v[1] * to_v[1] + to_v[2] * to_v[2]).sqrt();
    if fl <= 1e-6 || tl <= 1e-6 {
        return quat_identity();
    }
    let a = [from_v[0] / fl, from_v[1] / fl, from_v[2] / fl];
    let b = [to_v[0] / tl, to_v[1] / tl, to_v[2] / tl];
    let d = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]).clamp(-1.0, 1.0);
    if d > 0.9999 {
        return quat_identity();
    }
    if d < -0.9999 {
        let axis = if a[0].abs() < 0.8 {
            [0.0, a[2], -a[1]]
        } else {
            [-a[2], 0.0, a[0]]
        };
        return quat_from_axis_angle(axis, std::f32::consts::PI);
    }
    let c = [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ];
    quat_normalize([c[0], c[1], c[2], 1.0 + d])
}

pub fn quat_slerp(a: Quat, b_in: Quat, t: f32) -> Quat {
    let t = t.clamp(0.0, 1.0);
    let mut b = b_in;
    let mut dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3];
    if dot < 0.0 {
        b = [-b[0], -b[1], -b[2], -b[3]];
        dot = -dot;
    }
    if dot > 0.9995 {
        return quat_normalize([
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t,
            a[3] + (b[3] - a[3]) * t,
        ]);
    }
    let theta_0 = dot.clamp(-1.0, 1.0).acos();
    let theta = theta_0 * t;
    let sin_theta = theta.sin();
    let sin_theta_0 = theta_0.sin().max(1e-6);
    let s0 = theta.cos() - dot * sin_theta / sin_theta_0;
    let s1 = sin_theta / sin_theta_0;
    quat_normalize([
        s0 * a[0] + s1 * b[0],
        s0 * a[1] + s1 * b[1],
        s0 * a[2] + s1 * b[2],
        s0 * a[3] + s1 * b[3],
    ])
}

pub fn mat4_from_quat_pos(q_in: Quat, pos: [f32; 3]) -> Mat4 {
    let q = quat_normalize(q_in);
    let (x, y, z, w) = (q[0], q[1], q[2], q[3]);
    let xx = x * x;
    let yy = y * y;
    let zz = z * z;
    let xy = x * y;
    let xz = x * z;
    let yz = y * z;
    let wx = w * x;
    let wy = w * y;
    let wz = w * z;
    [
        1.0 - 2.0 * (yy + zz),
        2.0 * (xy + wz),
        2.0 * (xz - wy),
        0.0,
        2.0 * (xy - wz),
        1.0 - 2.0 * (xx + zz),
        2.0 * (yz + wx),
        0.0,
        2.0 * (xz + wy),
        2.0 * (yz - wx),
        1.0 - 2.0 * (xx + yy),
        0.0,
        pos[0],
        pos[1],
        pos[2],
        1.0,
    ]
}

pub fn mat4_from_trs(pos: [f32; 3], q: Quat, scale: [f32; 3]) -> Mat4 {
    let m = mat4_from_quat_pos(q, pos);
    [
        m[0] * scale[0],
        m[1] * scale[0],
        m[2] * scale[0],
        0.0,
        m[4] * scale[1],
        m[5] * scale[1],
        m[6] * scale[1],
        0.0,
        m[8] * scale[2],
        m[9] * scale[2],
        m[10] * scale[2],
        0.0,
        m[12],
        m[13],
        m[14],
        1.0,
    ]
}

pub fn mat4_inverse(m: &Mat4) -> Option<Mat4> {
    let mut a = [0.0f64; 16];
    let mut inv = [0.0f64; 16];
    for i in 0..16 {
        a[i] = m[i] as f64;
    }
    inv[0] = a[5] * a[10] * a[15] - a[5] * a[11] * a[14] - a[9] * a[6] * a[15]
        + a[9] * a[7] * a[14] + a[13] * a[6] * a[11] - a[13] * a[7] * a[10];
    inv[4] = -a[4] * a[10] * a[15] + a[4] * a[11] * a[14] + a[8] * a[6] * a[15]
        - a[8] * a[7] * a[14] - a[12] * a[6] * a[11] + a[12] * a[7] * a[10];
    inv[8] = a[4] * a[9] * a[15] - a[4] * a[11] * a[13] - a[8] * a[5] * a[15]
        + a[8] * a[7] * a[13] + a[12] * a[5] * a[11] - a[12] * a[7] * a[9];
    inv[12] = -a[4] * a[9] * a[14] + a[4] * a[10] * a[13] + a[8] * a[5] * a[14]
        - a[8] * a[6] * a[13] - a[12] * a[5] * a[10] + a[12] * a[6] * a[9];
    inv[1] = -a[1] * a[10] * a[15] + a[1] * a[11] * a[14] + a[9] * a[2] * a[15]
        - a[9] * a[3] * a[14] - a[13] * a[2] * a[11] + a[13] * a[3] * a[10];
    inv[5] = a[0] * a[10] * a[15] - a[0] * a[11] * a[14] - a[8] * a[2] * a[15]
        + a[8] * a[3] * a[14] + a[12] * a[2] * a[11] - a[12] * a[3] * a[10];
    inv[9] = -a[0] * a[9] * a[15] + a[0] * a[11] * a[13] + a[8] * a[1] * a[15]
        - a[8] * a[3] * a[13] - a[12] * a[1] * a[11] + a[12] * a[3] * a[9];
    inv[13] = a[0] * a[9] * a[14] - a[0] * a[10] * a[13] - a[8] * a[1] * a[14]
        + a[8] * a[2] * a[13] + a[12] * a[1] * a[10] - a[12] * a[2] * a[9];
    inv[2] = a[1] * a[6] * a[15] - a[1] * a[7] * a[14] - a[5] * a[2] * a[15]
        + a[5] * a[3] * a[14] + a[13] * a[2] * a[7] - a[13] * a[3] * a[6];
    inv[6] = -a[0] * a[6] * a[15] + a[0] * a[7] * a[14] + a[4] * a[2] * a[15]
        - a[4] * a[3] * a[14] - a[12] * a[2] * a[7] + a[12] * a[3] * a[6];
    inv[10] = a[0] * a[5] * a[15] - a[0] * a[7] * a[13] - a[4] * a[1] * a[15]
        + a[4] * a[3] * a[13] + a[12] * a[1] * a[7] - a[12] * a[3] * a[5];
    inv[14] = -a[0] * a[5] * a[14] + a[0] * a[6] * a[13] + a[4] * a[1] * a[14]
        - a[4] * a[2] * a[13] - a[12] * a[1] * a[6] + a[12] * a[2] * a[5];
    inv[3] = -a[1] * a[6] * a[11] + a[1] * a[7] * a[10] + a[5] * a[2] * a[11]
        - a[5] * a[3] * a[10] - a[9] * a[2] * a[7] + a[9] * a[3] * a[6];
    inv[7] = a[0] * a[6] * a[11] - a[0] * a[7] * a[10] - a[4] * a[2] * a[11]
        + a[4] * a[3] * a[10] + a[8] * a[2] * a[7] - a[8] * a[3] * a[6];
    inv[11] = -a[0] * a[5] * a[11] + a[0] * a[7] * a[9] + a[4] * a[1] * a[11]
        - a[4] * a[3] * a[9] - a[8] * a[1] * a[7] + a[8] * a[3] * a[5];
    inv[15] = a[0] * a[5] * a[10] - a[0] * a[6] * a[9] - a[4] * a[1] * a[10]
        + a[4] * a[2] * a[9] + a[8] * a[1] * a[6] - a[8] * a[2] * a[5];

    let det = a[0] * inv[0] + a[1] * inv[4] + a[2] * inv[8] + a[3] * inv[12];
    if det.abs() < 1e-10 {
        return None;
    }
    let inv_det = 1.0 / det;
    let mut out = [0.0f32; 16];
    for i in 0..16 {
        out[i] = (inv[i] * inv_det) as f32;
    }
    Some(out)
}

pub fn quat_from_mat4(m: &Mat4) -> Quat {
    let m00 = m[0];
    let m10 = m[1];
    let m20 = m[2];
    let m01 = m[4];
    let m11 = m[5];
    let m21 = m[6];
    let m02 = m[8];
    let m12 = m[9];
    let m22 = m[10];
    let trace = m00 + m11 + m22;
    let q = if trace > 0.0 {
        let s = (trace + 1.0).sqrt() * 2.0;
        [(m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s]
    } else if m00 > m11 && m00 > m22 {
        let s = (1.0 + m00 - m11 - m22).sqrt() * 2.0;
        [0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s]
    } else if m11 > m22 {
        let s = (1.0 + m11 - m00 - m22).sqrt() * 2.0;
        [(m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s]
    } else {
        let s = (1.0 + m22 - m00 - m11).sqrt() * 2.0;
        [(m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s]
    };
    quat_normalize(q)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BoneDef {
    pub name: String,
    pub parent: Option<String>,
    /// Local offset relative to parent in meters.
    pub rest_pos: [f32; 3],
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BoneSocket {
    pub name: String,
    pub parent_bone: String,
    #[serde(default)]
    pub local_pos: [f32; 3],
    #[serde(default)]
    pub local_euler_deg: [f32; 3],
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SkeletonDef {
    pub schema_version: u32,
    pub bones: Vec<BoneDef>,
    #[serde(default)]
    pub retarget_aliases: BTreeMap<String, String>,
    #[serde(default)]
    pub sockets: BTreeMap<String, BoneSocket>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub rest_rotations: BTreeMap<String, Quat>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub inverse_bind_matrices: BTreeMap<String, Mat4>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub morph_bone_deltas: BTreeMap<String, BTreeMap<String, [f32; 3]>>,
}

#[derive(Debug, Clone)]
pub struct CompiledSkeleton {
    pub names: Vec<String>,
    pub parent_indices: Vec<Option<usize>>,
    pub rest_local_pos: Vec<[f32; 3]>,
    pub rest_local_rot: Vec<Quat>,
    pub rest_world_pos: Vec<[f32; 3]>,
    pub inv_bind_mats: Vec<Mat4>,
    pub name_to_idx: BTreeMap<String, usize>,
    pub retarget_aliases: BTreeMap<String, String>,
    pub sockets: BTreeMap<String, BoneSocket>,
    pub morph_bone_deltas: BTreeMap<String, Vec<[f32; 3]>>,
}

pub fn is_upper_body_bone(name: &str) -> bool {
    let lb = name.to_ascii_lowercase();
    !(matches!(lb.as_str(), "pelvis" | "root" | "hips")
        || lb.starts_with("thigh")
        || lb.starts_with("calf")
        || lb.starts_with("foot")
        || lb.starts_with("toe")
        || lb.starts_with("ball")
        || lb.starts_with("glute")
        || lb.starts_with("scrotum")
        || lb.starts_with("anatomy")
        || lb.starts_with("cloth"))
}

pub fn is_left_arm_bone(name: &str) -> bool {
    if !is_upper_body_bone(name) {
        return false;
    }
    let lb = name.to_ascii_lowercase();
    if lb.starts_with("spine") || lb.starts_with("chest") || lb.starts_with("neck") || lb.starts_with("head") {
        return false;
    }
    lb.ends_with(".l") || lb.ends_with("_l")
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MeleeAttackKind {
    SwipeLeft,
    SwipeRight,
    ForwardDiagDown,
    BackwardUpward,
    SprintJab,
}

#[derive(Debug, Clone, Copy)]
pub struct SkeletonPose {
    pub local_pos: [[f32; 3]; MAX_BONES],
    pub local_rot: [Quat; MAX_BONES],
}

impl SkeletonPose {
    pub fn from_rest(skel: &CompiledSkeleton) -> Self {
        let mut local_pos = [[0.0f32; 3]; MAX_BONES];
        let mut local_rot = [quat_identity(); MAX_BONES];
        for (i, p) in skel.rest_local_pos.iter().enumerate() {
            local_pos[i] = *p;
        }
        for (i, r) in skel.rest_local_rot.iter().enumerate() {
            local_rot[i] = *r;
        }
        Self {
            local_pos,
            local_rot,
        }
    }

    pub fn blend(&self, other: &Self, t: f32, bone_count: usize) -> Self {
        let t = t.clamp(0.0, 1.0);
        let mut out = *self;
        for i in 0..bone_count.min(MAX_BONES) {
            out.local_pos[i] = [
                self.local_pos[i][0] + (other.local_pos[i][0] - self.local_pos[i][0]) * t,
                self.local_pos[i][1] + (other.local_pos[i][1] - self.local_pos[i][1]) * t,
                self.local_pos[i][2] + (other.local_pos[i][2] - self.local_pos[i][2]) * t,
            ];
            out.local_rot[i] = quat_slerp(self.local_rot[i], other.local_rot[i], t);
        }
        out
    }
}

impl SkeletonDef {
    pub fn to_glb_bytes(&self) -> Vec<u8> {
        let mut name_to_idx: BTreeMap<String, usize> = BTreeMap::new();
        for (i, b) in self.bones.iter().enumerate() {
            name_to_idx.insert(b.name.clone(), i);
        }
        let mut nodes: Vec<AnimGltfNode> = self
            .bones
            .iter()
            .map(|b| AnimGltfNode {
                name: Some(b.name.clone()),
                children: Vec::new(),
                translation: Some(b.rest_pos),
                rotation: self.rest_rotations.get(&b.name).copied(),
            })
            .collect();
        let mut roots = Vec::new();
        for (i, b) in self.bones.iter().enumerate() {
            if let Some(p_name) = &b.parent {
                if let Some(&pi) = name_to_idx.get(p_name) {
                    nodes[pi].children.push(i);
                    continue;
                }
            }
            roots.push(i);
        }
        let joints: Vec<usize> = (0..self.bones.len()).collect();

        let mut bin = Vec::new();
        let mut buffers = Vec::new();
        let mut buffer_views = Vec::new();
        let mut accessors = Vec::new();
        let mut ibm_acc: Option<usize> = None;

        if !self.inverse_bind_matrices.is_empty() {
            let compiled_fallback = CompiledSkeleton::from_def(&SkeletonDef {
                schema_version: self.schema_version,
                bones: self.bones.clone(),
                retarget_aliases: self.retarget_aliases.clone(),
                sockets: self.sockets.clone(),
                rest_rotations: self.rest_rotations.clone(),
                inverse_bind_matrices: BTreeMap::new(),
                morph_bone_deltas: BTreeMap::new(),
            })
            .ok();
            for (bi, b) in self.bones.iter().enumerate() {
                let mat = self
                    .inverse_bind_matrices
                    .get(&b.name)
                    .copied()
                    .or_else(|| compiled_fallback.as_ref().and_then(|s| s.inv_bind_mats.get(bi).copied()))
                    .unwrap_or_else(mat4_identity);
                for v in mat {
                    bin.extend_from_slice(&v.to_le_bytes());
                }
            }
            while bin.len() % 4 != 0 {
                bin.push(0);
            }
            buffers.push(AnimGltfBuffer {
                byte_length: bin.len(),
            });
            buffer_views.push(AnimGltfBufferView {
                buffer: 0,
                byte_offset: 0,
                byte_length: self.bones.len() * 64,
                byte_stride: None,
            });
            accessors.push(AnimGltfAccessor {
                buffer_view: 0,
                byte_offset: 0,
                component_type: 5126,
                count: self.bones.len(),
                acc_type: "MAT4".to_string(),
            });
            ibm_acc = Some(0);
        }

        let doc = AnimGltfDoc {
            asset: AnimGltfAsset { version: "2.0".to_string(), generator: Some("oasis-core-skel".to_string()) },
            scene: Some(0),
            scenes: vec![AnimGltfScene { nodes: roots }],
            nodes,
            skins: vec![AnimGltfSkin {
                name: Some("OasisHumanoid".to_string()),
                joints,
                inverse_bind_matrices: ibm_acc,
            }],
            animations: Vec::new(),
            buffers,
            buffer_views,
            accessors,
            extras: if self.retarget_aliases.is_empty()
                && self.sockets.is_empty()
                && self.morph_bone_deltas.is_empty()
            {
                None
            } else {
                Some(AnimGltfDocExtras {
                    retarget_aliases: self.retarget_aliases.clone(),
                    sockets: self.sockets.clone(),
                    morph_bone_deltas: self.morph_bone_deltas.clone(),
                })
            },
        };
        let mut json_bytes = serde_json::to_vec(&doc).unwrap_or_default();
        while json_bytes.len() % 4 != 0 { json_bytes.push(0x20); }
        let bin_chunk_size = if bin.is_empty() { 0 } else { 8 + bin.len() };
        let total_len = 12 + 8 + json_bytes.len() + bin_chunk_size;
        let mut out = Vec::with_capacity(total_len);
        out.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        out.extend_from_slice(&GLB_VERSION.to_le_bytes());
        out.extend_from_slice(&(total_len as u32).to_le_bytes());
        out.extend_from_slice(&(json_bytes.len() as u32).to_le_bytes());
        out.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        out.extend_from_slice(&json_bytes);
        if !bin.is_empty() {
            out.extend_from_slice(&(bin.len() as u32).to_le_bytes());
            out.extend_from_slice(&CHUNK_BIN.to_le_bytes());
            out.extend_from_slice(&bin);
        }
        out
    }

    pub fn from_glb_bytes(bytes: &[u8]) -> Result<Self, String> {
        if bytes.len() < 20 { return Err("Skeleton GLB too short".to_string()); }
        let magic = u32::from_le_bytes(bytes[0..4].try_into().unwrap());
        if magic != GLB_MAGIC { return Err("Invalid Skeleton GLB magic".to_string()); }
        let mut pos = 12usize;
        let mut json_slice = None;
        let mut bin_slice = None;
        while pos + 8 <= bytes.len() {
            let chunk_len = u32::from_le_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
            let chunk_type = u32::from_le_bytes(bytes[pos + 4..pos + 8].try_into().unwrap());
            pos += 8;
            if pos + chunk_len > bytes.len() { return Err("Skeleton GLB chunk OOB".to_string()); }
            if chunk_type == CHUNK_JSON { json_slice = Some(&bytes[pos..pos + chunk_len]); }
            else if chunk_type == CHUNK_BIN { bin_slice = Some(&bytes[pos..pos + chunk_len]); }
            pos += chunk_len;
        }
        let doc: AnimGltfDoc = serde_json::from_slice(json_slice.ok_or("Skeleton GLB missing JSON")?)
            .map_err(|e| format!("Invalid Skeleton GLB JSON: {e}"))?;
        let mut parent_of: BTreeMap<usize, usize> = BTreeMap::new();
        for (pi, n) in doc.nodes.iter().enumerate() {
            for &ci in &n.children { parent_of.insert(ci, pi); }
        }
        let joint_indices: Vec<usize> = if let Some(skin) = doc.skins.first() {
            skin.joints.clone()
        } else {
            (0..doc.nodes.len()).collect()
        };
        let joint_set: std::collections::BTreeSet<usize> = joint_indices.iter().copied().collect();

        let mut ibm_list: Option<Vec<Mat4>> = None;
        if let (Some(skin), Some(bin)) = (doc.skins.first(), bin_slice) {
            if let Some(ibm_acc_idx) = skin.inverse_bind_matrices {
                let acc = doc.accessors.get(ibm_acc_idx).ok_or("Skeleton IBM accessor OOB")?;
                if acc.component_type != 5126 || acc.acc_type != "MAT4" {
                    return Err(format!("Unsupported Skeleton IBM accessor type {}/{}", acc.component_type, acc.acc_type));
                }
                let bv = doc.buffer_views.get(acc.buffer_view).ok_or("Skeleton IBM BV OOB")?;
                let stride = bv.byte_stride.unwrap_or(64);
                if stride < 64 {
                    return Err("Invalid byteStride for Skeleton IBM MAT4".to_string());
                }
                let start = bv.byte_offset.checked_add(acc.byte_offset).ok_or("Skeleton IBM offset overflow")?;
                let end = bv.byte_offset.checked_add(bv.byte_length).ok_or("Skeleton IBM length overflow")?;
                if end > bin.len() || start > end {
                    return Err("Skeleton IBM slice OOB".to_string());
                }
                if acc.count > 0 {
                    let needed = (acc.count - 1).checked_mul(stride).and_then(|v| v.checked_add(64)).ok_or("Skeleton IBM size overflow")?;
                    if start + needed > end {
                        return Err("Skeleton IBM accessor OOB".to_string());
                    }
                }
                let mut mats = Vec::with_capacity(acc.count);
                for k in 0..acc.count {
                    let off = start + k * stride;
                    let mut m = [0.0f32; 16];
                    for j in 0..16 {
                        m[j] = f32::from_le_bytes(bin[off + j * 4..off + j * 4 + 4].try_into().unwrap());
                    }
                    mats.push(m);
                }
                ibm_list = Some(mats);
            }
        }

        let mut bones = Vec::with_capacity(joint_indices.len());
        let mut rest_rotations = BTreeMap::new();
        let mut inverse_bind_matrices = BTreeMap::new();
        for (ji, &ni) in joint_indices.iter().enumerate() {
            let Some(node) = doc.nodes.get(ni) else { continue; };
            let Some(name) = node.name.clone().filter(|n| !n.is_empty()) else { continue; };
            let parent = parent_of
                .get(&ni)
                .copied()
                .filter(|pi| joint_set.contains(pi))
                .and_then(|pi| doc.nodes.get(pi))
                .and_then(|pn| pn.name.clone())
                .filter(|n| !n.is_empty());
            let rest_pos = node.translation.unwrap_or([0.0, 0.0, 0.0]);
            if let Some(q) = node.rotation {
                rest_rotations.insert(name.clone(), quat_normalize(q));
            }
            if let Some(mats) = &ibm_list {
                if let Some(&m) = mats.get(ji) {
                    inverse_bind_matrices.insert(name.clone(), m);
                }
            }
            bones.push(BoneDef { name, parent, rest_pos });
        }
        let (retarget_aliases, sockets, morph_bone_deltas) = match doc.extras {
            Some(e) => (e.retarget_aliases, e.sockets, e.morph_bone_deltas),
            None => (BTreeMap::new(), BTreeMap::new(), BTreeMap::new()),
        };
        Ok(Self {
            schema_version: 1,
            bones,
            retarget_aliases,
            sockets,
            rest_rotations,
            inverse_bind_matrices,
            morph_bone_deltas,
        })
    }
}

impl CompiledSkeleton {
    pub fn from_def(def: &SkeletonDef) -> Result<Self, String> {
        if def.bones.is_empty() || def.bones.len() > MAX_BONES {
            return Err(format!(
                "Skeleton must have 1..={MAX_BONES} bones, got {}",
                def.bones.len()
            ));
        }
        let mut name_to_idx = BTreeMap::new();
        for (i, b) in def.bones.iter().enumerate() {
            if name_to_idx.insert(b.name.clone(), i).is_some() {
                return Err(format!("Duplicate bone '{}'", b.name));
            }
        }
        let mut parent_indices = Vec::with_capacity(def.bones.len());
        let mut rest_local_pos = Vec::with_capacity(def.bones.len());
        let mut rest_local_rot = Vec::with_capacity(def.bones.len());
        let mut rest_world_pos = vec![[0.0f32; 3]; def.bones.len()];
        let mut rest_world_mats = vec![mat4_identity(); def.bones.len()];
        let mut inv_bind_mats = Vec::with_capacity(def.bones.len());
        let mut names = Vec::with_capacity(def.bones.len());

        for (i, b) in def.bones.iter().enumerate() {
            let p_idx = match &b.parent {
                Some(pname) => {
                    let pi = *name_to_idx
                        .get(pname)
                        .ok_or_else(|| format!("Bone '{}' references missing parent '{}'", b.name, pname))?;
                    if pi >= i {
                        return Err(format!(
                            "Bone '{}' parent '{}' must appear earlier in skeleton.yaml",
                            b.name, pname
                        ));
                    }
                    Some(pi)
                }
                None => None,
            };
            let r_rot = def
                .rest_rotations
                .get(&b.name)
                .copied()
                .map(quat_normalize)
                .unwrap_or_else(quat_identity);
            let local_m = mat4_from_quat_pos(r_rot, b.rest_pos);
            let wm = match p_idx {
                Some(pi) => mat4_mul(&rest_world_mats[pi], &local_m),
                None => local_m,
            };
            let wp = [wm[12], wm[13], wm[14]];
            let ibm = def
                .inverse_bind_matrices
                .get(&b.name)
                .copied()
                .unwrap_or_else(|| mat4_inverse(&wm).unwrap_or_else(|| mat4_translation([-wp[0], -wp[1], -wp[2]])));
            names.push(b.name.clone());
            parent_indices.push(p_idx);
            rest_local_pos.push(b.rest_pos);
            rest_local_rot.push(r_rot);
            rest_world_pos[i] = wp;
            rest_world_mats[i] = wm;
            inv_bind_mats.push(ibm);
        }

        let mut sockets = def.sockets.clone();
        if sockets.is_empty() && (name_to_idx.contains_key("hand_r") || name_to_idx.contains_key("hand_l")) {
            for (sname, parent_bone, local_pos, local_euler_deg) in [
                ("right_hand", "hand_r", [-0.075f32, -0.015, 0.02], [0.0f32, 0.0, -90.0]),
                ("left_hand", "hand_l", [0.075, -0.015, 0.02], [0.0, 0.0, 90.0]),
                ("left_shield", "lowerarm_l", [0.12, 0.0, 0.0], [0.0, 0.0, 90.0]),
                ("back_sheath", "spine_03", [-0.08, 0.10, -0.14], [0.0, 0.0, -35.0]),
                ("hip_sheath_l", "pelvis", [0.15, -0.02, 0.02], [0.0, 0.0, 0.0]),
            ] {
                if name_to_idx.contains_key(parent_bone) {
                    sockets.insert(
                        sname.to_string(),
                        BoneSocket {
                            name: sname.to_string(),
                            parent_bone: parent_bone.to_string(),
                            local_pos,
                            local_euler_deg,
                        },
                    );
                }
            }
        }

        let mut morph_bone_deltas = BTreeMap::new();
        for (morph_name, bone_map) in &def.morph_bone_deltas {
            let mut per_bone = vec![[0.0f32; 3]; names.len()];
            let mut any_nz = false;
            for (bname, delta) in bone_map {
                if let Some(&bi) = name_to_idx.get(bname) {
                    if delta[0].abs() > 1e-6 || delta[1].abs() > 1e-6 || delta[2].abs() > 1e-6 {
                        per_bone[bi] = *delta;
                        any_nz = true;
                    }
                }
            }
            if any_nz {
                morph_bone_deltas.insert(morph_name.clone(), per_bone);
            }
        }

        Ok(Self {
            names,
            parent_indices,
            rest_local_pos,
            rest_local_rot,
            rest_world_pos,
            inv_bind_mats,
            name_to_idx,
            retarget_aliases: def.retarget_aliases.clone(),
            sockets,
            morph_bone_deltas,
        })
    }

    pub fn has_active_morph_deltas(&self, body_morphs: &BTreeMap<String, f32>) -> bool {
        if self.morph_bone_deltas.is_empty() || body_morphs.is_empty() {
            return false;
        }
        body_morphs
            .iter()
            .any(|(k, &w)| w.abs() > 1e-4 && self.morph_bone_deltas.contains_key(k))
    }

    pub fn with_morphs(&self, body_morphs: &BTreeMap<String, f32>) -> Self {
        if !self.has_active_morph_deltas(body_morphs) {
            return self.clone();
        }
        let n = self.names.len();
        let mut rest_local_pos = self.rest_local_pos.clone();
        for (morph_name, &w) in body_morphs {
            if w.abs() <= 1e-4 {
                continue;
            }
            if let Some(deltas) = self.morph_bone_deltas.get(morph_name) {
                for i in 0..n.min(deltas.len()) {
                    rest_local_pos[i][0] += w * deltas[i][0];
                    rest_local_pos[i][1] += w * deltas[i][1];
                    rest_local_pos[i][2] += w * deltas[i][2];
                }
            }
        }
        let mut rest_world_pos = vec![[0.0f32; 3]; n];
        let mut rest_world_mats = vec![mat4_identity(); n];
        let mut inv_bind_mats = Vec::with_capacity(n);
        for i in 0..n {
            let local_m = mat4_from_quat_pos(self.rest_local_rot[i], rest_local_pos[i]);
            let wm = match self.parent_indices[i] {
                Some(pi) => mat4_mul(&rest_world_mats[pi], &local_m),
                None => local_m,
            };
            let wp = [wm[12], wm[13], wm[14]];
            let ibm = mat4_inverse(&wm).unwrap_or_else(|| mat4_translation([-wp[0], -wp[1], -wp[2]]));
            rest_world_pos[i] = wp;
            rest_world_mats[i] = wm;
            inv_bind_mats.push(ibm);
        }
        Self {
            names: self.names.clone(),
            parent_indices: self.parent_indices.clone(),
            rest_local_pos,
            rest_local_rot: self.rest_local_rot.clone(),
            rest_world_pos,
            inv_bind_mats,
            name_to_idx: self.name_to_idx.clone(),
            retarget_aliases: self.retarget_aliases.clone(),
            sockets: self.sockets.clone(),
            morph_bone_deltas: self.morph_bone_deltas.clone(),
        }
    }

    pub fn bone_index(&self, name: &str) -> Option<usize> {
        self.resolve_bone_name(name)
            .and_then(|canonical| self.name_to_idx.get(canonical).copied())
    }

    pub fn resolve_socket_key<'a>(&self, raw: &'a str) -> &'a str {
        match raw.trim() {
            "WeaponHand.L" | "EquipNode.L" | "HandMount.L" => "left_hand",
            "WeaponHand.R" | "EquipNode.R" | "HandMount.R" => "right_hand",
            "ShieldNode.L" | "ShieldMount.L" => "left_shield",
            "ShieldNode.R" | "ShieldMount.R" => "right_shield",
            "HeadMount" => "head_mount",
            "BackMount" => "back_mount",
            "TailMount" => "tail_mount",
            "PelvisMount" => "pelvis_mount",
            "HipEquip.L" => "hip_sheath_l",
            "HipEquip.R" => "hip_sheath_r",
            other => other,
        }
    }

    pub fn socket_world_matrix(
        &self,
        world_mats: &[Mat4; MAX_BONES],
        socket_name: &str,
    ) -> Option<Mat4> {
        let key = self.resolve_socket_key(socket_name);
        let sock = self.sockets.get(key)?;
        let bi = self.bone_index(&sock.parent_bone)?;
        let local_m = mat4_from_quat_pos(
            quat_from_euler_xyz_deg(sock.local_euler_deg),
            sock.local_pos,
        );
        Some(mat4_mul(&world_mats[bi], &local_m))
    }

    pub fn rest_socket_world_matrix(&self, socket_name: &str) -> Option<Mat4> {
        let mut world_mats = [mat4_identity(); MAX_BONES];
        let n = self.names.len().min(MAX_BONES);
        for i in 0..n {
            let local_m = mat4_from_quat_pos(self.rest_local_rot[i], self.rest_local_pos[i]);
            world_mats[i] = match self.parent_indices[i] {
                Some(pi) => mat4_mul(&world_mats[pi], &local_m),
                None => local_m,
            };
        }
        self.socket_world_matrix(&world_mats, socket_name)
    }

    pub fn limb_rest_dir(&self, from: &str, to: &str, fallback: [f32; 3]) -> [f32; 3] {
        if let (Some(a), Some(b)) = (self.bone_index(from), self.bone_index(to)) {
            let pa = self.rest_world_pos[a];
            let pb = self.rest_world_pos[b];
            let d = [pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]];
            let len = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
            if len > 1e-4 {
                return [d[0] / len, d[1] / len, d[2] / len];
            }
        }
        fallback
    }

    pub fn arm_down_offset(&self, is_left: bool) -> Quat {
        let rest_dir = if is_left {
            self.limb_rest_dir("UpperArm.L", "Forearm.L", [0.0, -1.0, 0.0])
        } else {
            self.limb_rest_dir("UpperArm.R", "Forearm.R", [0.0, -1.0, 0.0])
        };
        quat_between_vectors(rest_dir, [0.0, -1.0, 0.0])
    }

    pub fn resolve_bone_name<'a>(&'a self, raw: &'a str) -> Option<&'a str> {
        if let Some((k, _)) = self.name_to_idx.get_key_value(raw) {
            return Some(k.as_str());
        }
        if let Some(mapped) = self.retarget_aliases.get(raw) {
            if let Some((k, _)) = self.name_to_idx.get_key_value(mapped) {
                return Some(k.as_str());
            }
        }
        let stripped = raw.strip_prefix("mixamorig:").unwrap_or(raw);
        if stripped != raw {
            if let Some((k, _)) = self.name_to_idx.get_key_value(stripped) {
                return Some(k.as_str());
            }
            if let Some(mapped) = self.retarget_aliases.get(stripped) {
                if let Some((k, _)) = self.name_to_idx.get_key_value(mapped) {
                    return Some(k.as_str());
                }
            }
        }
        let lower = stripped.to_ascii_lowercase();
        for k in self.name_to_idx.keys() {
            if k.eq_ignore_ascii_case(&lower) {
                return Some(k.as_str());
            }
        }
        const EQUIV_GROUPS: &[&[&str]] = &[
            &["root", "Root"],
            &["pelvis", "Pelvis", "hips", "Hips"],
            &["spine_01", "Spine0", "spine", "Spine"],
            &["spine_02", "Spine1"],
            &["spine_03", "Chest", "chest", "upperChest", "UpperChest", "Spine2"],
            &["neck_01", "Neck", "neck"],
            &["head", "Head"],
            &["clavicle_l", "Clavicle.L", "leftShoulder", "LeftShoulder"],
            &["clavicle_r", "Clavicle.R", "rightShoulder", "RightShoulder"],
            &["upperarm_l", "UpperArm.L", "leftUpperArm", "LeftUpperArm", "LeftArm"],
            &["upperarm_r", "UpperArm.R", "rightUpperArm", "RightUpperArm", "RightArm"],
            &["lowerarm_l", "Forearm.L", "leftLowerArm", "LeftLowerArm", "LeftForeArm", "ShieldNode.L"],
            &["lowerarm_r", "Forearm.R", "rightLowerArm", "RightLowerArm", "RightForeArm"],
            &["hand_l", "Hand.L", "leftHand", "LeftHand", "WeaponHand.L", "EquipNode.L"],
            &["hand_r", "Hand.R", "rightHand", "RightHand", "WeaponHand.R", "EquipNode.R"],
            &["thigh_l", "Thigh.L", "leftUpperLeg", "LeftUpperLeg", "LeftUpLeg"],
            &["thigh_r", "Thigh.R", "rightUpperLeg", "RightUpperLeg", "RightUpLeg"],
            &["calf_l", "Calf.L", "leftLowerLeg", "LeftLowerLeg", "LeftLeg"],
            &["calf_r", "Calf.R", "rightLowerLeg", "RightLowerLeg", "RightLeg"],
            &["foot_l", "Foot.L", "leftFoot", "LeftFoot"],
            &["foot_r", "Foot.R", "rightFoot", "RightFoot"],
            &["ball_l", "Toe.L", "leftToes", "LeftToeBase"],
            &["ball_r", "Toe.R", "rightToes", "RightToeBase"],
            &["breast_l", "Breast.L"],
            &["breast_r", "Breast.R"],
            &["glute_l", "Glute.L"],
            &["glute_r", "Glute.R"],
            &["belly", "Belly"],
            &["thigh_soft_l", "ThighSoft.L"],
            &["thigh_soft_r", "ThighSoft.R"],
            &["scrotum", "Scrotum"],
            &["anatomy_01", "Anatomy.1"],
            &["anatomy_02", "Anatomy.2"],
            &["anatomy_03", "Anatomy.3"],
            &["wing_root_l", "WingRoot.L"],
            &["wing_mid_l", "WingMid.L"],
            &["wing_tip_l", "WingTip.L"],
            &["wing_root_r", "WingRoot.R"],
            &["wing_mid_r", "WingMid.R"],
            &["wing_tip_r", "WingTip.R"],
            &["hair_front_l_1", "HairFront.L.1"],
            &["hair_front_l_2", "HairFront.L.2"],
            &["hair_front_l_3", "HairFront.L.3"],
            &["hair_front_r_1", "HairFront.R.1"],
            &["hair_front_r_2", "HairFront.R.2"],
            &["hair_front_r_3", "HairFront.R.3"],
            &["hair_side_l_1", "HairSide.L.1"],
            &["hair_side_l_2", "HairSide.L.2"],
            &["hair_side_l_3", "HairSide.L.3"],
            &["hair_side_r_1", "HairSide.R.1"],
            &["hair_side_r_2", "HairSide.R.2"],
            &["hair_side_r_3", "HairSide.R.3"],
            &["hair_back_1", "HairBack.1"],
            &["hair_back_2", "HairBack.2"],
            &["hair_back_3", "HairBack.3"],
            &["hair_back_4", "HairBack.4"],
            &["thumb_01_l", "Thumb1.L", "finger1-1.L", "leftHandThumb1"],
            &["thumb_02_l", "Thumb2.L", "finger1-2.L", "leftHandThumb2"],
            &["thumb_03_l", "Thumb3.L", "finger1-3.L", "leftHandThumb3"],
            &["index_01_l", "Index1.L", "finger2-1.L", "leftHandIndex1"],
            &["index_02_l", "Index2.L", "finger2-2.L", "leftHandIndex2"],
            &["index_03_l", "Index3.L", "finger2-3.L", "leftHandIndex3"],
            &["middle_01_l", "Middle1.L", "finger3-1.L", "leftHandMiddle1"],
            &["middle_02_l", "Middle2.L", "finger3-2.L", "leftHandMiddle2"],
            &["middle_03_l", "Middle3.L", "finger3-3.L", "leftHandMiddle3"],
            &["ring_01_l", "Ring1.L", "finger4-1.L", "leftHandRing1"],
            &["ring_02_l", "Ring2.L", "finger4-2.L", "leftHandRing2"],
            &["ring_03_l", "Ring3.L", "finger4-3.L", "leftHandRing3"],
            &["pinky_01_l", "Pinky1.L", "finger5-1.L", "leftHandPinky1"],
            &["pinky_02_l", "Pinky2.L", "finger5-2.L", "leftHandPinky2"],
            &["pinky_03_l", "Pinky3.L", "finger5-3.L", "leftHandPinky3"],
            &["thumb_01_r", "Thumb1.R", "finger1-1.R", "rightHandThumb1"],
            &["thumb_02_r", "Thumb2.R", "finger1-2.R", "rightHandThumb2"],
            &["thumb_03_r", "Thumb3.R", "finger1-3.R", "rightHandThumb3"],
            &["index_01_r", "Index1.R", "finger2-1.R", "rightHandIndex1"],
            &["index_02_r", "Index2.R", "finger2-2.R", "rightHandIndex2"],
            &["index_03_r", "Index3.R", "finger2-3.R", "rightHandIndex3"],
            &["middle_01_r", "Middle1.R", "finger3-1.R", "rightHandMiddle1"],
            &["middle_02_r", "Middle2.R", "finger3-2.R", "rightHandMiddle2"],
            &["middle_03_r", "Middle3.R", "finger3-3.R", "rightHandMiddle3"],
            &["ring_01_r", "Ring1.R", "finger4-1.R", "rightHandRing1"],
            &["ring_02_r", "Ring2.R", "finger4-2.R", "rightHandRing2"],
            &["ring_03_r", "Ring3.R", "finger4-3.R", "rightHandRing3"],
            &["pinky_01_r", "Pinky1.R", "finger5-1.R", "rightHandPinky1"],
            &["pinky_02_r", "Pinky2.R", "finger5-2.R", "rightHandPinky2"],
            &["pinky_03_r", "Pinky3.R", "finger5-3.R", "rightHandPinky3"],
        ];
        for group in EQUIV_GROUPS {
            if group.iter().any(|&alias| alias.eq_ignore_ascii_case(&lower)) {
                for &cand in *group {
                    for k in self.name_to_idx.keys() {
                        if k.eq_ignore_ascii_case(cand) {
                            return Some(k.as_str());
                        }
                    }
                }
            }
        }
        None
    }

    pub fn sample_clip_pose(&self, clip: Option<&AnimationClip>, time_s: f32) -> SkeletonPose {
        let mut pose = SkeletonPose::from_rest(self);
        let Some(c) = clip else {
            return pose;
        };
        let t = if c.duration_s > 0.0001 {
            if c.looping {
                time_s.rem_euclid(c.duration_s)
            } else {
                time_s.clamp(0.0, c.duration_s)
            }
        } else {
            0.0
        };
        for (track_name, _) in &c.tracks {
            let Some(bi) = self.bone_index(track_name) else {
                continue;
            };
            if track_name != &self.names[bi] && c.tracks.contains_key(&self.names[bi]) {
                continue;
            }
            if let Some((q, pos_off)) = c.sample_bone_quat(track_name, t) {
                pose.local_rot[bi] = q;
                pose.local_pos[bi] = [
                    self.rest_local_pos[bi][0] + pos_off[0],
                    self.rest_local_pos[bi][1] + pos_off[1],
                    self.rest_local_pos[bi][2] + pos_off[2],
                ];
            }
        }
        pose
    }

    pub fn pose_to_world_and_palette(
        &self,
        pose: &SkeletonPose,
    ) -> ([Mat4; MAX_BONES], [Quat; MAX_BONES], [Mat4; MAX_BONES]) {
        let mut palette = [mat4_identity(); MAX_BONES];
        let mut world_mats = [mat4_identity(); MAX_BONES];
        let mut world_rots = [quat_identity(); MAX_BONES];

        for i in 0..self.names.len() {
            let local_m = mat4_from_quat_pos(pose.local_rot[i], pose.local_pos[i]);
            let (world_m, world_q) = match self.parent_indices[i] {
                Some(pi) => (
                    mat4_mul(&world_mats[pi], &local_m),
                    quat_normalize(quat_mul(world_rots[pi], pose.local_rot[i])),
                ),
                None => (local_m, quat_normalize(pose.local_rot[i])),
            };
            world_mats[i] = world_m;
            world_rots[i] = world_q;
            palette[i] = mat4_mul(&world_m, &self.inv_bind_mats[i]);
        }
        (world_mats, world_rots, palette)
    }

    pub fn palette_with_mesh_ibms(
        &self,
        world_mats: &[Mat4; MAX_BONES],
        mesh_ibms: &BTreeMap<usize, Mat4>,
    ) -> [Mat4; MAX_BONES] {
        let mut palette = [mat4_identity(); MAX_BONES];
        for i in 0..self.names.len() {
            let ibm = mesh_ibms.get(&i).unwrap_or(&self.inv_bind_mats[i]);
            palette[i] = mat4_mul(&world_mats[i], ibm);
        }
        palette
    }

    /// Evaluate both actor-space world bone matrices and skinning palette `[Mat4; MAX_BONES]`.
    pub fn evaluate_world_and_palette(
        &self,
        clip: Option<&AnimationClip>,
        time_s: f32,
    ) -> ([Mat4; MAX_BONES], [Mat4; MAX_BONES]) {
        let pose = self.sample_clip_pose(clip, time_s);
        let (world_mats, _, palette) = self.pose_to_world_and_palette(&pose);
        (world_mats, palette)
    }

    /// Linearly blend joint translations and spherical-lerp rotations between two poses.
    pub fn blend_poses(&self, a: &SkeletonPose, b: &SkeletonPose, alpha: f32) -> SkeletonPose {
        let t = alpha.clamp(0.0, 1.0);
        let mut out = SkeletonPose::from_rest(self);
        let n = self.names.len().min(MAX_BONES);
        for i in 0..n {
            out.local_rot[i] = quat_slerp(a.local_rot[i], b.local_rot[i], t);
            out.local_pos[i] = [
                a.local_pos[i][0] + (b.local_pos[i][0] - a.local_pos[i][0]) * t,
                a.local_pos[i][1] + (b.local_pos[i][1] - a.local_pos[i][1]) * t,
                a.local_pos[i][2] + (b.local_pos[i][2] - a.local_pos[i][2]) * t,
            ];
        }
        out
    }

    /// Evaluate cross-faded skinning palette between two animation clips.
    pub fn evaluate_blended_animation_palette(
        &self,
        prev_clip: Option<&AnimationClip>,
        prev_time_s: f32,
        next_clip: Option<&AnimationClip>,
        next_time_s: f32,
        blend_alpha: f32,
    ) -> [Mat4; MAX_BONES] {
        let alpha = blend_alpha.clamp(0.0, 1.0);
        if alpha >= 0.9999 {
            return self.evaluate_palette(next_clip, next_time_s);
        }
        if alpha <= 0.0001 {
            return self.evaluate_palette(prev_clip, prev_time_s);
        }
        let pose_a = self.sample_clip_pose(prev_clip, prev_time_s);
        let pose_b = self.sample_clip_pose(next_clip, next_time_s);
        let blended = self.blend_poses(&pose_a, &pose_b, alpha);
        self.pose_to_world_and_palette(&blended).2
    }

    /// Evaluate skinning palette `[Mat4; MAX_BONES]` (world_pose[i] * inv_bind[i]).
    pub fn evaluate_palette(&self, clip: Option<&AnimationClip>, time_s: f32) -> [Mat4; MAX_BONES] {
        self.evaluate_world_and_palette(clip, time_s).1
    }

    /// Evaluate animated joint world positions for capsule shadow occlusion.
    pub fn evaluate_world_positions(
        &self,
        clip: Option<&AnimationClip>,
        time_s: f32,
    ) -> Vec<[f32; 3]> {
        let (world_mats, _) = self.evaluate_world_and_palette(clip, time_s);
        (0..self.names.len())
            .map(|i| [world_mats[i][12], world_mats[i][13], world_mats[i][14]])
            .collect()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BoneKeyframe {
    pub time_s: f32,
    #[serde(default)]
    pub rot_deg: [f32; 3],
    #[serde(default)]
    pub rot_quat: Option<Quat>,
    #[serde(default)]
    pub pos_offset: [f32; 3],
}

impl BoneKeyframe {
    #[inline]
    pub fn rotation_quat(&self) -> Quat {
        self.rot_quat
            .map(quat_normalize)
            .unwrap_or_else(|| quat_from_euler_xyz_deg(self.rot_deg))
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AnimationClip {
    pub schema_version: u32,
    pub name: String,
    pub duration_s: f32,
    pub looping: bool,
    pub tracks: BTreeMap<String, Vec<BoneKeyframe>>,
}

const GLB_MAGIC: u32 = 0x4654_6C67;
const GLB_VERSION: u32 = 2;
const CHUNK_JSON: u32 = 0x4E4F_534A;
const CHUNK_BIN: u32 = 0x004E_4942;

#[derive(Serialize, Deserialize)]
struct AnimGltfAsset {
    version: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    generator: Option<String>,
}

#[derive(Serialize, Deserialize, Default)]
struct AnimGltfNode {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    children: Vec<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    translation: Option<[f32; 3]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    rotation: Option<[f32; 4]>,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfSkin {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    joints: Vec<usize>,
    #[serde(rename = "inverseBindMatrices", default, skip_serializing_if = "Option::is_none")]
    inverse_bind_matrices: Option<usize>,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfScene {
    nodes: Vec<usize>,
}

#[derive(Serialize, Deserialize, Default)]
struct AnimGltfDocExtras {
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    retarget_aliases: BTreeMap<String, String>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    sockets: BTreeMap<String, BoneSocket>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    morph_bone_deltas: BTreeMap<String, BTreeMap<String, [f32; 3]>>,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfBuffer {
    #[serde(rename = "byteLength")]
    byte_length: usize,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfBufferView {
    buffer: usize,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "byteLength")]
    byte_length: usize,
    #[serde(rename = "byteStride", default, skip_serializing_if = "Option::is_none")]
    byte_stride: Option<usize>,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfAccessor {
    #[serde(rename = "bufferView")]
    buffer_view: usize,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "componentType")]
    component_type: u32,
    count: usize,
    #[serde(rename = "type")]
    acc_type: String,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfTarget {
    node: usize,
    path: String,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfChannel {
    sampler: usize,
    target: AnimGltfTarget,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfSampler {
    input: usize,
    output: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    interpolation: Option<String>,
}

#[derive(Serialize, Deserialize, Default)]
struct AnimGltfAnimExtras {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    looping: Option<bool>,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfAnim {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    channels: Vec<AnimGltfChannel>,
    samplers: Vec<AnimGltfSampler>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extras: Option<AnimGltfAnimExtras>,
}

#[derive(Serialize, Deserialize)]
struct AnimGltfDoc {
    asset: AnimGltfAsset,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    scene: Option<usize>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    scenes: Vec<AnimGltfScene>,
    #[serde(default)]
    nodes: Vec<AnimGltfNode>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    skins: Vec<AnimGltfSkin>,
    #[serde(default)]
    animations: Vec<AnimGltfAnim>,
    #[serde(default)]
    buffers: Vec<AnimGltfBuffer>,
    #[serde(rename = "bufferViews", default)]
    buffer_views: Vec<AnimGltfBufferView>,
    #[serde(default)]
    accessors: Vec<AnimGltfAccessor>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extras: Option<AnimGltfDocExtras>,
}

impl AnimationClip {
    pub fn sample_bone_quat(&self, bone: &str, t: f32) -> Option<(Quat, [f32; 3])> {
        let keys = self.tracks.get(bone)?;
        if keys.is_empty() {
            return None;
        }
        if keys.len() == 1 || t <= keys[0].time_s {
            return Some((keys[0].rotation_quat(), keys[0].pos_offset));
        }
        for w in keys.windows(2) {
            let a = &w[0];
            let b = &w[1];
            if t >= a.time_s && t <= b.time_s {
                let span = (b.time_s - a.time_s).max(0.0001);
                let alpha = ((t - a.time_s) / span).clamp(0.0, 1.0);
                let q = quat_slerp(a.rotation_quat(), b.rotation_quat(), alpha);
                let pos = [
                    a.pos_offset[0] + (b.pos_offset[0] - a.pos_offset[0]) * alpha,
                    a.pos_offset[1] + (b.pos_offset[1] - a.pos_offset[1]) * alpha,
                    a.pos_offset[2] + (b.pos_offset[2] - a.pos_offset[2]) * alpha,
                ];
                return Some((q, pos));
            }
        }
        let last = keys.last().unwrap();
        Some((last.rotation_quat(), last.pos_offset))
    }

    pub fn to_glb_bytes(&self, skel: &CompiledSkeleton) -> Vec<u8> {
        let mut nodes: Vec<AnimGltfNode> = (0..skel.names.len())
            .map(|i| AnimGltfNode {
                name: Some(skel.names[i].clone()),
                children: Vec::new(),
                translation: Some(skel.rest_local_pos[i]),
                rotation: None,
            })
            .collect();
        let mut root_nodes = Vec::new();
        for (i, p_opt) in skel.parent_indices.iter().enumerate() { if let Some(pi) = p_opt { nodes[*pi].children.push(i); } else { root_nodes.push(i); } }

        let mut bin = Vec::new();
        let mut buffer_views = Vec::new();
        let mut accessors = Vec::new();
        let mut samplers = Vec::new();
        let mut channels = Vec::new();

        for (bone_name, keys) in &self.tracks {
            if keys.is_empty() {
                continue;
            }
            let Some(node_idx) = skel.bone_index(bone_name) else {
                continue;
            };
            while bin.len() % 4 != 0 {
                bin.push(0);
            }
            let t_off = bin.len();
            for k in keys {
                bin.extend_from_slice(&k.time_s.to_le_bytes());
            }
            let t_bv = buffer_views.len();
            buffer_views.push(AnimGltfBufferView {
                buffer: 0,
                byte_offset: t_off,
                byte_length: keys.len() * 4,
                byte_stride: None,
            });
            let t_acc = accessors.len();
            accessors.push(AnimGltfAccessor {
                buffer_view: t_bv,
                byte_offset: 0,
                component_type: 5126,
                count: keys.len(),
                acc_type: "SCALAR".to_string(),
            });

            // Rotation track (VEC4)
            let r_off = bin.len();
            for k in keys {
                let q = k.rotation_quat();
                for c in q {
                    bin.extend_from_slice(&c.to_le_bytes());
                }
            }
            let r_bv = buffer_views.len();
            buffer_views.push(AnimGltfBufferView {
                buffer: 0,
                byte_offset: r_off,
                byte_length: keys.len() * 16,
                byte_stride: None,
            });
            let r_acc = accessors.len();
            accessors.push(AnimGltfAccessor {
                buffer_view: r_bv,
                byte_offset: 0,
                component_type: 5126,
                count: keys.len(),
                acc_type: "VEC4".to_string(),
            });
            let r_samp = samplers.len();
            samplers.push(AnimGltfSampler {
                input: t_acc,
                output: r_acc,
                interpolation: Some("LINEAR".to_string()),
            });
            channels.push(AnimGltfChannel {
                sampler: r_samp,
                target: AnimGltfTarget {
                    node: node_idx,
                    path: "rotation".to_string(),
                },
            });

            // Translation offset track (VEC3) if any non-zero offset exists
            if keys
                .iter()
                .any(|k| k.pos_offset.iter().any(|x| x.abs() > 1e-6))
            {
                let p_off = bin.len();
                let rest_p = skel.rest_local_pos[node_idx];
                for k in keys { for axis in 0..3 { bin.extend_from_slice(&(rest_p[axis] + k.pos_offset[axis]).to_le_bytes()); } }
                let p_bv = buffer_views.len();
                buffer_views.push(AnimGltfBufferView {
                    buffer: 0,
                    byte_offset: p_off,
                    byte_length: keys.len() * 12,
                    byte_stride: None,
                });
                let p_acc = accessors.len();
                accessors.push(AnimGltfAccessor {
                    buffer_view: p_bv,
                    byte_offset: 0,
                    component_type: 5126,
                    count: keys.len(),
                    acc_type: "VEC3".to_string(),
                });
                let p_samp = samplers.len();
                samplers.push(AnimGltfSampler {
                    input: t_acc,
                    output: p_acc,
                    interpolation: Some("LINEAR".to_string()),
                });
                channels.push(AnimGltfChannel {
                    sampler: p_samp,
                    target: AnimGltfTarget {
                        node: node_idx,
                        path: "translation".to_string(),
                    },
                });
            }
        }
        while bin.len() % 4 != 0 {
            bin.push(0);
        }

        let joints: Vec<usize> = (0..skel.names.len()).collect();
        let doc = AnimGltfDoc {
            asset: AnimGltfAsset {
                version: "2.0".to_string(),
                generator: Some("oasis-core-anim".to_string()),
            },
            scene: Some(0),
            scenes: vec![AnimGltfScene { nodes: root_nodes }],
            nodes,
            skins: vec![AnimGltfSkin {
                name: Some("OasisHumanoid".to_string()),
                joints,
                inverse_bind_matrices: None,
            }],
            animations: vec![AnimGltfAnim {
                name: Some(self.name.clone()),
                channels,
                samplers,
                extras: Some(AnimGltfAnimExtras {
                    looping: Some(self.looping),
                }),
            }],
            buffers: vec![AnimGltfBuffer {
                byte_length: bin.len(),
            }],
            buffer_views,
            accessors,
            extras: None,
        };
        let mut json_bytes = serde_json::to_vec(&doc).unwrap_or_default();
        while json_bytes.len() % 4 != 0 {
            json_bytes.push(0x20);
        }
        let total_len = 12 + 8 + json_bytes.len() + 8 + bin.len();
        let mut out = Vec::with_capacity(total_len);
        out.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        out.extend_from_slice(&GLB_VERSION.to_le_bytes());
        out.extend_from_slice(&(total_len as u32).to_le_bytes());
        out.extend_from_slice(&(json_bytes.len() as u32).to_le_bytes());
        out.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        out.extend_from_slice(&json_bytes);
        out.extend_from_slice(&(bin.len() as u32).to_le_bytes());
        out.extend_from_slice(&CHUNK_BIN.to_le_bytes());
        out.extend_from_slice(&bin);
        out
    }

    pub fn from_glb_bytes(
        bytes: &[u8],
        skel: &CompiledSkeleton,
        default_looping: bool,
    ) -> Result<Vec<Self>, String> {
        if bytes.len() < 20 {
            return Err("Anim GLB too short".to_string());
        }
        let magic = u32::from_le_bytes(bytes[0..4].try_into().unwrap());
        if magic != GLB_MAGIC {
            return Err("Invalid Anim GLB magic".to_string());
        }
        let mut pos = 12usize;
        let mut json_slice = None;
        let mut bin_slice = None;
        while pos + 8 <= bytes.len() {
            let chunk_len = u32::from_le_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
            let chunk_type = u32::from_le_bytes(bytes[pos + 4..pos + 8].try_into().unwrap());
            pos += 8;
            if pos + chunk_len > bytes.len() {
                return Err("Anim GLB chunk OOB".to_string());
            }
            if chunk_type == CHUNK_JSON {
                json_slice = Some(&bytes[pos..pos + chunk_len]);
            } else if chunk_type == CHUNK_BIN {
                bin_slice = Some(&bytes[pos..pos + chunk_len]);
            }
            pos += chunk_len;
        }
        let json_raw = json_slice.ok_or("Missing Anim GLB JSON")?;
        let bin = bin_slice.unwrap_or(&[]);
        let doc: AnimGltfDoc =
            serde_json::from_slice(json_raw).map_err(|e| format!("Invalid Anim GLB JSON: {e}"))?;

        let read_f32s = |acc_idx: usize, comps: usize| -> Result<Vec<f32>, String> {
            let acc = doc.accessors.get(acc_idx).ok_or("Anim accessor OOB")?;
            if acc.component_type != 5126 {
                return Err(format!("Unsupported anim componentType {}", acc.component_type));
            }
            let bv = doc.buffer_views.get(acc.buffer_view).ok_or("Anim BV OOB")?;
            let start = bv.byte_offset + acc.byte_offset;
            let need = acc.count * comps * 4;
            if start + need > bin.len() {
                return Err("Anim accessor slice OOB".to_string());
            }
            let slice = &bin[start..start + need];
            let mut out = Vec::with_capacity(acc.count * comps);
            for c in slice.chunks_exact(4) {
                out.push(f32::from_le_bytes(c.try_into().unwrap()));
            }
            Ok(out)
        };

        let mut clips = Vec::new();
        for (ai, anim) in doc.animations.iter().enumerate() {
            let mut bone_rot: BTreeMap<String, Vec<(f32, Quat)>> = BTreeMap::new();
            let mut bone_pos: BTreeMap<String, Vec<(f32, [f32; 3])>> = BTreeMap::new();
            let mut max_t = 0.0f32;

            for ch in &anim.channels {
                let Some(node_name) = doc.nodes.get(ch.target.node).and_then(|n| n.name.as_deref()) else {
                    continue;
                };
                let Some(bone_name) = skel.resolve_bone_name(node_name) else {
                    continue;
                };
                let samp = anim.samplers.get(ch.sampler).ok_or("Anim sampler OOB")?;
                let times = read_f32s(samp.input, 1)?;
                if let Some(&lt) = times.last() {
                    max_t = max_t.max(lt);
                }
                match ch.target.path.as_str() {
                    "rotation" => {
                        let vals = read_f32s(samp.output, 4)?;
                        let entry = bone_rot.entry(bone_name.to_string()).or_default();
                        for (i, &t) in times.iter().enumerate() {
                            if i * 4 + 3 < vals.len() {
                                entry.push((t, quat_normalize([vals[i * 4], vals[i * 4 + 1], vals[i * 4 + 2], vals[i * 4 + 3]])));
                            }
                        }
                    }
                    "translation" => {
                        let vals = read_f32s(samp.output, 3)?;
                        let rest_p = doc.nodes.get(ch.target.node).and_then(|n| n.translation).unwrap_or([0.0, 0.0, 0.0]);
                        let entry = bone_pos.entry(bone_name.to_string()).or_default();
                        for (i, &t) in times.iter().enumerate() {
                            if i * 3 + 2 < vals.len() {
                                entry.push((t, [vals[i * 3] - rest_p[0], vals[i * 3 + 1] - rest_p[1], vals[i * 3 + 2] - rest_p[2]]));
                            }
                        }
                    }
                    _ => {}
                }
            }

            let mut tracks: BTreeMap<String, Vec<BoneKeyframe>> = BTreeMap::new();
            for (bone, rkeys) in bone_rot {
                let pkeys = bone_pos.remove(&bone).unwrap_or_default();
                let mut kf = Vec::with_capacity(rkeys.len());
                for (t, q) in rkeys {
                    let pos_offset = pkeys
                        .iter()
                        .min_by(|a, b| (a.0 - t).abs().partial_cmp(&(b.0 - t).abs()).unwrap())
                        .map(|p| p.1)
                        .unwrap_or([0.0, 0.0, 0.0]);
                    kf.push(BoneKeyframe {
                        time_s: t,
                        rot_deg: [0.0, 0.0, 0.0],
                        rot_quat: Some(q),
                        pos_offset,
                    });
                }
                tracks.insert(bone, kf);
            }
            for (bone, pkeys) in bone_pos {
                let kf = pkeys
                    .into_iter()
                    .map(|(t, p)| BoneKeyframe {
                        time_s: t,
                        rot_deg: [0.0, 0.0, 0.0],
                        rot_quat: Some(quat_identity()),
                        pos_offset: p,
                    })
                    .collect();
                tracks.insert(bone, kf);
            }

            clips.push(AnimationClip {
                schema_version: 1,
                name: anim
                    .name
                    .clone()
                    .unwrap_or_else(|| format!("anim_{ai}")),
                duration_s: max_t.max(0.01),
                looping: anim
                    .extras
                    .as_ref()
                    .and_then(|e| e.looping)
                    .unwrap_or(default_looping),
                tracks,
            });
        }
        Ok(clips)
    }
}

const UPPER_BODY_MASK: &[&str] = &[
    "Spine0",
    "Spine1",
    "Chest",
    "Neck",
    "Head",
    "Clavicle.L",
    "UpperArm.L",
    "Forearm.L",
    "ShieldNode.L",
    "Hand.L",
    "WeaponHand.L",
    "EquipNode.L",
    "Clavicle.R",
    "UpperArm.R",
    "Forearm.R",
    "Hand.R",
    "WeaponHand.R",
    "EquipNode.R",
];

/// Layered quaternion animation graph player with smooth cross-fades, upper-body masks,
/// full-body action overrides, and ragdoll-to-animation recovery blending.
#[derive(Debug, Clone)]
pub struct AnimGraphPlayer {
    pub active_clip: String,
    pub active_time: f32,
    pub prev_clip: Option<String>,
    pub prev_time: f32,
    pub crossfade_t: f32,
    pub crossfade_dur: f32,
    pub hold_clip: Option<String>,
    pub hold_target: bool,
    pub hold_time: f32,
    pub hold_weight: f32,
    pub overlay_clip: Option<String>,
    pub overlay_time: f32,
    pub overlay_loop: bool,
    pub overlay_weight: f32,
    pub overlay_speed: f32,
    pub overlay_full_body: bool,
    pub overlay_hold_end: bool,
    pub overlay_no_fade_in: bool,
    pub recovery_pose: Option<(SkeletonPose, f32, f32)>,
    pub hit_stop_s: f32,
    pub pelvis_ik_y: f32,
    pub foot_lock_world_xz: [Option<[f32; 2]>; 2],
    pub foot_lock_blend: f32,
    pub foot_normal_smooth: [[f32; 3]; 2],
    pub foot_step_from_xz: [[f32; 2]; 2],
    pub foot_step_t: [f32; 2],
}

impl Default for AnimGraphPlayer {
    fn default() -> Self {
        Self {
            active_clip: "idle_relaxed".to_string(),
            active_time: 0.0,
            prev_clip: None,
            prev_time: 0.0,
            crossfade_t: 1.0,
            crossfade_dur: 0.16,
            hold_clip: None,
            hold_target: false,
            hold_time: 0.0,
            hold_weight: 0.0,
            overlay_clip: None,
            overlay_time: 0.0,
            overlay_loop: true,
            overlay_weight: 0.0,
            overlay_speed: 1.0,
            overlay_full_body: false,
            overlay_hold_end: false,
            overlay_no_fade_in: false,
            recovery_pose: None,
            hit_stop_s: 0.0,
            pelvis_ik_y: 0.0,
            foot_lock_world_xz: [None, None],
            foot_lock_blend: 0.0,
            foot_normal_smooth: [[0.0, 1.0, 0.0]; 2],
            foot_step_from_xz: [[0.0; 2]; 2],
            foot_step_t: [1.0, 1.0],
        }
    }
}

fn is_locomotion_clip(name: &str) -> bool {
    name.starts_with("walk")
        || name.starts_with("run")
        || name.starts_with("sprint")
        || name.starts_with("sneak_walk")
        || name.starts_with("stroll")
        || name.starts_with("jog")
        || name.starts_with("dash")
        || name.starts_with("wade")
        || name == "prowl_fwd"
}

#[inline]
fn quintic_smooth(t: f32) -> f32 {
    let u = t.clamp(0.0, 1.0);
    u * u * u * (u * (u * 6.0 - 15.0) + 10.0)
}

impl AnimGraphPlayer {
    pub fn set_base_clip(&mut self, clip_name: &str) {
        if self.active_clip != clip_name {
            let keep_stride_phase = is_locomotion_clip(&self.active_clip) && is_locomotion_clip(clip_name);
            let carry_time = if keep_stride_phase { self.active_time } else { 0.0 };
            self.prev_clip = Some(self.active_clip.clone());
            self.prev_time = self.active_time;
            self.active_clip = clip_name.to_string();
            self.active_time = carry_time;
            self.crossfade_t = 0.0;
        }
    }

    pub fn trigger_hit_stop(&mut self, duration_s: f32) {
        self.hit_stop_s = self.hit_stop_s.max(duration_s.clamp(0.0, 0.14));
    }

    pub fn set_hold_clip(&mut self, clip: Option<&str>) {
        match clip {
            Some(c) => {
                if self.hold_clip.as_deref() != Some(c) {
                    self.hold_clip = Some(c.to_string());
                    self.hold_time = 0.0;
                }
                self.hold_target = true;
            }
            None => {
                self.hold_target = false;
            }
        }
    }

    pub fn trigger_overlay(&mut self, clip_name: &str, looping: bool) {
        if self.overlay_clip.as_deref() != Some(clip_name) || !looping {
            self.overlay_clip = Some(clip_name.to_string());
            self.overlay_time = 0.0;
            self.overlay_loop = looping;
            self.overlay_weight = 1.0;
            self.overlay_speed = 1.0;
            self.overlay_full_body = false;
            self.overlay_no_fade_in = false;
        }
    }

    pub fn trigger_overlay_loop(&mut self, clip_name: &str, full_body: bool, no_fade_in: bool) {
        if self.overlay_clip.as_deref() != Some(clip_name) || !self.overlay_loop {
            self.overlay_clip = Some(clip_name.to_string());
            self.overlay_time = 0.0;
            self.overlay_loop = true;
            self.overlay_weight = 1.0;
            self.overlay_speed = 1.0;
            self.overlay_full_body = full_body;
            self.overlay_hold_end = false;
            self.overlay_no_fade_in = no_fade_in;
        }
    }

    pub fn set_overlay_speed(&mut self, speed: f32) {
        self.overlay_speed = speed.clamp(0.25, 3.0);
    }

    pub fn trigger_action(&mut self, clip_name: &str, full_body: bool) {
        self.overlay_clip = Some(clip_name.to_string());
        self.overlay_time = 0.0;
        self.overlay_loop = false;
        self.overlay_weight = 1.0;
        self.overlay_speed = 1.0;
        self.overlay_full_body = full_body;
        self.overlay_hold_end = false;
        self.overlay_no_fade_in = false;
    }

    pub fn trigger_action_hold_end(&mut self, clip_name: &str, full_body: bool) {
        self.trigger_action(clip_name, full_body);
        self.overlay_hold_end = true;
    }

    pub fn trigger_action_chained(
        &mut self,
        clip_name: &str,
        full_body: bool,
        hold_end: bool,
        no_fade_in: bool,
    ) {
        self.overlay_clip = Some(clip_name.to_string());
        self.overlay_time = 0.0;
        self.overlay_loop = false;
        self.overlay_weight = 1.0;
        self.overlay_speed = 1.0;
        self.overlay_full_body = full_body;
        self.overlay_hold_end = hold_end;
        self.overlay_no_fade_in = no_fade_in;
    }

    pub fn set_overlay_full_body(&mut self, full_body: bool) {
        if self.overlay_clip.is_some() {
            self.overlay_full_body = full_body;
        }
    }

    pub fn is_action_active(&self) -> bool {
        self.overlay_clip.is_some() && !self.overlay_loop
    }

    pub fn clear_overlay(&mut self) {
        self.overlay_clip = None;
        self.overlay_weight = 0.0;
        self.overlay_speed = 1.0;
        self.overlay_full_body = false;
        self.overlay_hold_end = false;
        self.overlay_no_fade_in = false;
    }

    pub fn begin_ragdoll_recovery(&mut self, snapshot: SkeletonPose, get_up_clip: &str) {
        self.recovery_pose = Some((snapshot, 0.0, 0.40));
        self.prev_clip = None;
        self.active_clip = get_up_clip.to_string();
        self.active_time = 0.0;
        self.crossfade_t = 1.0;
    }

    /// Name of the clip currently driving this player (used for equip-node sampling).
    pub fn active_clip_name(&self) -> &str {
        &self.active_clip
    }

    /// Current evaluation time within the active clip.
    pub fn active_clip_time(&self) -> f32 {
        self.active_time
    }

    /// True when the active clip or ragdoll recovery explicitly poses legs off the floor.
    pub fn clip_overrides_foot_ik(&self) -> bool {
        self.recovery_pose.is_some()
            || self.active_clip.starts_with("sit_")
            || self.active_clip.starts_with("paddle_")
            || self.active_clip.starts_with("hop_")
            || self.active_clip.starts_with("rise_")
    }

    /// True when the active clip drives leg stepping instead of planting feet in place.
    pub fn clip_drives_foot_locomotion(&self) -> bool {
        self.clip_overrides_foot_ik() || is_locomotion_clip(&self.active_clip)
    }

    pub fn step_and_evaluate(
        &mut self,
        skel: &CompiledSkeleton,
        clips: &BTreeMap<String, AnimationClip>,
        dt: f32,
    ) -> SkeletonPose {
        let eff_dt = if self.hit_stop_s > 0.0 {
            self.hit_stop_s = (self.hit_stop_s - dt).max(0.0);
            dt * 0.14
        } else {
            dt
        };
        self.active_time += eff_dt;
        self.prev_time += eff_dt;
        if self.crossfade_t < 1.0 {
            self.crossfade_t = (self.crossfade_t + eff_dt / self.crossfade_dur.max(0.01)).min(1.0);
        }

        let cur = skel.sample_clip_pose(clips.get(&self.active_clip), self.active_time);
        let mut pose = if let Some(prev_name) = &self.prev_clip {
            if self.crossfade_t < 1.0 {
                let prev = skel.sample_clip_pose(clips.get(prev_name), self.prev_time);
                prev.blend(&cur, quintic_smooth(self.crossfade_t), skel.names.len())
            } else {
                self.prev_clip = None;
                cur
            }
        } else {
            cur
        };

        let target_w = if self.hold_target { 1.0 } else { 0.0 };
        let step_w = dt / 0.15;
        if self.hold_weight < target_w {
            self.hold_weight = (self.hold_weight + step_w).min(1.0);
        } else if self.hold_weight > target_w {
            self.hold_weight = (self.hold_weight - step_w).max(0.0);
        }
        self.hold_time += dt;
        if self.hold_weight > 0.0 {
            if let Some(hc_name) = &self.hold_clip {
                if let Some(hc) = clips.get(hc_name) {
                    let sample_t = if self.active_clip == *hc_name {
                        self.active_time
                    } else {
                        self.hold_time
                    };
                    let hold_pose = skel.sample_clip_pose(Some(hc), sample_t);
                    let is_upper_descendant = |mut bi: usize| -> bool {
                        for _ in 0..12 {
                            let lname = skel.names[bi].to_ascii_lowercase();
                            if matches!(
                                lname.as_str(),
                                "spine0" | "spine_01" | "spine1" | "spine_02" | "chest" | "spine_03"
                                    | "neck" | "neck_01" | "head"
                                    | "weaponhand.l" | "weaponhand.r" | "equipnode.l" | "equipnode.r" | "shieldnode.l"
                            ) {
                                return true;
                            }
                            let Some(pi) = skel.parent_indices[bi] else {
                                return false;
                            };
                            bi = pi;
                        }
                        false
                    };
                    for bi in 0..skel.names.len() {
                        if !is_upper_descendant(bi) && !UPPER_BODY_MASK.iter().any(|m| skel.resolve_bone_name(m) == Some(skel.names[bi].as_str())) {
                            continue;
                        }
                        let lname = skel.names[bi].to_ascii_lowercase();
                        let share = if matches!(
                            lname.as_str(),
                            "spine0" | "spine_01" | "spine1" | "spine_02" | "chest" | "spine_03" | "neck" | "neck_01" | "head"
                        ) {
                            0.55
                        } else {
                            1.0
                        };
                        pose.local_rot[bi] = quat_slerp(
                            pose.local_rot[bi],
                            hold_pose.local_rot[bi],
                            self.hold_weight * share,
                        );
                        let has_track = hc.tracks.keys().any(|tk| {
                            tk == &skel.names[bi] || skel.resolve_bone_name(tk) == Some(skel.names[bi].as_str())
                        });
                        if has_track {
                            for axis in 0..3 {
                                pose.local_pos[bi][axis] +=
                                    (hold_pose.local_pos[bi][axis] - pose.local_pos[bi][axis])
                                        * self.hold_weight * share;
                            }
                        }
                    }
                }
            }
        } else if !self.hold_target {
            self.hold_clip = None;
        }

        if let Some(ov_name) = self.overlay_clip.clone() {
            if let Some(ov_clip) = clips.get(&ov_name) {
                self.overlay_time += eff_dt * self.overlay_speed;
                if !self.overlay_loop && self.overlay_time >= ov_clip.duration_s {
                    if self.overlay_hold_end {
                        self.overlay_time = (ov_clip.duration_s - 0.01).max(0.0);
                    } else {
                        self.overlay_clip = None;
                        self.overlay_weight = 0.0;
                        self.overlay_full_body = false;
                    }
                }
                if self.overlay_clip.is_some() {
                    let ov_pose = skel.sample_clip_pose(Some(ov_clip), self.overlay_time);
                    let fade_in = if self.overlay_no_fade_in {
                        1.0
                    } else {
                        quintic_smooth((self.overlay_time / 0.09).clamp(0.0, 1.0))
                    };
                    let fade_out = if !self.overlay_loop && !self.overlay_hold_end {
                        quintic_smooth(((ov_clip.duration_s - self.overlay_time) / 0.16).clamp(0.0, 1.0))
                    } else {
                        1.0
                    };
                    let w = (self.overlay_weight * fade_in * fade_out).clamp(0.0, 1.0);
                    if self.overlay_full_body {
                        pose = pose.blend(&ov_pose, w, skel.names.len());
                    } else {
                        // Partial-body overlay: ONLY blend upper-body bones explicitly keyed in `ov_clip.tracks`
                        // so attacks never drive lower-body / leg bones during movement, while compensating
                        // for any Pelvis Y-yaw offset between base locomotion and the combat clip.
                        let pelv_idx = skel.bone_index("Pelvis");
                        let q_pelvis_comp = pelv_idx.and_then(|pi| {
                            let has_pelv = ov_clip.tracks.keys().any(|tk| {
                                tk == &skel.names[pi] || skel.resolve_bone_name(tk) == Some(skel.names[pi].as_str())
                            });
                            if !has_pelv {
                                return None;
                            }
                            let bf = quat_rotate_vec3(pose.local_rot[pi], [0.0, 0.0, 1.0]);
                            let of = quat_rotate_vec3(ov_pose.local_rot[pi], [0.0, 0.0, 1.0]);
                            let by = bf[0].atan2(bf[2]);
                            let oy = of[0].atan2(of[2]);
                            let mut dy = (oy - by + std::f32::consts::PI).rem_euclid(std::f32::consts::TAU) - std::f32::consts::PI;
                            dy = dy.clamp(-0.95, 0.95);
                            Some(quat_from_axis_angle([0.0, 1.0, 0.0], dy))
                        });
                        for bname in ov_clip.tracks.keys() {
                            if !is_upper_body_bone(bname) {
                                continue;
                            }
                            if let Some(bi) = skel.bone_index(bname) {
                                let target_rot = if let (Some(pi), Some(qc)) = (pelv_idx, q_pelvis_comp) {
                                    if skel.parent_indices[bi] == Some(pi) {
                                        quat_normalize(quat_mul(qc, ov_pose.local_rot[bi]))
                                    } else {
                                        ov_pose.local_rot[bi]
                                    }
                                } else {
                                    ov_pose.local_rot[bi]
                                };
                                pose.local_rot[bi] =
                                    quat_slerp(pose.local_rot[bi], target_rot, w);
                                for axis in 0..3 {
                                    pose.local_pos[bi][axis] +=
                                        (ov_pose.local_pos[bi][axis] - pose.local_pos[bi][axis]) * w;
                                }
                            }
                        }
                    }
                }
            } else {
                self.clear_overlay();
            }
        }

        if let Some((snap, mut elapsed, dur)) = self.recovery_pose {
            elapsed += dt;
            let alpha = (elapsed / dur.max(0.01)).clamp(0.0, 1.0);
            pose = snap.blend(&pose, alpha, skel.names.len());
            if alpha >= 1.0 {
                self.recovery_pose = None;
            } else {
                self.recovery_pose = Some((snap, elapsed, dur));
            }
        }

        pose
    }
}

/// Analytical Two-Bone Foot-Planting & Surface-Normal Ankle IK in actor space.
/// Adapts pelvis height smoothly, preserves forward knee pole-vector hinge bending,
/// and aligns ankles to step/coping surface normals.
pub fn apply_foot_ik_locked(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    foot_ground_actor_y: [f32; 2],
    foot_normals_actor: [[f32; 3]; 2],
    foot_target_actor_xz: [Option<[f32; 2]>; 2],
    foot_lift_y: [f32; 2],
    pelvis_ik_y: &mut f32,
    dt: f32,
) -> [f32; 2] {
    let mut clearances = [f32::INFINITY; 2];
    let Some(pelv_i) = skel.bone_index("Pelvis") else {
        return clearances;
    };
    let min_g = foot_ground_actor_y[0].min(foot_ground_actor_y[1]);
    let target_pelv = if min_g < -0.004 {
        min_g.clamp(-0.24, 0.0)
    } else if min_g > 0.01 && (foot_ground_actor_y[0] - foot_ground_actor_y[1]).abs() < 0.08 {
        (min_g * 0.35).clamp(0.0, 0.08)
    } else {
        0.0
    };
    let alpha = (1.0 - (-16.0 * dt.clamp(0.001, 0.1)).exp()).clamp(0.0, 1.0);
    *pelvis_ik_y += (target_pelv - *pelvis_ik_y) * alpha;
    pose.local_pos[pelv_i][1] += *pelvis_ik_y;

    let (world_mats, world_rots, _) = skel.pose_to_world_and_palette(pose);
    let legs = [
        ("Thigh.L", "Calf.L", "Foot.L", foot_ground_actor_y[0], foot_normals_actor[0], foot_target_actor_xz[0], foot_lift_y[0]),
        ("Thigh.R", "Calf.R", "Foot.R", foot_ground_actor_y[1], foot_normals_actor[1], foot_target_actor_xz[1], foot_lift_y[1]),
    ];

    for (leg_i, (th_name, cf_name, ft_name, ground_y, surf_n, lock_xz, lift_y)) in
        legs.into_iter().enumerate()
    {
        let (Some(th_i), Some(cf_i), Some(ft_i)) = (
            skel.bone_index(th_name),
            skel.bone_index(cf_name),
            skel.bone_index(ft_name),
        ) else {
            continue;
        };
        let p_hip = [world_mats[th_i][12], world_mats[th_i][13], world_mats[th_i][14]];
        let p_knee = [world_mats[cf_i][12], world_mats[cf_i][13], world_mats[cf_i][14]];
        let p_foot = [world_mats[ft_i][12], world_mats[ft_i][13], world_mats[ft_i][14]];

        let ankle_clearance = skel.rest_world_pos[ft_i][1].clamp(0.05, 0.12);
        let [desired_x, desired_z] = lock_xz.unwrap_or([p_foot[0], p_foot[2]]);
        let desired_y = if lock_xz.is_some() && lift_y <= 0.001 {
            (ground_y + ankle_clearance).min(p_hip[1] - 0.14)
        } else {
            (ground_y + ankle_clearance + lift_y)
                .max(p_foot[1] + lift_y * 0.5)
                .min(p_hip[1] - 0.14)
        };
        clearances[leg_i] = if lock_xz.is_some() && lift_y <= 0.001 {
            0.0
        } else {
            (desired_y - (ground_y + ankle_clearance)).max(0.0)
        };
        let contact_w = if lock_xz.is_some() && lift_y <= 0.001 {
            1.0
        } else {
            (1.0 - ((p_foot[1] - (ground_y + ankle_clearance)).max(0.0) / 0.10)).clamp(0.0, 1.0)
        };

        let mut new_cf_world = world_rots[cf_i];
        let xz_err = (desired_x - p_foot[0]).hypot(desired_z - p_foot[2]);
        let total_err = xz_err.hypot(desired_y - p_foot[1]);
        // Smooth continuous ramp over 1.5mm..12.0mm (eliminates 4.0mm 1-frame deadband toggle)
        let err_w = quintic_smooth(((total_err - 0.0015) / (0.0120 - 0.0015)).clamp(0.0, 1.0));
        if err_w > 1e-4 {
            let target = [desired_x, desired_y, desired_z];
            let v_hk = [p_knee[0] - p_hip[0], p_knee[1] - p_hip[1], p_knee[2] - p_hip[2]];
            let v_kf = [p_foot[0] - p_knee[0], p_foot[1] - p_knee[1], p_foot[2] - p_knee[2]];
            let l1 = (v_hk[0] * v_hk[0] + v_hk[1] * v_hk[1] + v_hk[2] * v_hk[2]).sqrt().max(0.1);
            let l2 = (v_kf[0] * v_kf[0] + v_kf[1] * v_kf[1] + v_kf[2] * v_kf[2]).sqrt().max(0.1);
            let max_len = l1 + l2;

            let to_t = [target[0] - p_hip[0], target[1] - p_hip[1], target[2] - p_hip[2]];
            let raw_dist = (to_t[0] * to_t[0] + to_t[1] * to_t[1] + to_t[2] * to_t[2]).sqrt().max(0.08);
            let u_dir = [to_t[0] / raw_dist, to_t[1] / raw_dist, to_t[2] / raw_dist];

            // C1 soft straight-leg knee-extension compression (prevents cos_hip -> 0.995 10x singularity pops)
            let soft_start = max_len * 0.965;
            let hard_cap = max_len * 0.988;
            let dist = if raw_dist > soft_start {
                let span = (hard_cap - soft_start).max(1e-4);
                soft_start + span * (1.0 - (-(raw_dist - soft_start) / span).exp())
            } else {
                raw_dist
            };

            let cos_hip = ((l1 * l1 + dist * dist - l2 * l2) / (2.0 * l1 * dist)).clamp(-0.990, 0.990);
            let sin_hip = (1.0 - cos_hip * cos_hip).max(0.0).sqrt();

            // Preserve the animation's natural FK knee bend plane rotated onto u_dir;
            // blend smoothly to actor-forward +Z only when the FK leg is nearly straight.
            let fk_hf = [p_foot[0] - p_hip[0], p_foot[1] - p_hip[1], p_foot[2] - p_hip[2]];
            let fk_hf_len = (fk_hf[0] * fk_hf[0] + fk_hf[1] * fk_hf[1] + fk_hf[2] * fk_hf[2]).sqrt().max(1e-4);
            let u_fk = [fk_hf[0] / fk_hf_len, fk_hf[1] / fk_hf_len, fk_hf[2] / fk_hf_len];
            let dot_fk = v_hk[0] * u_fk[0] + v_hk[1] * u_fk[1] + v_hk[2] * u_fk[2];
            let fk_perp = [
                v_hk[0] - u_fk[0] * dot_fk,
                v_hk[1] - u_fk[1] * dot_fk,
                v_hk[2] - u_fk[2] * dot_fk,
            ];
            let fk_perp_len = (fk_perp[0] * fk_perp[0] + fk_perp[1] * fk_perp[1] + fk_perp[2] * fk_perp[2]).sqrt();
            let q_align = quat_between_vectors(u_fk, u_dir);
            let rot_fk_perp = quat_rotate_vec3(q_align, fk_perp);
            let fk_trust = (fk_perp_len / 0.025).clamp(0.0, 1.0);
            let pole_raw = [
                rot_fk_perp[0] * fk_trust,
                rot_fk_perp[1] * fk_trust,
                rot_fk_perp[2] * fk_trust + (1.0 - fk_trust) * 0.25,
            ];
            let dot_pu = pole_raw[0] * u_dir[0] + pole_raw[1] * u_dir[1] + pole_raw[2] * u_dir[2];
            let mut perp = [
                pole_raw[0] - u_dir[0] * dot_pu,
                pole_raw[1] - u_dir[1] * dot_pu,
                pole_raw[2] - u_dir[2] * dot_pu,
            ];
            let plen = (perp[0] * perp[0] + perp[1] * perp[1] + perp[2] * perp[2]).sqrt();
            if plen > 1e-4 {
                perp = [perp[0] / plen, perp[1] / plen, perp[2] / plen];
            } else {
                perp = [0.0, 0.0, 1.0];
            }

            let new_knee = [
                p_hip[0] + (u_dir[0] * cos_hip + perp[0] * sin_hip) * l1,
                p_hip[1] + (u_dir[1] * cos_hip + perp[1] * sin_hip) * l1,
                p_hip[2] + (u_dir[2] * cos_hip + perp[2] * sin_hip) * l1,
            ];
            let new_hk = [new_knee[0] - p_hip[0], new_knee[1] - p_hip[1], new_knee[2] - p_hip[2]];
            let new_kf = [target[0] - new_knee[0], target[1] - new_knee[1], target[2] - new_knee[2]];

            let dq_th = quat_between_vectors(v_hk, new_hk);
            let solved_th_world = quat_normalize(quat_mul(dq_th, world_rots[th_i]));
            let blended_th_world = quat_slerp(world_rots[th_i], solved_th_world, err_w);
            let parent_th = skel.parent_indices[th_i]
                .map(|pi| world_rots[pi])
                .unwrap_or_else(quat_identity);
            pose.local_rot[th_i] = quat_normalize(quat_mul(quat_conj(parent_th), blended_th_world));

            let dq_cf = quat_between_vectors(v_kf, new_kf);
            let solved_cf_world = quat_normalize(quat_mul(dq_cf, world_rots[cf_i]));
            new_cf_world = quat_slerp(world_rots[cf_i], solved_cf_world, err_w);
            pose.local_rot[cf_i] = quat_normalize(quat_mul(quat_conj(blended_th_world), new_cf_world));
        }

        // Align planted ankle to ground/step surface normal so toes don't clip into steps
        if contact_w > 0.05 {
            let n_len = (surf_n[0] * surf_n[0] + surf_n[1] * surf_n[1] + surf_n[2] * surf_n[2]).sqrt();
            let n = if n_len > 1e-4 {
                [surf_n[0] / n_len, surf_n[1] / n_len, surf_n[2] / n_len]
            } else {
                [0.0, 1.0, 0.0]
            };
            let dq_slope = quat_between_vectors([0.0, 1.0, 0.0], n);
            let target_ft_world = quat_normalize(quat_mul(dq_slope, world_rots[ft_i]));
            let blended_ft_world = quat_slerp(world_rots[ft_i], target_ft_world, contact_w * 0.85);
            pose.local_rot[ft_i] = quat_normalize(quat_mul(quat_conj(new_cf_world), blended_ft_world));
        }
    }
    clearances
}

pub fn apply_foot_ik_detailed(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    foot_ground_actor_y: [f32; 2],
    foot_normals_actor: [[f32; 3]; 2],
    pelvis_ik_y: &mut f32,
    dt: f32,
) -> [f32; 2] {
    apply_foot_ik_locked(
        skel,
        pose,
        foot_ground_actor_y,
        foot_normals_actor,
        [None, None],
        [0.0, 0.0],
        pelvis_ik_y,
        dt,
    )
}

pub fn apply_foot_ik(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    foot_ground_actor_y: [f32; 2],
) {
    let mut pelv_y = 0.0f32;
    apply_foot_ik_detailed(
        skel,
        pose,
        foot_ground_actor_y,
        [[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]],
        &mut pelv_y,
        1.0,
    );
}

/// Smooth Neck + Head Look-At IK in actor space.
pub fn apply_look_at_ik(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    target_actor: [f32; 3],
    weight: f32,
) {
    apply_look_at_ik_inner(skel, pose, target_actor, weight, false);
}

pub fn apply_look_at_ik_with_spine(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    target_actor: [f32; 3],
    weight: f32,
) {
    apply_look_at_ik_inner(skel, pose, target_actor, weight, true);
}

fn apply_look_at_ik_inner(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    target_actor: [f32; 3],
    weight: f32,
    include_spine: bool,
) {
    let w = weight.clamp(0.0, 1.0);
    if w <= 0.001 {
        return;
    }
    let (Some(_), Some(head_i)) = (skel.bone_index("Neck"), skel.bone_index("Head")) else {
        return;
    };
    let (world_mats, _, _) = skel.pose_to_world_and_palette(pose);
    let hp = [world_mats[head_i][12], world_mats[head_i][13], world_mats[head_i][14]];
    let dx = target_actor[0] - hp[0];
    let dy = target_actor[1] - hp[1];
    let dz = target_actor[2] - hp[2];
    let horiz = (dx * dx + dz * dz).sqrt().max(0.05);
    let yaw = dx.atan2(dz).clamp(-0.95, 0.95) * w;
    let pitch = (-dy).atan2(horiz).clamp(-0.55, 0.55) * w;

    apply_tdm_headtrack(skel, pose, yaw, pitch, include_spine);
}

/// True Directional Movement (TDM) procedural banking/leaning distributed across Pelvis -> Chest.
pub fn apply_directional_lean(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    roll_rad: f32,
    pitch_rad: f32,
) {
    if roll_rad.abs() <= 1e-4 && pitch_rad.abs() <= 1e-4 {
        return;
    }
    for (bname, share) in [
        ("Pelvis", 0.20f32),
        ("Spine0", 0.25),
        ("Spine1", 0.30),
        ("Chest", 0.25),
    ] {
        if let Some(bi) = skel.bone_index(bname) {
            let q_lean = quat_mul(
                quat_from_axis_angle([0.0, 0.0, 1.0], roll_rad * share),
                quat_from_axis_angle([1.0, 0.0, 0.0], pitch_rad * share),
            );
            pose.local_rot[bi] = quat_normalize(quat_mul(pose.local_rot[bi], q_lean));
        }
    }
}

/// TDM smooth headtracking with optional spine distribution (`bHeadtrackSpine`).
pub fn apply_tdm_headtrack(
    skel: &CompiledSkeleton,
    pose: &mut SkeletonPose,
    yaw_rad: f32,
    pitch_rad: f32,
    include_spine: bool,
) {
    if yaw_rad.abs() <= 1e-4 && pitch_rad.abs() <= 1e-4 {
        return;
    }
    let shares: &[(&str, f32)] = if include_spine {
        &[("Spine1", 0.15), ("Chest", 0.20), ("Neck", 0.30), ("Head", 0.35)]
    } else {
        &[("Neck", 0.35), ("Head", 0.65)]
    };
    for &(bname, share) in shares {
        if let Some(bi) = skel.bone_index(bname) {
            let q = quat_mul(
                quat_from_axis_angle([0.0, 1.0, 0.0], yaw_rad * share),
                quat_from_axis_angle([1.0, 0.0, 0.0], pitch_rad * share),
            );
            pose.local_rot[bi] = quat_normalize(quat_mul(pose.local_rot[bi], q));
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AnimCondition {
    #[serde(default)]
    pub actor_id: Option<String>,
    #[serde(default)]
    pub posture: Option<String>,
    #[serde(default)]
    pub weapon_type: Option<String>,
    #[serde(default)]
    pub moving: Option<bool>,
    #[serde(default)]
    pub walking: Option<bool>,
    #[serde(default)]
    pub sprinting: Option<bool>,
    #[serde(default)]
    pub sneaking: Option<bool>,
    #[serde(default)]
    pub wet: Option<bool>,
    #[serde(default)]
    pub airborne: Option<bool>,
    #[serde(default)]
    pub move_dir: Option<String>,
}

#[derive(Debug, Clone, Copy)]
pub struct AnimEvalContext<'a> {
    pub actor_id: &'a str,
    pub posture: &'a str,
    pub weapon_type: &'a str,
    pub moving: bool,
    pub walking: bool,
    pub sprinting: bool,
    pub sneaking: bool,
    pub wet: bool,
    pub airborne: bool,
    pub move_dir: &'a str,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AnimReplacerRule {
    pub priority: i32,
    pub clip: String,
    #[serde(default)]
    pub condition: AnimCondition,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReplacerRulesFile {
    pub schema_version: u32,
    pub rules: Vec<AnimReplacerRule>,
}

impl ReplacerRulesFile {
    pub fn select_clip(&self, ctx: &AnimEvalContext<'_>) -> Option<&str> {
        let mut sorted: Vec<&AnimReplacerRule> = self.rules.iter().collect();
        sorted.sort_by(|a, b| b.priority.cmp(&a.priority));
        for rule in sorted {
            let c = &rule.condition;
            if let Some(req_actor) = &c.actor_id {
                if req_actor != ctx.actor_id {
                    continue;
                }
            }
            if let Some(req_posture) = &c.posture {
                if req_posture != ctx.posture {
                    continue;
                }
            }
            if let Some(req_wt) = &c.weapon_type {
                if req_wt != ctx.weapon_type {
                    continue;
                }
            }
            if let Some(req_m) = c.moving {
                if req_m != ctx.moving {
                    continue;
                }
            }
            if let Some(req_wk) = c.walking {
                if req_wk != ctx.walking {
                    continue;
                }
            }
            if let Some(req_sp) = c.sprinting {
                if req_sp != ctx.sprinting {
                    continue;
                }
            }
            if let Some(req_sn) = c.sneaking {
                if req_sn != ctx.sneaking {
                    continue;
                }
            }
            if let Some(req_w) = c.wet {
                if req_w != ctx.wet {
                    continue;
                }
            }
            if let Some(req_ab) = c.airborne {
                if req_ab != ctx.airborne {
                    continue;
                }
            }
            if let Some(req_dir) = &c.move_dir {
                if req_dir != ctx.move_dir {
                    continue;
                }
            }
            return Some(rule.clip.as_str());
        }
        None
    }
}

#[derive(Debug, Clone, Copy, Default)]
pub struct BehaviourWeights {
    pub lean: f32,
    pub arms_spread: f32,
    pub head_bob: f32,
    pub squash_stretch: f32,
    pub reach_dir: [f32; 3],
    pub reach_weight: f32,
}

impl SkeletonPose {
    pub fn apply_impact_spring(
        &mut self,
        skel: &CompiledSkeleton,
        impact_offset: [f32; 3],
        weights: &BehaviourWeights,
    ) {
        let ox = impact_offset[0].clamp(-0.35, 0.35);
        let oy = impact_offset[1].clamp(-0.35, 0.35);
        let oz = impact_offset[2].clamp(-0.35, 0.35);

        if let Some(pi) = skel.bone_index("Pelvis") {
            let squash_y = -0.05 * weights.squash_stretch.clamp(0.0, 1.5);
            self.local_pos[pi][0] += ox * 0.25;
            self.local_pos[pi][1] += oy * 0.28 + squash_y;
            self.local_pos[pi][2] += oz * 0.25;
        }

        let lean_gain = 0.45 + 0.65 * weights.lean.clamp(0.0, 1.5);
        let pitch_x = (oz * 1.4 - oy * 0.45 * weights.squash_stretch) * lean_gain;
        let roll_z = (-ox * 1.2) * lean_gain;
        for (bname, share) in [("Spine0", 0.30), ("Spine1", 0.35), ("Chest", 0.35)] {
            if let Some(bi) = skel.bone_index(bname) {
                let qx = quat_from_axis_angle([1.0, 0.0, 0.0], pitch_x * share);
                let qz = quat_from_axis_angle([0.0, 0.0, 1.0], roll_z * share);
                self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], quat_mul(qx, qz)));
            }
        }

        if let Some(hi) = skel.bone_index("Head") {
            let bob_gain = 0.35 + 0.75 * weights.head_bob.clamp(0.0, 1.5);
            let h_pitch = (-oz * 0.8 + oy * 0.6) * bob_gain;
            let qh = quat_from_axis_angle([1.0, 0.0, 0.0], h_pitch.clamp(-0.45, 0.45));
            self.local_rot[hi] = quat_normalize(quat_mul(self.local_rot[hi], qh));
        }

        let spread = weights.arms_spread.clamp(0.0, 1.5);
        if spread > 0.01 {
            let flare = 0.42 * spread;
            if let Some(li) = skel.bone_index("UpperArm.L") {
                let ad = skel.arm_down_offset(true);
                let q_raw = quat_from_axis_angle([0.0, 0.0, 1.0], flare);
                let ql = quat_normalize(quat_mul(quat_conj(ad), quat_mul(q_raw, ad)));
                self.local_rot[li] = quat_normalize(quat_mul(self.local_rot[li], ql));
            }
            if let Some(ri) = skel.bone_index("UpperArm.R") {
                let ad = skel.arm_down_offset(false);
                let q_raw = quat_from_axis_angle([0.0, 0.0, 1.0], -flare);
                let qr = quat_normalize(quat_mul(quat_conj(ad), quat_mul(q_raw, ad)));
                self.local_rot[ri] = quat_normalize(quat_mul(self.local_rot[ri], qr));
            }
        }

    }


    /// Distribute actor-space yaw and vertical aim pitch across `Spine1`, `Chest`, and `Head`.
    /// Injects actor-space rotations through each bone's live parent chain so sideways
    /// stances (e.g. `bow_hold`) pitch and yaw cleanly without torso roll.
    pub fn apply_aim_yaw_pitch(
        &mut self,
        skel: &CompiledSkeleton,
        yaw_rad: f32,
        pitch_rad: f32,
        weight: f32,
    ) {
        let w = weight.clamp(0.0, 1.0);
        if w <= 1e-4 {
            return;
        }
        let yaw = yaw_rad.clamp(-1.05, 1.05) * w;
        let pitch = pitch_rad.clamp(-0.78, 0.78) * w;
        if yaw.abs() <= 1e-4 && pitch.abs() <= 1e-4 {
            return;
        }
        for (bname, share) in [("Spine1", 0.30_f32), ("Chest", 0.45), ("Head", 0.25)] {
            let Some(bi) = skel.bone_index(bname) else {
                continue;
            };
            let mut chain = [0usize; 16];
            let mut depth = 0usize;
            let mut cur = skel.parent_indices[bi];
            while let Some(pi) = cur {
                if depth >= chain.len() {
                    break;
                }
                chain[depth] = pi;
                depth += 1;
                cur = skel.parent_indices[pi];
            }
            let mut q_parent_world = quat_identity();
            for k in (0..depth).rev() {
                q_parent_world = quat_normalize(quat_mul(q_parent_world, self.local_rot[chain[k]]));
            }
            let q_yaw = quat_from_axis_angle([0.0, 1.0, 0.0], yaw * share);
            let q_pitch = quat_from_axis_angle([1.0, 0.0, 0.0], -pitch * share);
            let q_actor = quat_normalize(quat_mul(q_yaw, q_pitch));
            let q_local_delta = quat_normalize(quat_mul(
                quat_conj(q_parent_world),
                quat_mul(q_actor, q_parent_world),
            ));
            self.local_rot[bi] = quat_normalize(quat_mul(q_local_delta, self.local_rot[bi]));
        }
    }

    /// Distribute vertical aim pitch across `Spine1`, `Chest`, and `Head` for bow/block aiming.
    pub fn apply_aim_pitch(&mut self, skel: &CompiledSkeleton, pitch_rad: f32, weight: f32) {
        self.apply_aim_yaw_pitch(skel, 0.0, pitch_rad, weight);
    }

    /// Blend a partial-body `AnimationClip` over the current pose, filtering keyed bones with `allow_bone`.
    pub fn blend_clip_tracks_filtered<F: FnMut(&str) -> bool>(
        &mut self,
        skel: &CompiledSkeleton,
        clip: &AnimationClip,
        time_s: f32,
        weight: f32,
        mut allow_bone: F,
    ) {
        let w = weight.clamp(0.0, 1.0);
        if w <= 1e-4 {
            return;
        }
        let t = if clip.duration_s > 0.0001 {
            if clip.looping {
                time_s.rem_euclid(clip.duration_s)
            } else {
                time_s.clamp(0.0, clip.duration_s)
            }
        } else {
            0.0
        };
        for bname in clip.tracks.keys() {
            if !allow_bone(bname) {
                continue;
            }
            if let Some(bi) = skel.bone_index(bname) {
                if let Some((q, _)) = clip.sample_bone_quat(bname, t) {
                    self.local_rot[bi] = quat_slerp(self.local_rot[bi], q, w);
                }
            }
        }
    }

    /// Blend a partial-body `AnimationClip` over the current pose using only its keyed bone tracks.
    pub fn blend_clip_tracks(
        &mut self,
        skel: &CompiledSkeleton,
        clip: &AnimationClip,
        time_s: f32,
        weight: f32,
    ) {
        self.blend_clip_tracks_filtered(skel, clip, time_s, weight, |_| true);
    }

}

#[cfg(test)]
mod tests {
    use super::*;

    fn synthetic_tpose_skeleton() -> CompiledSkeleton {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Pelvis".into(), parent: None, rest_pos: [0.0, 0.90, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.42, 0.0] },
                BoneDef { name: "Clavicle.L".into(), parent: Some("Chest".into()), rest_pos: [0.075, 0.06, 0.0] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Clavicle.L".into()), rest_pos: [0.100, -0.04, 0.0] },
                BoneDef { name: "Forearm.L".into(), parent: Some("UpperArm.L".into()), rest_pos: [0.230, 0.0, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("Forearm.L".into()), rest_pos: [0.220, 0.0, 0.0] },
                BoneDef { name: "Clavicle.R".into(), parent: Some("Chest".into()), rest_pos: [-0.075, 0.06, 0.0] },
                BoneDef { name: "UpperArm.R".into(), parent: Some("Clavicle.R".into()), rest_pos: [-0.100, -0.04, 0.0] },
                BoneDef { name: "Forearm.R".into(), parent: Some("UpperArm.R".into()), rest_pos: [-0.230, 0.0, 0.0] },
                BoneDef { name: "Hand.R".into(), parent: Some("Forearm.R".into()), rest_pos: [-0.220, 0.0, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        CompiledSkeleton::from_def(&def).expect("valid synthetic T-pose skeleton")
    }

    #[test]
    fn tpose_arm_dirs_offsets_and_rest_palette() {
        let skel = synthetic_tpose_skeleton();

        let dir_l = skel.limb_rest_dir("UpperArm.L", "Forearm.L", [0.0, -1.0, 0.0]);
        let dir_r = skel.limb_rest_dir("UpperArm.R", "Forearm.R", [0.0, -1.0, 0.0]);
        assert!((dir_l[0] - 1.0).abs() < 1e-5 && dir_l[1].abs() < 1e-5 && dir_l[2].abs() < 1e-5);
        assert!((dir_r[0] + 1.0).abs() < 1e-5 && dir_r[1].abs() < 1e-5 && dir_r[2].abs() < 1e-5);

        let down_l = quat_rotate_vec3(skel.arm_down_offset(true), [1.0, 0.0, 0.0]);
        let down_r = quat_rotate_vec3(skel.arm_down_offset(false), [-1.0, 0.0, 0.0]);
        assert!((down_l[0]).abs() < 1e-4 && (down_l[1] + 1.0).abs() < 1e-4 && (down_l[2]).abs() < 1e-4);
        assert!((down_r[0]).abs() < 1e-4 && (down_r[1] + 1.0).abs() < 1e-4 && (down_r[2]).abs() < 1e-4);

        let rest = SkeletonPose::from_rest(&skel);
        let (_, _, palette) = skel.pose_to_world_and_palette(&rest);
        let id = mat4_identity();
        for i in 0..skel.names.len() {
            for k in 0..16 {
                assert!(
                    (palette[i][k] - id[k]).abs() < 1e-5,
                    "bone {} palette[{}] = {} != {}",
                    skel.names[i], k, palette[i][k], id[k]
                );
            }
        }
    }

    #[test]
    fn skeleton_def_honors_explicit_inverse_bind_matrices() {
        let rot = quat_from_axis_angle([0.0, 0.0, 1.0], std::f32::consts::FRAC_PI_2);
        let wm = mat4_from_quat_pos(rot, [0.0, 1.0, 0.0]);
        let ibm = mat4_inverse(&wm).expect("invertible");
        let mut rest_rotations = BTreeMap::new();
        rest_rotations.insert("BoneA".to_string(), rot);
        let mut inverse_bind_matrices = BTreeMap::new();
        inverse_bind_matrices.insert("BoneA".to_string(), ibm);

        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![BoneDef {
                name: "BoneA".into(),
                parent: None,
                rest_pos: [0.0, 1.0, 0.0],
            }],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations,
            inverse_bind_matrices,
            morph_bone_deltas: BTreeMap::new(),
        };
        let glb = def.to_glb_bytes();
        let parsed = SkeletonDef::from_glb_bytes(&glb).expect("parse IBM glb");
        assert!(parsed.inverse_bind_matrices.contains_key("BoneA"));
        let compiled = CompiledSkeleton::from_def(&parsed).expect("compile");
        let (_, _, pal) = compiled.pose_to_world_and_palette(&SkeletonPose::from_rest(&compiled));
        let id = mat4_identity();
        for k in 0..16 {
            assert!((pal[0][k] - id[k]).abs() < 1e-4);
        }
    }

    #[test]
    fn foot_ik_flat_ground_idle_keeps_ankles_under_pelvis_with_zero_oscillation() {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.935, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.109, 0.0, -0.003] },
                BoneDef { name: "Calf.L".into(), parent: Some("Thigh.L".into()), rest_pos: [-0.011, -0.428, 0.029] },
                BoneDef { name: "Foot.L".into(), parent: Some("Calf.L".into()), rest_pos: [-0.014, -0.436, -0.012] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.109, 0.0, -0.003] },
                BoneDef { name: "Calf.R".into(), parent: Some("Thigh.R".into()), rest_pos: [0.011, -0.428, 0.029] },
                BoneDef { name: "Foot.R".into(), parent: Some("Calf.R".into()), rest_pos: [0.014, -0.436, -0.012] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        let skel = CompiledSkeleton::from_def(&def).expect("synthetic leg skeleton");
        let pelv_i = skel.bone_index("Pelvis").unwrap();
        let tl_i = skel.bone_index("Thigh.L").unwrap();
        let cl_i = skel.bone_index("Calf.L").unwrap();
        let fl_i = skel.bone_index("Foot.L").unwrap();
        let tr_i = skel.bone_index("Thigh.R").unwrap();
        let cr_i = skel.bone_index("Calf.R").unwrap();
        let fr_i = skel.bone_index("Foot.R").unwrap();

        let lock_xz = [Some([0.084, 0.0]), Some([-0.084, 0.0])];
        let mut pelv_y = 0.0f32;
        let mut prev_fl = None::<[f32; 3]>;
        let mut prev_fr = None::<[f32; 3]>;
        let mut max_delta = 0.0f32;

        for tick in 0..120 {
            let mut pose = SkeletonPose::from_rest(&skel);
            // Slight realistic standing breath sway
            pose.local_rot[tl_i] = quat_from_axis_angle([1.0, 0.0, 0.0], -3.0_f32.to_radians());
            pose.local_rot[cl_i] = quat_from_axis_angle([1.0, 0.0, 0.0], 6.0_f32.to_radians());
            pose.local_rot[tr_i] = quat_from_axis_angle([1.0, 0.0, 0.0], -3.0_f32.to_radians());
            pose.local_rot[cr_i] = quat_from_axis_angle([1.0, 0.0, 0.0], 6.0_f32.to_radians());
            apply_foot_ik_locked(
                &skel,
                &mut pose,
                [0.0, 0.0],
                [[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]],
                lock_xz,
                [0.0, 0.0],
                &mut pelv_y,
                1.0 / 60.0,
            );
            let (wm, _, _) = skel.pose_to_world_and_palette(&pose);
            let pelv_z = wm[pelv_i][14];
            let fl = [wm[fl_i][12], wm[fl_i][13], wm[fl_i][14]];
            let fr = [wm[fr_i][12], wm[fr_i][13], wm[fr_i][14]];
            let kl_z = wm[cl_i][14];
            let kr_z = wm[cr_i][14];
            assert!((fl[2] - pelv_z).abs() < 0.04, "tick {tick}: Foot.L Z drifted ({} vs {pelv_z})", fl[2]);
            assert!((fr[2] - pelv_z).abs() < 0.04, "tick {tick}: Foot.R Z drifted ({} vs {pelv_z})", fr[2]);
            assert!(kl_z >= fl[2] - 0.01, "tick {tick}: left knee hyperextended backward ({kl_z} < {})", fl[2]);
            assert!(kr_z >= fr[2] - 0.01, "tick {tick}: right knee hyperextended backward ({kr_z} < {})", fr[2]);
            if let Some(p) = prev_fl {
                max_delta = max_delta.max(((fl[0] - p[0]).powi(2) + (fl[1] - p[1]).powi(2) + (fl[2] - p[2]).powi(2)).sqrt());
            }
            if let Some(p) = prev_fr {
                max_delta = max_delta.max(((fr[0] - p[0]).powi(2) + (fr[1] - p[1]).powi(2) + (fr[2] - p[2]).powi(2)).sqrt());
            }
            prev_fl = Some(fl);
            prev_fr = Some(fr);
        }
        assert!(max_delta < 0.002, "Foot IK oscillated during flat idle: max_delta={max_delta}");
    }

    #[test]
    fn morphed_skeleton_shifts_pivots_with_identity_rest_palette() {
        let mut female_deltas = BTreeMap::new();
        female_deltas.insert("UpperArm.L".to_string(), [-0.06, 0.0, 0.0]);
        female_deltas.insert("Forearm.L".to_string(), [-0.02, 0.0, 0.0]);
        let mut morph_bone_deltas = BTreeMap::new();
        morph_bone_deltas.insert("female".to_string(), female_deltas);

        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Root".into()), rest_pos: [0.0, 1.30, 0.0] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Chest".into()), rest_pos: [0.19, 0.14, 0.0] },
                BoneDef { name: "Forearm.L".into(), parent: Some("UpperArm.L".into()), rest_pos: [0.27, 0.0, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("Forearm.L".into()), rest_pos: [0.26, 0.0, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas,
        };
        // Round-trip through GLB extras
        let parsed = SkeletonDef::from_glb_bytes(&def.to_glb_bytes()).expect("round-trip GLB");
        let base = CompiledSkeleton::from_def(&parsed).expect("compile base");
        let mut morphs = BTreeMap::new();
        morphs.insert("female".to_string(), 1.0);
        let morphed = base.with_morphs(&morphs);

        let ua_i = morphed.bone_index("UpperArm.L").unwrap();
        let fa_i = morphed.bone_index("Forearm.L").unwrap();
        let hd_i = morphed.bone_index("Hand.L").unwrap();
        assert!((morphed.rest_world_pos[ua_i][0] - 0.13).abs() < 1e-5);
        assert!((morphed.rest_world_pos[fa_i][0] - 0.38).abs() < 1e-5);
        assert!((morphed.rest_world_pos[hd_i][0] - 0.64).abs() < 1e-5);

        // Rest palette must be exact identity
        let (_, _, rest_pal) = morphed.pose_to_world_and_palette(&SkeletonPose::from_rest(&morphed));
        let id = mat4_identity();
        for i in 0..morphed.names.len() {
            for k in 0..16 {
                assert!((rest_pal[i][k] - id[k]).abs() < 1e-5);
            }
        }

        // Rotating Forearm.L 90 deg must leave a vertex at Forearm.L's morphed center fixed (0.0000m drift)
        let mut pose = SkeletonPose::from_rest(&morphed);
        pose.local_rot[fa_i] = quat_from_axis_angle([0.0, 1.0, 0.0], std::f32::consts::FRAC_PI_2);
        let (_, _, pal) = morphed.pose_to_world_and_palette(&pose);
        let p = morphed.rest_world_pos[fa_i];
        let m = pal[fa_i];
        let out = [
            m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
            m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
            m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
        ];
        assert!((out[0] - p[0]).abs() < 1e-5 && (out[1] - p[1]).abs() < 1e-5 && (out[2] - p[2]).abs() < 1e-5);
    }

    #[test]
    fn foot_ik_continuous_ramp_across_4mm_has_no_knee_pop() {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.96, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.09, -0.02, 0.0] },
                BoneDef { name: "Calf.L".into(), parent: Some("Thigh.L".into()), rest_pos: [0.0, -0.44, 0.0] },
                BoneDef { name: "Foot.L".into(), parent: Some("Calf.L".into()), rest_pos: [0.0, -0.42, 0.0] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.09, -0.02, 0.0] },
                BoneDef { name: "Calf.R".into(), parent: Some("Thigh.R".into()), rest_pos: [0.0, -0.44, 0.0] },
                BoneDef { name: "Foot.R".into(), parent: Some("Calf.R".into()), rest_pos: [0.0, -0.42, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        let skel = CompiledSkeleton::from_def(&def).unwrap();
        let tl_i = skel.bone_index("Thigh.L").unwrap();
        let cl_i = skel.bone_index("Calf.L").unwrap();
        let mut prev_knee = None::<[f32; 3]>;
        let mut max_step = 0.0f32;
        for step in 0..=24 {
            let gy = (step as f32) * 0.0005; // 0.0mm .. 12.0mm crossing 4.0mm
            let mut pose = SkeletonPose::from_rest(&skel);
            pose.local_rot[tl_i] = quat_from_axis_angle([1.0, 0.0, 0.0], -5.0_f32.to_radians());
            pose.local_rot[cl_i] = quat_from_axis_angle([1.0, 0.0, 0.0], 10.0_f32.to_radians());
            let mut pelv_y = 0.0f32;
            apply_foot_ik_locked(
                &skel,
                &mut pose,
                [gy, 0.0],
                [[0.0, 1.0, 0.0]; 2],
                [Some([0.09, 0.0]), Some([-0.09, 0.0])],
                [0.0, 0.0],
                &mut pelv_y,
                1.0 / 60.0,
            );
            let (wm, _, _) = skel.pose_to_world_and_palette(&pose);
            let knee = [wm[cl_i][12], wm[cl_i][13], wm[cl_i][14]];
            if let Some(pk) = prev_knee {
                let d = ((knee[0] - pk[0]).powi(2) + (knee[1] - pk[1]).powi(2) + (knee[2] - pk[2]).powi(2)).sqrt();
                max_step = max_step.max(d);
            }
            prev_knee = Some(knee);
        }
        // Exact 2-bone knee geometry at 10 deg bend moves ~0.5mm / tan(5 deg) = 5.7mm per 0.5mm rise;
        // assert smooth C1 motion (< 6.0mm) with zero 4mm deadband pop (which caused 25-35mm jumps).
        assert!(max_step < 0.006, "Knee popped across 4mm sweep: max_step={max_step}");
    }

    #[test]
    fn resolves_logical_sockets_and_legacy_bone_aliases() {
        let mut sockets = BTreeMap::new();
        for (sname, pbone, pos) in [
            ("head_mount", "Head", [0.0, 0.08, 0.0]),
            ("back_mount", "Chest", [0.0, 0.17, -0.125]),
            ("tail_mount", "Pelvis", [0.0, -0.03, -0.10]),
            ("pelvis_mount", "Pelvis", [0.0, -0.062, 0.082]),
            ("hip_sheath_l", "Pelvis", [0.15, -0.02, 0.02]),
            ("hip_sheath_r", "Pelvis", [-0.15, -0.02, 0.02]),
            ("left_shield", "Forearm.L", [0.12, 0.0, 0.0]),
            ("right_shield", "Forearm.R", [-0.12, 0.0, 0.0]),
            ("left_hand", "Hand.L", [0.075, 0.0, 0.02]),
            ("right_hand", "Hand.R", [-0.075, 0.0, 0.02]),
        ] {
            sockets.insert(
                sname.to_string(),
                BoneSocket {
                    name: sname.to_string(),
                    parent_bone: pbone.to_string(),
                    local_pos: pos,
                    local_euler_deg: [0.0, 0.0, 0.0],
                },
            );
        }
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.95, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.30, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.40, 0.0] },
                BoneDef { name: "Forearm.L".into(), parent: Some("Chest".into()), rest_pos: [0.45, 0.20, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("Forearm.L".into()), rest_pos: [0.25, 0.0, 0.0] },
                BoneDef { name: "Forearm.R".into(), parent: Some("Chest".into()), rest_pos: [-0.45, 0.20, 0.0] },
                BoneDef { name: "Hand.R".into(), parent: Some("Forearm.R".into()), rest_pos: [-0.25, 0.0, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets,
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        for sname in [
            "head_mount", "back_mount", "tail_mount", "pelvis_mount",
            "hip_sheath_l", "hip_sheath_r", "left_shield", "right_shield",
            "left_hand", "right_hand",
            "WeaponHand.L", "WeaponHand.R", "EquipNode.L", "EquipNode.R", "ShieldNode.L",
        ] {
            assert!(skel.rest_socket_world_matrix(sname).is_some(), "missing socket {sname}");
        }
        assert_eq!(
            skel.rest_socket_world_matrix("WeaponHand.L").unwrap(),
            skel.rest_socket_world_matrix("left_hand").unwrap()
        );
        assert_eq!(
            skel.rest_socket_world_matrix("BackMount").unwrap(),
            skel.rest_socket_world_matrix("back_mount").unwrap()
        );
    }

    #[test]
    fn blend_clip_tracks_filtered_isolates_left_arm_and_upper_body() {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Pelvis".into(), parent: None, rest_pos: [0.0, 0.90, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.1, 0.0, 0.0] },
                BoneDef { name: "Toe.L".into(), parent: Some("Thigh.L".into()), rest_pos: [0.0, -0.8, 0.1] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.4, 0.0] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Chest".into()), rest_pos: [0.2, 0.1, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("UpperArm.L".into()), rest_pos: [0.4, 0.0, 0.0] },
                BoneDef { name: "UpperArm.R".into(), parent: Some("Chest".into()), rest_pos: [-0.2, 0.1, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        let skel = CompiledSkeleton::from_def(&def).unwrap();
        let q_rot = quat_from_axis_angle([0.0, 0.0, 1.0], 0.8);
        let kf = vec![BoneKeyframe {
            time_s: 0.0,
            rot_deg: [0.0; 3],
            rot_quat: Some(q_rot),
            pos_offset: [0.0; 3],
        }];
        let mut tracks = BTreeMap::new();
        for b in ["Pelvis", "Thigh.L", "Toe.L", "Chest", "UpperArm.L", "Hand.L", "UpperArm.R"] {
            tracks.insert(b.to_string(), kf.clone());
        }
        let clip = AnimationClip {
            schema_version: 1,
            name: "test_full".into(),
            duration_s: 1.0,
            looping: false,
            tracks,
        };

        let assert_q = |a: Quat, b: Quat, label: &str| {
            for k in 0..4 {
                assert!((a[k] - b[k]).abs() < 1e-5, "{label}[{k}]: {:?} != {:?}", a, b);
            }
        };

        let mut left_arm_pose = SkeletonPose::from_rest(&skel);
        left_arm_pose.blend_clip_tracks_filtered(&skel, &clip, 0.0, 1.0, is_left_arm_bone);
        assert_eq!(left_arm_pose.local_rot[skel.bone_index("Pelvis").unwrap()], quat_identity());
        assert_eq!(left_arm_pose.local_rot[skel.bone_index("Thigh.L").unwrap()], quat_identity());
        assert_eq!(left_arm_pose.local_rot[skel.bone_index("Toe.L").unwrap()], quat_identity());
        assert_eq!(left_arm_pose.local_rot[skel.bone_index("Chest").unwrap()], quat_identity());
        assert_eq!(left_arm_pose.local_rot[skel.bone_index("UpperArm.R").unwrap()], quat_identity());
        assert_q(left_arm_pose.local_rot[skel.bone_index("UpperArm.L").unwrap()], q_rot, "UpperArm.L");
        assert_q(left_arm_pose.local_rot[skel.bone_index("Hand.L").unwrap()], q_rot, "Hand.L");

        let mut upper_pose = SkeletonPose::from_rest(&skel);
        upper_pose.blend_clip_tracks_filtered(&skel, &clip, 0.0, 1.0, is_upper_body_bone);
        assert_eq!(upper_pose.local_rot[skel.bone_index("Pelvis").unwrap()], quat_identity());
        assert_eq!(upper_pose.local_rot[skel.bone_index("Thigh.L").unwrap()], quat_identity());
        assert_eq!(upper_pose.local_rot[skel.bone_index("Toe.L").unwrap()], quat_identity());
        assert_q(upper_pose.local_rot[skel.bone_index("Chest").unwrap()], q_rot, "Chest");
        assert_q(upper_pose.local_rot[skel.bone_index("UpperArm.R").unwrap()], q_rot, "UpperArm.R");
        assert_q(upper_pose.local_rot[skel.bone_index("UpperArm.L").unwrap()], q_rot, "UpperArm.L");
    }

    #[test]
    fn trigger_action_chained_holds_end_and_skips_fade_in() {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Pelvis".into(), parent: None, rest_pos: [0.0, 0.90, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.4, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        let skel = CompiledSkeleton::from_def(&def).unwrap();
        let q_a = quat_from_axis_angle([0.0, 0.0, 1.0], 0.7);
        let q_b = quat_from_axis_angle([0.0, 0.0, 1.0], 1.1);
        let mut tracks = BTreeMap::new();
        tracks.insert(
            "Chest".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [0.0; 3], rot_quat: Some(q_a), pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 0.4, rot_deg: [0.0; 3], rot_quat: Some(q_b), pos_offset: [0.0; 3] },
            ],
        );
        let mut clips = BTreeMap::new();
        clips.insert(
            "combo_clip".to_string(),
            AnimationClip {
                schema_version: 1,
                name: "combo_clip".into(),
                duration_s: 0.4,
                looping: false,
                tracks,
            },
        );
        let chest_i = skel.bone_index("Chest").unwrap();
        let mut ap = AnimGraphPlayer::default();
        ap.set_base_clip("missing_idle");
        ap.trigger_action_chained("combo_clip", true, true, true);

        let pose_start = ap.step_and_evaluate(&skel, &clips, 0.0);
        for k in 0..4 {
            assert!((pose_start.local_rot[chest_i][k] - q_a[k]).abs() < 1e-4);
        }

        let pose_end = ap.step_and_evaluate(&skel, &clips, 0.5);
        assert!(ap.is_action_active(), "hold_end must keep action active past clip duration");
        let hold_t = (0.4 - 0.01_f32).max(0.0);
        let held_ref = skel.sample_clip_pose(clips.get("combo_clip"), hold_t);
        for k in 0..4 {
            assert!((pose_end.local_rot[chest_i][k] - held_ref.local_rot[chest_i][k]).abs() < 1e-4);
        }
    }

    #[test]
    fn overlay_speed_loop_and_aim_pitch_work() {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Pelvis".into(), parent: None, rest_pos: [0.0, 0.90, 0.0] },
                BoneDef { name: "Spine1".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.20, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine1".into()), rest_pos: [0.0, 0.20, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.20, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        let skel = CompiledSkeleton::from_def(&def).unwrap();
        let q0 = [0.0, 0.0, 0.0, 1.0];
        let q1 = quat_from_axis_angle([0.0, 1.0, 0.0], 0.8);
        let mut tracks = BTreeMap::new();
        tracks.insert(
            "Chest".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [0.0; 3], rot_quat: Some(q0), pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 0.5, rot_deg: [0.0; 3], rot_quat: Some(q1), pos_offset: [0.0; 3] },
            ],
        );
        let mut clips = BTreeMap::new();
        clips.insert(
            "hold_loop".into(),
            AnimationClip {
                schema_version: 1,
                name: "hold_loop".into(),
                duration_s: 0.5,
                looping: true,
                tracks,
            },
        );
        let mut ap = AnimGraphPlayer::default();
        ap.set_base_clip("missing");
        ap.trigger_overlay_loop("hold_loop", true, true);
        ap.set_overlay_speed(2.0);
        assert!(!ap.is_action_active(), "looping overlay is not a one-shot action");
        let _ = ap.step_and_evaluate(&skel, &clips, 0.15);
        assert!((ap.overlay_time - 0.30).abs() < 1e-4, "overlay_speed=2.0 must advance 0.30s in 0.15s dt");

        let mut pose = ap.step_and_evaluate(&skel, &clips, 0.0);
        let spine_i = skel.bone_index("Spine1").unwrap();
        let before = pose.local_rot[spine_i];
        pose.apply_aim_pitch(&skel, 0.4, 1.0);
        assert_ne!(pose.local_rot[spine_i], before, "aim pitch must rotate Spine1");

        // Sideways archery stance (Spine1 turned +90 deg around Y, Head counter-rotated -90 deg
        // to keep facing actor +Z) must pitch actor +Z upward (+Y) and yaw toward +X left.
        let chest_i = skel.bone_index("Chest").unwrap();
        let head_i = skel.bone_index("Head").unwrap();
        let bone_world_rot = |pose: &SkeletonPose, target: usize| -> Quat {
            let mut chain = [0usize; 8];
            let mut n = 0usize;
            let mut cur = Some(target);
            while let Some(bi) = cur {
                chain[n] = bi;
                n += 1;
                cur = skel.parent_indices[bi];
            }
            let mut q = quat_identity();
            for k in (0..n).rev() {
                q = quat_normalize(quat_mul(q, pose.local_rot[chain[k]]));
            }
            q
        };
        let mut p_pitch = SkeletonPose::from_rest(&skel);
        p_pitch.local_rot[spine_i] = quat_from_axis_angle([0.0, 1.0, 0.0], std::f32::consts::FRAC_PI_2);
        p_pitch.local_rot[head_i] = quat_from_axis_angle([0.0, 1.0, 0.0], -std::f32::consts::FRAC_PI_2);
        p_pitch.apply_aim_yaw_pitch(&skel, 0.0, 0.5, 1.0);
        // Sideways archery stance (Spine1 turned +90 deg around Y -> Chest local -X faces actor +Z;
        // Head counter-rotated -90 deg -> Head local +Z faces actor +Z) must pitch both Chest's
        // actor +Z axis (-X local) and Head's actor +Z axis (+Z local) upward (+Y) without roll.
        let chest_aim = quat_rotate_vec3(bone_world_rot(&p_pitch, chest_i), [-1.0, 0.0, 0.0]);
        let head_aim = quat_rotate_vec3(bone_world_rot(&p_pitch, head_i), [0.0, 0.0, 1.0]);
        assert!(chest_aim[1] > 0.34, "sideways bow torso pitch must lift actor +Z upward, got {:?}", chest_aim);
        assert!(head_aim[1] > 0.44, "sideways bow head pitch must lift +Z upward, got {:?}", head_aim);

        let mut p_yaw = SkeletonPose::from_rest(&skel);
        p_yaw.apply_aim_yaw_pitch(&skel, 0.5, 0.0, 1.0);
        let fwd_yaw = quat_rotate_vec3(bone_world_rot(&p_yaw, head_i), [0.0, 0.0, 1.0]);
        assert!(fwd_yaw[0] > 0.40, "positive yaw must turn head +Z toward +X left, got {:?}", fwd_yaw);
    }

    #[test]
    fn upper_body_overlay_compensates_pelvis_yaw_during_locomotion() {
        let def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Pelvis".into(), parent: None, rest_pos: [0.0, 0.90, 0.0] },
                BoneDef { name: "Spine1".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.20, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine1".into()), rest_pos: [0.0, 0.20, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        let skel = CompiledSkeleton::from_def(&def).unwrap();
        let q_id = [0.0, 0.0, 0.0, 1.0];
        let q_pelv = quat_from_axis_angle([0.0, 1.0, 0.0], -0.70);
        let q_sp = quat_from_axis_angle([0.0, 1.0, 0.0], 0.70);

        let mut base_tracks = BTreeMap::new();
        base_tracks.insert(
            "Pelvis".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [0.0; 3], rot_quat: Some(q_id), pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 1.0, rot_deg: [0.0; 3], rot_quat: Some(q_id), pos_offset: [0.0; 3] },
            ],
        );
        let mut ov_tracks = BTreeMap::new();
        ov_tracks.insert(
            "Pelvis".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [0.0; 3], rot_quat: Some(q_pelv), pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 1.0, rot_deg: [0.0; 3], rot_quat: Some(q_pelv), pos_offset: [0.0; 3] },
            ],
        );
        ov_tracks.insert(
            "Spine1".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [0.0; 3], rot_quat: Some(q_sp), pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 1.0, rot_deg: [0.0; 3], rot_quat: Some(q_sp), pos_offset: [0.0; 3] },
            ],
        );
        ov_tracks.insert(
            "Chest".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [0.0; 3], rot_quat: Some(q_id), pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 1.0, rot_deg: [0.0; 3], rot_quat: Some(q_id), pos_offset: [0.0; 3] },
            ],
        );
        let mut clips = BTreeMap::new();
        clips.insert("loco".into(), AnimationClip { schema_version: 1, name: "loco".into(), duration_s: 1.0, looping: true, tracks: base_tracks });
        clips.insert("atk".into(), AnimationClip { schema_version: 1, name: "atk".into(), duration_s: 1.0, looping: false, tracks: ov_tracks });

        let mut ap = AnimGraphPlayer::default();
        ap.set_base_clip("loco");
        ap.trigger_action_chained("atk", false, false, true);
        let pose = ap.step_and_evaluate(&skel, &clips, 0.25);

        let pelv_i = skel.bone_index("Pelvis").unwrap();
        let sp_i = skel.bone_index("Spine1").unwrap();
        let chest_i = skel.bone_index("Chest").unwrap();
        let q_chest_w = quat_normalize(quat_mul(
            quat_normalize(quat_mul(pose.local_rot[pelv_i], pose.local_rot[sp_i])),
            pose.local_rot[chest_i],
        ));
        let chest_fwd = quat_rotate_vec3(q_chest_w, [0.0, 0.0, 1.0]);
        assert!(chest_fwd[2] > 0.99 && chest_fwd[0].abs() < 0.05, "upper-body overlay must keep Chest straight forward, got {:?}", chest_fwd);
    }
}
