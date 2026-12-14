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
}

#[derive(Debug, Clone)]
pub struct CompiledSkeleton {
    pub names: Vec<String>,
    pub parent_indices: Vec<Option<usize>>,
    pub rest_local_pos: Vec<[f32; 3]>,
    pub rest_world_pos: Vec<[f32; 3]>,
    pub name_to_idx: BTreeMap<String, usize>,
    pub retarget_aliases: BTreeMap<String, String>,
    pub sockets: BTreeMap<String, BoneSocket>,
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
        let local_rot = [quat_identity(); MAX_BONES];
        for (i, p) in skel.rest_local_pos.iter().enumerate() {
            local_pos[i] = *p;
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
        let mut nodes: Vec<AnimGltfNode> = self.bones.iter().map(|b| AnimGltfNode {
            name: Some(b.name.clone()),
            children: Vec::new(),
            translation: Some(b.rest_pos),
        }).collect();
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
        let doc = AnimGltfDoc {
            asset: AnimGltfAsset { version: "2.0".to_string(), generator: Some("oasis-core-skel".to_string()) },
            scene: Some(0),
            scenes: vec![AnimGltfScene { nodes: roots }],
            nodes,
            skins: vec![AnimGltfSkin { name: Some("OasisHumanoid".to_string()), joints }],
            animations: Vec::new(),
            buffers: Vec::new(),
            buffer_views: Vec::new(),
            accessors: Vec::new(),
            extras: if self.retarget_aliases.is_empty() && self.sockets.is_empty() {
                None
            } else {
                Some(AnimGltfDocExtras {
                    retarget_aliases: self.retarget_aliases.clone(),
                    sockets: self.sockets.clone(),
                })
            },
        };
        let mut json_bytes = serde_json::to_vec(&doc).unwrap_or_default();
        while json_bytes.len() % 4 != 0 { json_bytes.push(0x20); }
        let total_len = 12 + 8 + json_bytes.len();
        let mut out = Vec::with_capacity(total_len);
        out.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        out.extend_from_slice(&GLB_VERSION.to_le_bytes());
        out.extend_from_slice(&(total_len as u32).to_le_bytes());
        out.extend_from_slice(&(json_bytes.len() as u32).to_le_bytes());
        out.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        out.extend_from_slice(&json_bytes);
        out
    }

    pub fn from_glb_bytes(bytes: &[u8]) -> Result<Self, String> {
        if bytes.len() < 20 { return Err("Skeleton GLB too short".to_string()); }
        let magic = u32::from_le_bytes(bytes[0..4].try_into().unwrap());
        if magic != GLB_MAGIC { return Err("Invalid Skeleton GLB magic".to_string()); }
        let mut pos = 12usize;
        let mut json_slice = None;
        while pos + 8 <= bytes.len() {
            let chunk_len = u32::from_le_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
            let chunk_type = u32::from_le_bytes(bytes[pos + 4..pos + 8].try_into().unwrap());
            pos += 8;
            if pos + chunk_len > bytes.len() { return Err("Skeleton GLB chunk OOB".to_string()); }
            if chunk_type == CHUNK_JSON { json_slice = Some(&bytes[pos..pos + chunk_len]); break; }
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
        let mut bones = Vec::with_capacity(joint_indices.len());
        for &ni in &joint_indices {
            let Some(node) = doc.nodes.get(ni) else { continue; };
            let Some(name) = node.name.clone().filter(|n| !n.is_empty()) else { continue; };
            let parent = parent_of.get(&ni).and_then(|&pi| doc.nodes.get(pi)).and_then(|pn| pn.name.clone()).filter(|n| !n.is_empty());
            let rest_pos = node.translation.unwrap_or([0.0, 0.0, 0.0]);
            bones.push(BoneDef { name, parent, rest_pos });
        }
        let (retarget_aliases, sockets) = match doc.extras {
            Some(e) => (e.retarget_aliases, e.sockets),
            None => (BTreeMap::new(), BTreeMap::new()),
        };
        Ok(Self { schema_version: 1, bones, retarget_aliases, sockets })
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
        let mut rest_world_pos = vec![[0.0f32; 3]; def.bones.len()];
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
            let wp = match p_idx {
                Some(pi) => [
                    rest_world_pos[pi][0] + b.rest_pos[0],
                    rest_world_pos[pi][1] + b.rest_pos[1],
                    rest_world_pos[pi][2] + b.rest_pos[2],
                ],
                None => b.rest_pos,
            };
            names.push(b.name.clone());
            parent_indices.push(p_idx);
            rest_local_pos.push(b.rest_pos);
            rest_world_pos[i] = wp;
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

        Ok(Self {
            names,
            parent_indices,
            rest_local_pos,
            rest_world_pos,
            name_to_idx,
            retarget_aliases: def.retarget_aliases.clone(),
            sockets,
        })
    }

    pub fn bone_index(&self, name: &str) -> Option<usize> {
        self.resolve_bone_name(name)
            .and_then(|canonical| self.name_to_idx.get(canonical).copied())
    }

    pub fn socket_world_matrix(
        &self,
        world_mats: &[Mat4; MAX_BONES],
        socket_name: &str,
    ) -> Option<Mat4> {
        let sock = self.sockets.get(socket_name)?;
        let bi = self.bone_index(&sock.parent_bone)?;
        let local_m = mat4_from_quat_pos(
            quat_from_euler_xyz_deg(sock.local_euler_deg),
            sock.local_pos,
        );
        Some(mat4_mul(&world_mats[bi], &local_m))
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
            &["cloth_front_l_1", "ClothFront.L.1"],
            &["cloth_front_l_2", "ClothFront.L.2"],
            &["cloth_front_l_3", "ClothFront.L.3"],
            &["cloth_front_r_1", "ClothFront.R.1"],
            &["cloth_front_r_2", "ClothFront.R.2"],
            &["cloth_front_r_3", "ClothFront.R.3"],
            &["cloth_back_l_1", "ClothBack.L.1"],
            &["cloth_back_l_2", "ClothBack.L.2"],
            &["cloth_back_l_3", "ClothBack.L.3"],
            &["cloth_back_r_1", "ClothBack.R.1"],
            &["cloth_back_r_2", "ClothBack.R.2"],
            &["cloth_back_r_3", "ClothBack.R.3"],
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
            let rw = self.rest_world_pos[i];
            let inv_bind = mat4_translation([-rw[0], -rw[1], -rw[2]]);
            palette[i] = mat4_mul(&world_m, &inv_bind);
        }
        (world_mats, world_rots, palette)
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
}

#[derive(Serialize, Deserialize)]
struct AnimGltfSkin {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    joints: Vec<usize>,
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
        let mut nodes: Vec<AnimGltfNode> = (0..skel.names.len()).map(|i| AnimGltfNode { name: Some(skel.names[i].clone()), children: Vec::new(), translation: Some(skel.rest_local_pos[i]) }).collect();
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
            skins: vec![AnimGltfSkin { name: Some("OasisHumanoid".to_string()), joints }],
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
    pub overlay_full_body: bool,
    pub overlay_hold_end: bool,
    pub recovery_pose: Option<(SkeletonPose, f32, f32)>,
    pub hit_stop_s: f32,
    pub pelvis_ik_y: f32,
    pub foot_lock_world_xz: [Option<[f32; 2]>; 2],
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
            overlay_full_body: false,
            overlay_hold_end: false,
            recovery_pose: None,
            hit_stop_s: 0.0,
            pelvis_ik_y: 0.0,
            foot_lock_world_xz: [None, None],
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
            self.overlay_full_body = false;
        }
    }

    pub fn trigger_action(&mut self, clip_name: &str, full_body: bool) {
        self.overlay_clip = Some(clip_name.to_string());
        self.overlay_time = 0.0;
        self.overlay_loop = false;
        self.overlay_weight = 1.0;
        self.overlay_full_body = full_body;
        self.overlay_hold_end = false;
    }

    pub fn trigger_action_hold_end(&mut self, clip_name: &str, full_body: bool) {
        self.trigger_action(clip_name, full_body);
        self.overlay_hold_end = true;
    }

    pub fn is_action_active(&self) -> bool {
        self.overlay_clip.is_some() && !self.overlay_loop
    }

    pub fn clear_overlay(&mut self) {
        self.overlay_clip = None;
        self.overlay_weight = 0.0;
        self.overlay_full_body = false;
        self.overlay_hold_end = false;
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
                self.overlay_time += dt;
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
                    let fade_in = quintic_smooth((self.overlay_time / 0.09).clamp(0.0, 1.0));
                    let fade_out = if !self.overlay_loop && !self.overlay_hold_end {
                        quintic_smooth(((ov_clip.duration_s - self.overlay_time) / 0.16).clamp(0.0, 1.0))
                    } else {
                        1.0
                    };
                    let w = (self.overlay_weight * fade_in * fade_out).clamp(0.0, 1.0);
                    if self.overlay_full_body {
                        pose = pose.blend(&ov_pose, w, skel.names.len());
                    } else {
                        // Partial-body overlay: ONLY blend bones explicitly keyed in `ov_clip.tracks`
                        // so a Right-Hand attack never flails or T-poses the Left Arm (and vice versa).
                        for bname in ov_clip.tracks.keys() {
                            let lb = bname.to_ascii_lowercase();
                            if matches!(lb.as_str(), "pelvis" | "root" | "hips")
                                || lb.starts_with("thigh")
                                || lb.starts_with("calf")
                                || lb.starts_with("foot")
                                || lb.starts_with("ball")
                                || lb.starts_with("glute")
                                || lb.starts_with("scrotum")
                                || lb.starts_with("anatomy")
                                || lb.starts_with("cloth")
                            {
                                continue;
                            }
                            if let Some(bi) = skel.bone_index(bname) {
                                pose.local_rot[bi] =
                                    quat_slerp(pose.local_rot[bi], ov_pose.local_rot[bi], w);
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

        let ankle_clearance = 0.075f32;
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
        if xz_err >= 0.002 || (desired_y - p_foot[1]).abs() >= 0.003 {
            let target = [desired_x, desired_y, desired_z];
            let v_hk = [p_knee[0] - p_hip[0], p_knee[1] - p_hip[1], p_knee[2] - p_hip[2]];
            let v_kf = [p_foot[0] - p_knee[0], p_foot[1] - p_knee[1], p_foot[2] - p_knee[2]];
            let l1 = (v_hk[0] * v_hk[0] + v_hk[1] * v_hk[1] + v_hk[2] * v_hk[2]).sqrt().max(0.1);
            let l2 = (v_kf[0] * v_kf[0] + v_kf[1] * v_kf[1] + v_kf[2] * v_kf[2]).sqrt().max(0.1);

            let to_t = [target[0] - p_hip[0], target[1] - p_hip[1], target[2] - p_hip[2]];
            let dist = (to_t[0] * to_t[0] + to_t[1] * to_t[1] + to_t[2] * to_t[2])
                .sqrt()
                .clamp(0.08, (l1 + l2) * 0.996);
            let u_dir = [to_t[0] / dist, to_t[1] / dist, to_t[2] / dist];

            // Law of cosines for exact hip-to-knee segment placement along forward knee pole
            let cos_hip = ((l1 * l1 + dist * dist - l2 * l2) / (2.0 * l1 * dist)).clamp(-0.995, 0.995);
            let sin_hip = (1.0 - cos_hip * cos_hip).max(0.0).sqrt();

            // Project existing knee offset + actor +Z bias perpendicular to u_dir to preserve natural knee pole
            let pole_raw = [v_hk[0], v_hk[1], v_hk[2] + 0.12];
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
            let new_th_world = quat_normalize(quat_mul(dq_th, world_rots[th_i]));
            let parent_th = skel.parent_indices[th_i]
                .map(|pi| world_rots[pi])
                .unwrap_or_else(quat_identity);
            pose.local_rot[th_i] = quat_normalize(quat_mul(quat_conj(parent_th), new_th_world));

            let dq_cf = quat_between_vectors(v_kf, new_kf);
            new_cf_world = quat_normalize(quat_mul(dq_cf, world_rots[cf_i]));
            pose.local_rot[cf_i] = quat_normalize(quat_mul(quat_conj(new_th_world), new_cf_world));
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

        if weights.reach_weight > 0.01 {
            self.apply_reach_pose(skel, weights.reach_dir, weights.reach_weight);
        }
    }

    pub fn apply_reach_pose(&mut self, skel: &CompiledSkeleton, dir: [f32; 3], weight: f32) {
        let w = weight.clamp(0.0, 1.0);
        if w <= 1e-4 {
            return;
        }
        let len = (dir[0] * dir[0] + dir[1] * dir[1] + dir[2] * dir[2]).sqrt();
        let d = if len > 1e-4 {
            [dir[0] / len, dir[1] / len, dir[2] / len]
        } else {
            [0.0, 0.2, 1.0]
        };
        let reach_pitch = (-0.55 * d[2] - 0.35 * d[1]) * w;
        let reach_yaw = (0.35 * d[0]) * w;
        for (bname, is_left) in [("UpperArm.L", true), ("UpperArm.R", false)] {
            if let Some(bi) = skel.bone_index(bname) {
                let ad = skel.arm_down_offset(is_left);
                let q_raw = quat_mul(
                    quat_from_axis_angle([1.0, 0.0, 0.0], reach_pitch),
                    quat_from_axis_angle([0.0, 1.0, 0.0], reach_yaw),
                );
                let q = quat_normalize(quat_mul(quat_conj(ad), quat_mul(q_raw, ad)));
                self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
            }
        }
        for (bname, is_left) in [("Forearm.L", true), ("Forearm.R", false)] {
            if let Some(bi) = skel.bone_index(bname) {
                let ad = skel.arm_down_offset(is_left);
                let q_raw = quat_from_axis_angle([1.0, 0.0, 0.0], -0.35 * w);
                let q = quat_normalize(quat_mul(quat_conj(ad), quat_mul(q_raw, ad)));
                self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
            }
        }
    }

    /// Coils the torso into a side-on archer stance, twists the spine & neck to track
    /// `(yaw_rad, pitch_rad)` relative to the lower body, extends the Left bow arm straight
    /// along the crosshair ray, and solves two-bone IK on the Right draw arm so the arrow
    /// line `(Hand.L - Hand.R)` stays locked onto the camera crosshair.
    pub fn apply_archer_draw_pose(
        &mut self,
        skel: &CompiledSkeleton,
        weight: f32,
        draw_pull_01: f32,
        yaw_rad: f32,
        pitch_rad: f32,
    ) {
        let w = weight.clamp(0.0, 1.0);
        if w <= 1e-4 {
            return;
        }
        let pull = draw_pull_01.clamp(0.0, 1.0);
        let y = yaw_rad.clamp(-1.35, 1.35);
        let p = pitch_rad.clamp(-0.85, 0.85);
        let (sy, cy) = y.sin_cos();
        let (sp, cp) = p.sin_cos();
        let target_dir = [sy * cp, sp, cy * cp];

        // 1. Side-on archer ribcage coil (-0.64 rad around Y) + 100% of residual crosshair yaw & pitch
        let spine_yaw = -0.64 + y;
        let spine_pitch = -0.46 * p;
        for (bname, share) in [("Spine0", 0.25f32), ("Spine1", 0.35), ("Chest", 0.40)] {
            if let Some(bi) = skel.bone_index(bname) {
                let q_target = quat_mul(
                    quat_from_axis_angle([0.0, 1.0, 0.0], spine_yaw * share),
                    quat_from_axis_angle([1.0, 0.0, 0.0], spine_pitch * share),
                );
                self.local_rot[bi] = quat_slerp(self.local_rot[bi], q_target, w);
            }
        }

        // 2. Counter-rotate Neck & Head so eyes sight straight down the arrow toward target_dir
        for (bname, share) in [("Neck", 0.36f32), ("Head", 0.64)] {
            if let Some(bi) = skel.bone_index(bname) {
                let q_target = quat_mul(
                    quat_from_axis_angle([0.0, 1.0, 0.0], 0.64 * share),
                    quat_from_axis_angle([1.0, 0.0, 0.0], -0.46 * p * share),
                );
                self.local_rot[bi] = quat_slerp(self.local_rot[bi], q_target, w);
            }
        }

        if let Some(cl_l) = skel.bone_index("Clavicle.L") {
            let q_cl = quat_from_axis_angle([0.0, 1.0, 0.0], -0.14);
            self.local_rot[cl_l] = quat_slerp(self.local_rot[cl_l], q_cl, w);
        }
        if let Some(cl_r) = skel.bone_index("Clavicle.R") {
            let q_cr = quat_from_axis_angle([0.0, 1.0, 0.0], 0.18);
            self.local_rot[cl_r] = quat_slerp(self.local_rot[cl_r], q_cr, w);
        }

        // 3. Left Bow Arm: align UpperArm.L rest axis directly with actor-space target_dir
        let (_, wr1, _) = skel.pose_to_world_and_palette(self);
        let ua_l_rest = skel.limb_rest_dir("UpperArm.L", "Forearm.L", [0.0, -1.0, 0.0]);
        if let Some(ua_l) = skel.bone_index("UpperArm.L") {
            let parent_q = skel
                .parent_indices[ua_l]
                .map(|pi| wr1[pi])
                .unwrap_or_else(quat_identity);
            let q_world = quat_between_vectors(ua_l_rest, target_dir);
            let q_local = quat_normalize(quat_mul(quat_conj(parent_q), q_world));
            self.local_rot[ua_l] = quat_slerp(self.local_rot[ua_l], q_local, w);
        }
        if let Some(fa_l) = skel.bone_index("Forearm.L") {
            let q_flex = quat_from_axis_angle([0.0, 0.0, 1.0], -0.05);
            self.local_rot[fa_l] = quat_slerp(self.local_rot[fa_l], q_flex, w);
        }
        if let Some(hd_l) = skel.bone_index("Hand.L") {
            self.local_rot[hd_l] = quat_slerp(self.local_rot[hd_l], quat_identity(), w);
        }

        // 4. Right Draw Arm: analytical two-bone IK anchoring Hand.R straight behind Hand.L along -target_dir
        let (wm2, wr2, _) = skel.pose_to_world_and_palette(self);
        if let (Some(hl_i), Some(ua_r), Some(fa_r), Some(hd_r)) = (
            skel.bone_index("Hand.L"),
            skel.bone_index("UpperArm.R"),
            skel.bone_index("Forearm.R"),
            skel.bone_index("Hand.R"),
        ) {
            let p_bow = [wm2[hl_i][12], wm2[hl_i][13], wm2[hl_i][14]];
            let p_sh = [wm2[ua_r][12], wm2[ua_r][13], wm2[ua_r][14]];
            let p_el = [wm2[fa_r][12], wm2[fa_r][13], wm2[fa_r][14]];
            let p_wr = [wm2[hd_r][12], wm2[hd_r][13], wm2[hd_r][14]];

            let l1 = ((p_el[0] - p_sh[0]).powi(2)
                + (p_el[1] - p_sh[1]).powi(2)
                + (p_el[2] - p_sh[2]).powi(2))
            .sqrt()
            .max(0.12);
            let l2 = ((p_wr[0] - p_el[0]).powi(2)
                + (p_wr[1] - p_el[1]).powi(2)
                + (p_wr[2] - p_el[2]).powi(2))
            .sqrt()
            .max(0.12);

            let pull_dist = 0.14 + 0.30 * pull;
            let p_string = [
                p_bow[0] - target_dir[0] * pull_dist,
                p_bow[1] - target_dir[1] * pull_dist,
                p_bow[2] - target_dir[2] * pull_dist,
            ];
            let to_s = [
                p_string[0] - p_sh[0],
                p_string[1] - p_sh[1],
                p_string[2] - p_sh[2],
            ];
            let raw_d = (to_s[0] * to_s[0] + to_s[1] * to_s[1] + to_s[2] * to_s[2]).sqrt();
            let dist = raw_d.clamp(0.08, (l1 + l2) * 0.985);
            let u_dir = if raw_d > 1e-4 {
                [to_s[0] / raw_d, to_s[1] / raw_d, to_s[2] / raw_d]
            } else {
                [0.0, 0.0, -1.0]
            };

            let cos_sh = ((l1 * l1 + dist * dist - l2 * l2) / (2.0 * l1 * dist)).clamp(-0.995, 0.995);
            let sin_sh = (1.0 - cos_sh * cos_sh).max(0.0).sqrt();

            // High-archer-elbow pole vector pointing outward-right, slightly up, and behind the shoulder
            let right_h = [-cy, 0.0, sy];
            let pole_raw = [
                right_h[0] * 0.65 - target_dir[0] * 0.60,
                0.38,
                right_h[2] * 0.65 - target_dir[2] * 0.60,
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
                perp = [0.0, 1.0, 0.0];
            }

            let new_el = [
                p_sh[0] + (u_dir[0] * cos_sh + perp[0] * sin_sh) * l1,
                p_sh[1] + (u_dir[1] * cos_sh + perp[1] * sin_sh) * l1,
                p_sh[2] + (u_dir[2] * cos_sh + perp[2] * sin_sh) * l1,
            ];
            let clamped_string = [
                p_sh[0] + u_dir[0] * dist,
                p_sh[1] + u_dir[1] * dist,
                p_sh[2] + u_dir[2] * dist,
            ];

            let dir_ua = [new_el[0] - p_sh[0], new_el[1] - p_sh[1], new_el[2] - p_sh[2]];
            let dir_fa = [
                clamped_string[0] - new_el[0],
                clamped_string[1] - new_el[1],
                clamped_string[2] - new_el[2],
            ];

            let ua_r_rest = skel.limb_rest_dir("UpperArm.R", "Forearm.R", [0.0, -1.0, 0.0]);
            let fa_r_rest = skel.limb_rest_dir("Forearm.R", "Hand.R", [0.0, -1.0, 0.0]);
            let parent_ua_q = skel
                .parent_indices[ua_r]
                .map(|pi| wr2[pi])
                .unwrap_or_else(quat_identity);
            let q_ua_world = quat_between_vectors(ua_r_rest, dir_ua);
            let q_ua_local = quat_normalize(quat_mul(quat_conj(parent_ua_q), q_ua_world));
            self.local_rot[ua_r] = quat_slerp(self.local_rot[ua_r], q_ua_local, w);

            let ua_world_blended = quat_normalize(quat_mul(parent_ua_q, self.local_rot[ua_r]));
            let q_fa_world = quat_between_vectors(fa_r_rest, dir_fa);
            let q_fa_local = quat_normalize(quat_mul(quat_conj(ua_world_blended), q_fa_world));
            self.local_rot[fa_r] = quat_slerp(self.local_rot[fa_r], q_fa_local, w);
            self.local_rot[hd_r] = quat_slerp(self.local_rot[hd_r], quat_identity(), w);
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
            if let Some(bi) = skel.bone_index(bname) {
                if let Some((q, _)) = clip.sample_bone_quat(bname, t) {
                    self.local_rot[bi] = quat_slerp(self.local_rot[bi], q, w);
                }
            }
        }
    }

    /// Builds a dedicated upper-body spellcasting clip (`"spell_cast_rh"` / `"spell_cast_lh"`):
    /// gathers arcane energy beside the chest, thrusts the palm forward to release Force Pulse,
    /// and recovers smoothly while leaving the opposite hand untouched.
    pub fn build_spell_cast_clip(right_hand: bool) -> AnimationClip {
        let side = if right_hand { "R" } else { "L" };
        let sign = if right_hand { -1.0f32 } else { 1.0f32 };
        let mut tracks: BTreeMap<String, Vec<BoneKeyframe>> = BTreeMap::new();
        let kf = |time_s: f32, rot_deg: [f32; 3]| BoneKeyframe {
            time_s,
            rot_deg,
            rot_quat: None,
            pos_offset: [0.0; 3],
        };
        tracks.insert(
            "Chest".to_string(),
            vec![
                kf(0.0, [0.0, 0.0, 0.0]),
                kf(0.14, [-4.0, -10.0 * sign, 0.0]),
                kf(0.28, [8.0, 14.0 * sign, 0.0]),
                kf(0.48, [0.0, 0.0, 0.0]),
            ],
        );
        tracks.insert(
            format!("Clavicle.{side}"),
            vec![
                kf(0.0, [-6.0, 0.0, 4.0 * sign]),
                kf(0.14, [-12.0, -8.0 * sign, 8.0 * sign]),
                kf(0.28, [-18.0, 10.0 * sign, 4.0 * sign]),
                kf(0.48, [-6.0, 0.0, 4.0 * sign]),
            ],
        );
        tracks.insert(
            format!("UpperArm.{side}"),
            vec![
                kf(0.0, [-20.0, -8.0 * sign, 7.0 * sign]),
                kf(0.14, [-10.0, -24.0 * sign, 16.0 * sign]),
                kf(0.28, [-64.0, 6.0 * sign, 4.0 * sign]),
                kf(0.48, [-20.0, -8.0 * sign, 7.0 * sign]),
            ],
        );
        tracks.insert(
            format!("Forearm.{side}"),
            vec![
                kf(0.0, [-45.0, 0.0, 0.0]),
                kf(0.14, [-76.0, 0.0, 0.0]),
                kf(0.28, [-8.0, 0.0, 0.0]),
                kf(0.48, [-45.0, 0.0, 0.0]),
            ],
        );
        tracks.insert(
            format!("Hand.{side}"),
            vec![
                kf(0.0, [-10.0, 12.0 * sign, 0.0]),
                kf(0.14, [18.0, 22.0 * sign, 0.0]),
                kf(0.28, [-26.0, -10.0 * sign, 0.0]),
                kf(0.48, [-10.0, 12.0 * sign, 0.0]),
            ],
        );
        AnimationClip {
            schema_version: 1,
            name: if right_hand {
                "spell_cast_rh".to_string()
            } else {
                "spell_cast_lh".to_string()
            },
            duration_s: 0.48,
            looping: false,
            tracks,
        }
    }

    /// Raises individual Left (`L`) and/or Right (`R`) 3rd-person arms into an orb-cradling spell
    /// ready posture (and drives the 3-stage palm-thrust cast during `pulse`), leaving the opposite arm free.
    pub fn apply_hand_ready_pose(
        &mut self,
        skel: &CompiledSkeleton,
        left_ready: bool,
        right_ready: bool,
        left_pulse: f32,
        right_pulse: f32,
    ) {
        for (ready, pulse, side, sign) in [
            (left_ready, left_pulse.clamp(0.0, 1.0), "L", 1.0f32),
            (right_ready, right_pulse.clamp(0.0, 1.0), "R", -1.0f32),
        ] {
            if !ready {
                continue;
            }
            // Cast arc: 1.0->0.72 gather wind-up, 0.72->0.25 forward thrust, 0.25->0.0 follow-through.
            let thrust = if pulse > 0.72 {
                -((pulse - 0.72) / 0.28) * 0.42
            } else if pulse > 0.0 {
                (pulse / 0.72).sin() * 1.05
            } else {
                0.0
            };
            let is_left = side == "L";
            let ad = skel.arm_down_offset(is_left);
            let conj_ad = quat_conj(ad);
            if let Some(cl) = skel.bone_index(&format!("Clavicle.{side}")) {
                let q = quat_mul(
                    quat_from_axis_angle([1.0, 0.0, 0.0], -0.08 - 0.14 * thrust),
                    quat_from_axis_angle([0.0, 1.0, 0.0], 0.12 * sign * thrust),
                );
                self.local_rot[cl] = quat_normalize(quat_mul(self.local_rot[cl], q));
            }
            if let Some(ua) = skel.bone_index(&format!("UpperArm.{side}")) {
                let pitch = -0.34 - 0.68 * thrust;
                let yaw = -0.14 * sign + 0.18 * sign * thrust;
                let roll = 0.12 * sign;
                let q_raw = quat_mul(
                    quat_from_axis_angle([1.0, 0.0, 0.0], pitch),
                    quat_mul(
                        quat_from_axis_angle([0.0, 1.0, 0.0], yaw),
                        quat_from_axis_angle([0.0, 0.0, 1.0], roll),
                    ),
                );
                let q = quat_normalize(quat_mul(conj_ad, quat_mul(q_raw, ad)));
                self.local_rot[ua] = quat_normalize(quat_mul(self.local_rot[ua], q));
            }
            if let Some(fa) = skel.bone_index(&format!("Forearm.{side}")) {
                let bend = (-0.78 + 0.64 * thrust).clamp(-1.25, -0.08);
                let q_raw = quat_from_axis_angle([1.0, 0.0, 0.0], bend);
                let q = quat_normalize(quat_mul(conj_ad, quat_mul(q_raw, ad)));
                self.local_rot[fa] = quat_normalize(quat_mul(self.local_rot[fa], q));
            }
            if let Some(hd) = skel.bone_index(&format!("Hand.{side}")) {
                let q_raw = quat_mul(
                    quat_from_axis_angle([1.0, 0.0, 0.0], -0.14 - 0.34 * thrust.max(0.0)),
                    quat_from_axis_angle([0.0, 1.0, 0.0], 0.22 * sign),
                );
                let q = quat_normalize(quat_mul(conj_ad, quat_mul(q_raw, ad)));
                self.local_rot[hd] = quat_normalize(quat_mul(self.local_rot[hd], q));
            }
        }
    }

    /// Aims active 3rd-person shoulder/upper-arm chains along vertical `pitch_rad` in 1st person
    /// so held weapons and spells stay naturally framed in view while attached to the visible body.
    pub fn apply_first_person_arm_aim(
        &mut self,
        skel: &CompiledSkeleton,
        pitch_rad: f32,
        left_drawn: bool,
        right_drawn: bool,
    ) {
        if !left_drawn && !right_drawn {
            return;
        }
        let lift = (-0.34 - pitch_rad.clamp(-0.85, 0.85) * 0.62).clamp(-0.98, 0.25);
        for (drawn, side, is_left) in [(left_drawn, "L", true), (right_drawn, "R", false)] {
            if !drawn {
                continue;
            }
            let ad = skel.arm_down_offset(is_left);
            if let Some(cl) = skel.bone_index(&format!("Clavicle.{side}")) {
                let q = quat_from_axis_angle([1.0, 0.0, 0.0], lift * 0.28);
                self.local_rot[cl] = quat_normalize(quat_mul(self.local_rot[cl], q));
            }
            if let Some(ua) = skel.bone_index(&format!("UpperArm.{side}")) {
                let q_raw = quat_from_axis_angle([1.0, 0.0, 0.0], lift * 0.72);
                let q = quat_normalize(quat_mul(quat_conj(ad), quat_mul(q_raw, ad)));
                self.local_rot[ua] = quat_normalize(quat_mul(self.local_rot[ua], q));
            }
        }
    }

    /// Raises Two-Handed melee haft or single 1H weapon into a defensive block guard.
    pub fn apply_block_pose(
        &mut self,
        skel: &CompiledSkeleton,
        weight: f32,
        two_handed: bool,
    ) {
        let w = weight.clamp(0.0, 1.0);
        if w <= 1e-4 {
            return;
        }
        let blend_bone = |pose: &mut Self, name: &str, target: Quat, alpha: f32| {
            if let Some(bi) = skel.bone_index(name) {
                pose.local_rot[bi] = quat_slerp(pose.local_rot[bi], target, alpha);
            }
        };

        for (bname, share) in [("Spine1", 0.35f32), ("Chest", 0.55)] {
            if let Some(bi) = skel.bone_index(bname) {
                let q = quat_mul(
                    quat_from_axis_angle([0.0, 1.0, 0.0], 0.16 * share * w),
                    quat_from_axis_angle([1.0, 0.0, 0.0], 0.08 * share * w),
                );
                self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
            }
        }

        let ad_r = skel.arm_down_offset(false);
        let ad_l = skel.arm_down_offset(true);
        if two_handed {
            // Slanted two-handed haft guard across chest (Right lower grip, Left upper brace)
            let q_ua_r = quat_normalize(quat_mul(
                quat_mul(
                    quat_from_axis_angle([0.0, 1.0, 0.0], 0.38),
                    quat_from_axis_angle([1.0, 0.0, 0.0], -1.28),
                ),
                ad_r,
            ));
            let q_fa_r_raw = quat_mul(
                quat_from_axis_angle([1.0, 0.0, 0.0], -0.96),
                quat_from_axis_angle([0.0, 0.0, 1.0], 0.45),
            );
            let q_fa_r = quat_normalize(quat_mul(quat_conj(ad_r), quat_mul(q_fa_r_raw, ad_r)));
            let q_ua_l = quat_normalize(quat_mul(
                quat_mul(
                    quat_from_axis_angle([0.0, 1.0, 0.0], -0.42),
                    quat_from_axis_angle([1.0, 0.0, 0.0], -1.48),
                ),
                ad_l,
            ));
            let q_fa_l_raw = quat_from_axis_angle([1.0, 0.0, 0.0], -0.74);
            let q_fa_l = quat_normalize(quat_mul(quat_conj(ad_l), quat_mul(q_fa_l_raw, ad_l)));
            blend_bone(self, "UpperArm.R", q_ua_r, w);
            blend_bone(self, "Forearm.R", q_fa_r, w);
            blend_bone(self, "UpperArm.L", q_ua_l, w);
            blend_bone(self, "Forearm.L", q_fa_l, w);
        } else {
            // Single Right-Hand cross-body blade parry
            let q_ua_r = quat_normalize(quat_mul(
                quat_mul(
                    quat_from_axis_angle([0.0, 1.0, 0.0], 0.46),
                    quat_from_axis_angle([1.0, 0.0, 0.0], -1.36),
                ),
                ad_r,
            ));
            let q_fa_r_raw = quat_mul(
                quat_from_axis_angle([1.0, 0.0, 0.0], -0.88),
                quat_from_axis_angle([0.0, 0.0, 1.0], 0.72),
            );
            let q_fa_r = quat_normalize(quat_mul(quat_conj(ad_r), quat_mul(q_fa_r_raw, ad_r)));
            blend_bone(self, "UpperArm.R", q_ua_r, w);
            blend_bone(self, "Forearm.R", q_fa_r, w);
        }
    }

    /// Directional heavy-weapon brace & weight-management step (`move_dir_local = [strafe_x, fwd_z]` in actor local space:
    /// `+X` = left, `-X` = right, `+Z` = forward, `-Z` = backward).
    pub fn apply_heavy_swing_brace(
        &mut self,
        skel: &CompiledSkeleton,
        prog: f32,
        intensity: f32,
        move_dir_local: [f32; 2],
    ) {
        let w = intensity.clamp(0.0, 1.0);
        let p = prog.clamp(0.0, 1.0);
        if w <= 1e-4 {
            return;
        }
        let mlen = (move_dir_local[0] * move_dir_local[0] + move_dir_local[1] * move_dir_local[1]).sqrt();
        let (dx, dz) = if mlen > 0.08 {
            (move_dir_local[0] / mlen, move_dir_local[1] / mlen)
        } else {
            (0.0, 1.0)
        };

        let smoothstep = |e0: f32, e1: f32, x: f32| -> f32 {
            let t = ((x - e0) / (e1 - e0)).clamp(0.0, 1.0);
            t * t * (3.0 - 2.0 * t)
        };
        let stance = if p < 0.34 {
            smoothstep(0.05, 0.34, p)
        } else if p <= 0.72 {
            1.0
        } else {
            1.0 - smoothstep(0.72, 1.0, p)
        } * w;
        let step_lift = if (0.05..=0.34).contains(&p) {
            (((p - 0.05) / 0.29) * std::f32::consts::PI).sin() * w
        } else if (0.72..=0.96).contains(&p) {
            (((p - 0.72) / 0.24) * std::f32::consts::PI).sin() * 0.55 * w
        } else {
            0.0
        };

        if let Some(pi) = skel.bone_index("Pelvis") {
            self.local_pos[pi][1] -= 0.088 * stance;
            self.local_pos[pi][0] += 0.125 * dx * stance;
            self.local_pos[pi][2] += 0.130 * dz * stance;
        }

        // Spine counterweight lean into momentum while managing heavy item inertia
        let spine_pitch = (0.26 * dz.clamp(-0.45, 1.0) + 0.08 * (1.0 - dz.abs())) * stance;
        let spine_roll = -0.18 * dx * stance;
        for (bname, share) in [("Spine0", 0.30), ("Spine1", 0.35), ("Chest", 0.35)] {
            if let Some(bi) = skel.bone_index(bname) {
                let q = quat_mul(
                    quat_from_axis_angle([1.0, 0.0, 0.0], spine_pitch * share),
                    quat_from_axis_angle([0.0, 0.0, 1.0], spine_roll * share),
                );
                self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
            }
        }

        // Select stepping leg from movement direction so the actor never crosses legs unnaturally:
        // right strafe or backpedal steps with Right leg; left strafe or forward lunge steps with Left leg.
        let lead_left = if dx < -0.18 {
            false
        } else if dx > 0.18 {
            true
        } else {
            dz >= -0.15
        };

        let (lead_th, lead_cf, lead_ft, trail_th, trail_cf) = if lead_left {
            ("Thigh.L", "Calf.L", "Foot.L", "Thigh.R", "Calf.R")
        } else {
            ("Thigh.R", "Calf.R", "Foot.R", "Thigh.L", "Calf.L")
        };

        // Lead leg lifts to clear floor, steps along (dx, dz), and plants wide to catch weapon weight
        let lead_pitch = -0.36 * dz * stance - 0.38 * step_lift;
        let lead_roll = 0.34 * dx * stance + 0.20 * dx * step_lift;
        let lead_knee = 0.42 * stance + 0.58 * step_lift;
        let lead_ankle = -0.14 * dz * stance + 0.12 * step_lift;

        if let Some(bi) = skel.bone_index(lead_th) {
            let q = quat_mul(
                quat_from_axis_angle([1.0, 0.0, 0.0], lead_pitch),
                quat_from_axis_angle([0.0, 0.0, 1.0], lead_roll),
            );
            self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
        }
        if let Some(bi) = skel.bone_index(lead_cf) {
            let q = quat_from_axis_angle([1.0, 0.0, 0.0], lead_knee);
            self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
        }
        if let Some(bi) = skel.bone_index(lead_ft) {
            let q = quat_from_axis_angle([1.0, 0.0, 0.0], lead_ankle);
            self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
        }

        // Trailing leg braces against push-off vector
        let trail_pitch = 0.32 * dz * stance;
        let trail_roll = -0.18 * dx * stance;
        if let Some(bi) = skel.bone_index(trail_th) {
            let q = quat_mul(
                quat_from_axis_angle([1.0, 0.0, 0.0], trail_pitch),
                quat_from_axis_angle([0.0, 0.0, 1.0], trail_roll),
            );
            self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
        }
        if let Some(bi) = skel.bone_index(trail_cf) {
            let q = quat_from_axis_angle([1.0, 0.0, 0.0], 0.20 * stance);
            self.local_rot[bi] = quat_normalize(quat_mul(self.local_rot[bi], q));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_skeleton() -> CompiledSkeleton {
        let mut aliases = BTreeMap::new();
        aliases.insert("Hips".to_string(), "Pelvis".to_string());
        aliases.insert("Spine2".to_string(), "Chest".to_string());
        let skel_def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.9, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.4, 0.0] },
                BoneDef { name: "Neck".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Neck".into()), rest_pos: [0.0, 0.13, 0.0] },
                BoneDef { name: "Clavicle.L".into(), parent: Some("Chest".into()), rest_pos: [0.08, 0.06, 0.0] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Clavicle.L".into()), rest_pos: [0.13, -0.04, 0.0] },
                BoneDef { name: "Forearm.L".into(), parent: Some("UpperArm.L".into()), rest_pos: [0.0, -0.26, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("Forearm.L".into()), rest_pos: [0.0, -0.24, 0.02] },
                BoneDef { name: "Clavicle.R".into(), parent: Some("Chest".into()), rest_pos: [-0.08, 0.06, 0.0] },
                BoneDef { name: "UpperArm.R".into(), parent: Some("Clavicle.R".into()), rest_pos: [-0.13, -0.04, 0.0] },
                BoneDef { name: "Forearm.R".into(), parent: Some("UpperArm.R".into()), rest_pos: [0.0, -0.26, 0.0] },
                BoneDef { name: "Hand.R".into(), parent: Some("Forearm.R".into()), rest_pos: [0.0, -0.24, 0.02] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.095, -0.04, 0.0] },
                BoneDef { name: "Calf.L".into(), parent: Some("Thigh.L".into()), rest_pos: [0.0, -0.40, 0.0] },
                BoneDef { name: "Foot.L".into(), parent: Some("Calf.L".into()), rest_pos: [0.0, -0.38, 0.02] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.095, -0.04, 0.0] },
                BoneDef { name: "Calf.R".into(), parent: Some("Thigh.R".into()), rest_pos: [0.0, -0.40, 0.0] },
                BoneDef { name: "Foot.R".into(), parent: Some("Calf.R".into()), rest_pos: [0.0, -0.38, 0.02] },
            ],
            retarget_aliases: aliases,
            sockets: BTreeMap::new(),
        };
        CompiledSkeleton::from_def(&skel_def).unwrap()
    }

    #[test]
    fn seated_look_turns_upper_body_without_moving_hips_or_legs() {
        let skel = test_skeleton();
        let mut pose = SkeletonPose::from_rest(&skel);
        let before = pose.local_rot.clone();
        apply_look_at_ik_with_spine(&skel, &mut pose, [2.0, 1.55, 1.0], 1.0);
        for bone in ["Chest", "Neck", "Head"] {
            let i = skel.bone_index(bone).unwrap();
            assert_ne!(pose.local_rot[i], before[i], "{bone} should turn");
        }
        for bone in ["Pelvis", "Thigh.L", "Calf.L", "Foot.L", "Thigh.R", "Calf.R", "Foot.R"] {
            let i = skel.bone_index(bone).unwrap();
            assert_eq!(pose.local_rot[i], before[i], "{bone} must stay seated");
        }
    }

    #[test]
    fn layered_clips_blend_weapon_hand_positions_without_moving_the_pelvis() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0; 3] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.9, 0.0] },
                BoneDef { name: "WeaponHand.L".into(), parent: Some("Root".into()), rest_pos: [0.0; 3] },
                BoneDef { name: "WeaponHand.R".into(), parent: Some("Root".into()), rest_pos: [0.0; 3] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
        }).unwrap();
        let key = |pos_offset| BoneKeyframe {
            time_s: 0.0,
            rot_deg: [0.0; 3],
            rot_quat: None,
            pos_offset,
        };
        let clip = AnimationClip {
            schema_version: 1,
            name: "long_carry".into(),
            duration_s: 1.0,
            looping: true,
            tracks: BTreeMap::from([
                ("WeaponHand.L".into(), vec![key([0.0, 0.4, 0.0])]),
                ("WeaponHand.R".into(), vec![key([0.2, 0.0, 0.0])]),
                ("Pelvis".into(), vec![key([0.0, 1.0, 0.0])]),
            ]),
        };
        let clips = BTreeMap::from([(clip.name.clone(), clip)]);
        let mut player = AnimGraphPlayer::default();
        player.set_hold_clip(Some("long_carry"));
        let pose = player.step_and_evaluate(&skel, &clips, 0.075);
        assert!((pose.local_pos[skel.bone_index("WeaponHand.L").unwrap()][1] - 0.2).abs() < 1e-5);
        assert!((pose.local_pos[skel.bone_index("WeaponHand.R").unwrap()][0] - 0.1).abs() < 1e-5);
        assert!((pose.local_pos[skel.bone_index("Pelvis").unwrap()][1] - 0.9).abs() < 1e-5);

        let mut player = AnimGraphPlayer::default();
        player.trigger_overlay("long_carry", true);
        let pose = player.step_and_evaluate(&skel, &clips, 0.09);
        assert!((pose.local_pos[skel.bone_index("WeaponHand.L").unwrap()][1] - 0.4).abs() < 1e-5);
        assert!((pose.local_pos[skel.bone_index("WeaponHand.R").unwrap()][0] - 0.2).abs() < 1e-5);
        assert!((pose.local_pos[skel.bone_index("Pelvis").unwrap()][1] - 0.9).abs() < 1e-5);
    }

    #[test]
    fn skeleton_fk_glb_anim_and_ik_evaluate_cleanly() {
        let skel = test_skeleton();
        let rest = skel.evaluate_palette(None, 0.0);
        assert!((rest[2][13] - 0.0).abs() < 1e-5);
        assert_eq!(skel.resolve_bone_name("mixamorig:Hips"), Some("Pelvis"));
        assert_eq!(skel.resolve_bone_name("Spine2"), Some("Chest"));

        let mut tracks = BTreeMap::new();
        tracks.insert(
            "Chest".to_string(),
            vec![
                BoneKeyframe {
                    time_s: 0.0,
                    rot_deg: [0.0, 0.0, 0.0],
                    rot_quat: None,
                    pos_offset: [0.0, 0.0, 0.0],
                },
                BoneKeyframe {
                    time_s: 0.5,
                    rot_deg: [24.0, 0.0, 0.0],
                    rot_quat: None,
                    pos_offset: [0.0, 0.02, 0.0],
                },
            ],
        );
        let clip = AnimationClip {
            schema_version: 1,
            name: "test_swing".to_string(),
            duration_s: 0.5,
            looping: false,
            tracks,
        };
        let glb = clip.to_glb_bytes(&skel);
        let loaded = AnimationClip::from_glb_bytes(&glb, &skel, false).unwrap();
        assert_eq!(loaded.len(), 1);
        let (q_mid, p_mid) = loaded[0].sample_bone_quat("Chest", 0.25).unwrap();
        let q_expected = quat_from_euler_xyz_deg([12.0, 0.0, 0.0]);
        let dot = (q_mid[0] * q_expected[0]
            + q_mid[1] * q_expected[1]
            + q_mid[2] * q_expected[2]
            + q_mid[3] * q_expected[3])
            .abs();
        assert!(dot > 0.999, "SLERP dot={dot}");
        assert!((p_mid[1] - 0.01).abs() < 1e-4);

        let mut pose = SkeletonPose::from_rest(&skel);
        apply_foot_ik(&skel, &mut pose, [0.18, 0.0]);
        let (wm, _, _) = skel.pose_to_world_and_palette(&pose);
        let foot_l_y = wm[skel.bone_index("Foot.L").unwrap()][13];
        assert!(foot_l_y >= 0.16, "Foot.L IK should lift onto step, got {foot_l_y}");

        let mut pose2 = SkeletonPose::from_rest(&skel);
        apply_look_at_ik(&skel, &mut pose2, [0.5, 1.65, 1.0], 1.0);
        let qh = pose2.local_rot[skel.bone_index("Head").unwrap()];
        assert!(qh[1].abs() > 0.05, "Head should yaw toward target");

        let rules = ReplacerRulesFile {
            schema_version: 1,
            rules: vec![
                AnimReplacerRule {
                    priority: 10,
                    clip: "idle_relaxed".into(),
                    condition: AnimCondition::default(),
                },
                AnimReplacerRule {
                    priority: 50,
                    clip: "sebile_poolside".into(),
                    condition: AnimCondition {
                        actor_id: Some("sanctuary:actor_sebile".into()),
                        posture: Some("sitting_poolside".into()),
                        ..Default::default()
                    },
                },
            ],
        };
        assert_eq!(
            rules.select_clip(&AnimEvalContext {
                actor_id: "sanctuary:actor_sebile",
                posture: "sitting_poolside",
                weapon_type: "unarmed",
                moving: false,
                walking: false,
                sprinting: false,
                sneaking: false,
                wet: false,
                airborne: false,
                move_dir: "forward",
            }),
            Some("sebile_poolside")
        );
    }

    #[test]
    fn heavy_swing_brace_lowers_pelvis_leans_torso_and_splits_legs() {
        let skel = test_skeleton();
        let rest = SkeletonPose::from_rest(&skel);
        let mut mid_step = rest.clone();
        mid_step.apply_heavy_swing_brace(&skel, 0.20, 1.0, [0.0, 1.0]);
        let mut braced = rest.clone();
        braced.apply_heavy_swing_brace(&skel, 0.50, 1.0, [0.0, 1.0]);
        let pelv_i = skel.bone_index("Pelvis").unwrap();
        assert!(braced.local_pos[pelv_i][1] < rest.local_pos[pelv_i][1] - 0.05);
        assert!(braced.local_pos[pelv_i][2] > rest.local_pos[pelv_i][2] + 0.08);
        let chest_i = skel.bone_index("Chest").unwrap();
        assert!(braced.local_rot[chest_i][0] > 0.03);
        let th_l = skel.bone_index("Thigh.L").unwrap();
        let cf_l = skel.bone_index("Calf.L").unwrap();
        let th_r = skel.bone_index("Thigh.R").unwrap();
        let cf_r = skel.bone_index("Calf.R").unwrap();
        assert!(braced.local_rot[th_l][0] < -0.10);
        assert!(braced.local_rot[th_r][0] > 0.10);
        assert!(
            mid_step.local_rot[cf_l][0] > braced.local_rot[cf_l][0],
            "Lead knee should lift higher mid-step than when planted"
        );

        // Strafe-right heavy swing steps Right leg laterally (-X) instead of hardcoded Left forward
        let mut right_step = rest.clone();
        right_step.apply_heavy_swing_brace(&skel, 0.50, 1.0, [-1.0, 0.0]);
        assert!(
            right_step.local_pos[pelv_i][0] < rest.local_pos[pelv_i][0] - 0.08,
            "Right-strafe heavy swing should shift pelvis right (-X)"
        );
        assert!(
            right_step.local_rot[th_r][2] < -0.10,
            "Right-strafe heavy swing should abduct Right thigh outward"
        );

        // Backpedal heavy swing steps Right leg backward (-Z) to catch retreating momentum
        let mut back_step = rest.clone();
        back_step.apply_heavy_swing_brace(&skel, 0.50, 1.0, [0.0, -1.0]);
        assert!(
            back_step.local_pos[pelv_i][2] < rest.local_pos[pelv_i][2] - 0.08,
            "Backpedal heavy swing should shift pelvis backward (-Z)"
        );
        assert!(
            back_step.local_rot[th_r][0] > 0.10 && back_step.local_rot[cf_r][0] > 0.15,
            "Backpedal heavy swing should step Right leg back to anchor weight"
        );

        for &(yaw_r, pitch_r) in &[(-0.55f32, 0.0f32), (0.0, 0.35), (0.55, -0.30)] {
            let mut aimed = rest;
            aimed.apply_archer_draw_pose(&skel, 1.0, 1.0, yaw_r, pitch_r);
            let (wm_a, _, _) = skel.pose_to_world_and_palette(&aimed);
            let hl = skel.bone_index("Hand.L").unwrap();
            let hr = skel.bone_index("Hand.R").unwrap();
            let ax = wm_a[hl][12] - wm_a[hr][12];
            let ay = wm_a[hl][13] - wm_a[hr][13];
            let az = wm_a[hl][14] - wm_a[hr][14];
            let al = (ax * ax + ay * ay + az * az).sqrt().max(1e-5);
            let (sy, cy) = yaw_r.sin_cos();
            let (sp, cp) = pitch_r.sin_cos();
            let td = [sy * cp, sp, cy * cp];
            let dot_arrow = (ax * td[0] + ay * td[1] + az * td[2]) / al;
            assert!(
                dot_arrow > 0.94,
                "Archer draw (Hand.L - Hand.R) must point along crosshair yaw={yaw_r} pitch={pitch_r}, got dot={dot_arrow:.3}"
            );
        }

        // Partial-body overlay clip on Right Arm must NEVER alter Left Arm rotation
        let mut rh_tracks = BTreeMap::new();
        rh_tracks.insert(
            "UpperArm.R".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [-85.0, -45.0, -80.0], rot_quat: None, pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 0.5, rot_deg: [-85.0, 55.0, -80.0], rot_quat: None, pos_offset: [0.0; 3] },
            ],
        );
        let mut base_tracks = BTreeMap::new();
        base_tracks.insert(
            "UpperArm.L".to_string(),
            vec![
                BoneKeyframe { time_s: 0.0, rot_deg: [18.0, 0.0, 12.0], rot_quat: None, pos_offset: [0.0; 3] },
                BoneKeyframe { time_s: 1.0, rot_deg: [18.0, 0.0, 12.0], rot_quat: None, pos_offset: [0.0; 3] },
            ],
        );
        let mut clips = BTreeMap::new();
        clips.insert(
            "idle_test".to_string(),
            AnimationClip { schema_version: 1, name: "idle_test".into(), duration_s: 1.0, looping: true, tracks: base_tracks },
        );
        clips.insert(
            "rh_slash".to_string(),
            AnimationClip { schema_version: 1, name: "rh_slash".into(), duration_s: 0.5, looping: false, tracks: rh_tracks },
        );
        let mut ap = AnimGraphPlayer::default();
        ap.set_base_clip("idle_test");
        let _ = ap.step_and_evaluate(&skel, &clips, 0.25);
        let base_ua_l = ap.step_and_evaluate(&skel, &clips, 0.05).local_rot[skel.bone_index("UpperArm.L").unwrap()];
        ap.trigger_action("rh_slash", false);
        let mid_slash = ap.step_and_evaluate(&skel, &clips, 0.20);
        let slash_ua_l = mid_slash.local_rot[skel.bone_index("UpperArm.L").unwrap()];
        let dot_lh = (base_ua_l[0] * slash_ua_l[0]
            + base_ua_l[1] * slash_ua_l[1]
            + base_ua_l[2] * slash_ua_l[2]
            + base_ua_l[3] * slash_ua_l[3])
            .abs();
        assert!(dot_lh > 0.9999, "1H Right-Hand overlay clip must leave off-hand UpperArm.L completely untouched!");
    }

    #[test]
    fn foot_ik_locked_pins_foot_xz_under_pelvis_sway() {
        let glb_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../plugins/core.oesm/meshes/actors/humanoid/skeleton.glb");
        let raw = std::fs::read(glb_path).unwrap();
        let def = SkeletonDef::from_glb_bytes(&raw).unwrap();
        let skel = CompiledSkeleton::from_def(&def).unwrap();

        let bind_pose = SkeletonPose::from_rest(&skel);
        let (bind_wm, _, _) = skel.pose_to_world_and_palette(&bind_pose);
        let fl_i = skel.bone_index("Foot.L").unwrap();
        let fr_i = skel.bone_index("Foot.R").unwrap();
        let pin_l = [bind_wm[fl_i][12], bind_wm[fl_i][14]];
        let pin_r = [bind_wm[fr_i][12], bind_wm[fr_i][14]];

        let mut pose = bind_pose;
        let pelv_i = skel.bone_index("Pelvis").unwrap();
        pose.local_pos[pelv_i][0] += 0.05;
        pose.local_pos[pelv_i][1] -= 0.04;
        pose.local_rot[pelv_i] = quat_from_euler_xyz_deg([0.0, 8.0, 5.0]);

        let mut pelv_y = 0.0;
        apply_foot_ik_locked(
            &skel,
            &mut pose,
            [0.0, 0.0],
            [[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]],
            [Some(pin_l), Some(pin_r)],
            [0.0, 0.0],
            &mut pelv_y,
            1.0,
        );

        let (locked_wm, _, _) = skel.pose_to_world_and_palette(&pose);
        let err_l = (locked_wm[fl_i][12] - pin_l[0]).hypot(locked_wm[fl_i][14] - pin_l[1]);
        let err_r = (locked_wm[fr_i][12] - pin_r[0]).hypot(locked_wm[fr_i][14] - pin_r[1]);
        assert!(err_l < 0.015, "Foot.L slid by {err_l:.4}m");
        assert!(err_r < 0.015, "Foot.R slid by {err_r:.4}m");
    }

    #[test]
    fn blended_animation_palette_crossfades_midway() {
        let skel = test_skeleton();
        let clip_a = AnimationClip {
            schema_version: 1,
            name: "clip_a".to_string(),
            duration_s: 1.0,
            looping: true,
            tracks: BTreeMap::new(),
        };
        let mut tracks_b = BTreeMap::new();
        tracks_b.insert(
            "UpperArm.L".to_string(),
            vec![BoneKeyframe {
                time_s: 0.0,
                rot_deg: [0.0, 0.0, 90.0],
                rot_quat: None,
                pos_offset: [0.0, 0.0, 0.0],
            }],
        );
        let clip_b = AnimationClip {
            schema_version: 1,
            name: "clip_b".to_string(),
            duration_s: 1.0,
            looping: true,
            tracks: tracks_b,
        };
        let pal_0 = skel.evaluate_blended_animation_palette(Some(&clip_a), 0.0, Some(&clip_b), 0.0, 0.0);
        let pal_mid = skel.evaluate_blended_animation_palette(Some(&clip_a), 0.0, Some(&clip_b), 0.0, 0.5);
        let pal_1 = skel.evaluate_blended_animation_palette(Some(&clip_a), 0.0, Some(&clip_b), 0.0, 1.0);
        assert_ne!(pal_0[6], pal_mid[6]);
        assert_ne!(pal_mid[6], pal_1[6]);
    }

    #[test]
    fn universal_bone_resolution_and_tpose_ik_and_sockets() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "pelvis".into(), parent: Some("root".into()), rest_pos: [0.0, 0.93, 0.0] },
                BoneDef { name: "spine_01".into(), parent: Some("pelvis".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "spine_03".into(), parent: Some("spine_01".into()), rest_pos: [0.0, 0.24, 0.0] },
                BoneDef { name: "neck_01".into(), parent: Some("spine_03".into()), rest_pos: [0.0, 0.18, 0.0] },
                BoneDef { name: "head".into(), parent: Some("neck_01".into()), rest_pos: [0.0, 0.08, 0.0] },
                BoneDef { name: "clavicle_l".into(), parent: Some("spine_03".into()), rest_pos: [0.03, 0.13, 0.0] },
                BoneDef { name: "upperarm_l".into(), parent: Some("clavicle_l".into()), rest_pos: [0.12, 0.0, 0.0] },
                BoneDef { name: "lowerarm_l".into(), parent: Some("upperarm_l".into()), rest_pos: [0.24, 0.0, 0.0] },
                BoneDef { name: "hand_l".into(), parent: Some("lowerarm_l".into()), rest_pos: [0.24, 0.0, 0.0] },
                BoneDef { name: "clavicle_r".into(), parent: Some("spine_03".into()), rest_pos: [-0.03, 0.13, 0.0] },
                BoneDef { name: "upperarm_r".into(), parent: Some("clavicle_r".into()), rest_pos: [-0.12, 0.0, 0.0] },
                BoneDef { name: "lowerarm_r".into(), parent: Some("upperarm_r".into()), rest_pos: [-0.24, 0.0, 0.0] },
                BoneDef { name: "hand_r".into(), parent: Some("lowerarm_r".into()), rest_pos: [-0.24, 0.0, 0.0] },
                BoneDef { name: "thigh_l".into(), parent: Some("pelvis".into()), rest_pos: [0.11, 0.0, 0.0] },
                BoneDef { name: "calf_l".into(), parent: Some("thigh_l".into()), rest_pos: [0.0, -0.41, 0.0] },
                BoneDef { name: "foot_l".into(), parent: Some("calf_l".into()), rest_pos: [0.0, -0.46, 0.0] },
                BoneDef { name: "thigh_r".into(), parent: Some("pelvis".into()), rest_pos: [-0.11, 0.0, 0.0] },
                BoneDef { name: "calf_r".into(), parent: Some("thigh_r".into()), rest_pos: [0.0, -0.41, 0.0] },
                BoneDef { name: "foot_r".into(), parent: Some("calf_r".into()), rest_pos: [0.0, -0.46, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
        })
        .unwrap();
        assert_eq!(skel.resolve_bone_name("Pelvis"), Some("pelvis"));
        assert_eq!(skel.resolve_bone_name("Chest"), Some("spine_03"));
        assert_eq!(skel.resolve_bone_name("WeaponHand.R"), Some("hand_r"));
        assert_eq!(skel.resolve_bone_name("ShieldNode.L"), Some("lowerarm_l"));
        let mut pose = SkeletonPose::from_rest(&skel);
        pose.apply_archer_draw_pose(&skel, 1.0, 0.8, 0.0, 0.0);
        let (wm, _, _) = skel.pose_to_world_and_palette(&pose);
        let ua_l = skel.bone_index("upperarm_l").unwrap();
        let hd_l = skel.bone_index("hand_l").unwrap();
        assert!(wm[hd_l][14] - wm[ua_l][14] > 0.30, "T-pose bow arm must extend forward +Z");
        let sock_m = skel.socket_world_matrix(&wm, "right_hand").expect("default right_hand socket");
        let hr = skel.bone_index("hand_r").unwrap();
        assert_ne!([sock_m[12], sock_m[13], sock_m[14]], [wm[hr][12], wm[hr][13], wm[hr][14]]);
    }
}
