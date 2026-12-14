use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GlbVertex {
    pub pos: [f32; 3],
    pub norm: [f32; 3],
    pub tangent: [f32; 4],
    pub uv: [f32; 2],
    pub joints: [u16; 4],
    pub weights: [f32; 4],
}

impl Default for GlbVertex {
    fn default() -> Self {
        Self {
            pos: [0.0; 3],
            norm: [0.0, 1.0, 0.0],
            tangent: [1.0, 0.0, 0.0, 1.0],
            uv: [0.0, 0.0],
            joints: [0, 0, 0, 0],
            weights: [1.0, 0.0, 0.0, 0.0],
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct MorphTarget {
    pub name: String,
    pub pos_deltas: Vec<[f32; 3]>,
}

#[derive(Debug, Clone)]
pub struct GlbMesh {
    pub vertices: Vec<GlbVertex>,
    pub indices: Vec<u32>,
    pub morph_targets: Vec<MorphTarget>,
    /// Named material parts as `(name, index_start, index_count)`. Empty means
    /// the whole mesh is one part; the renderer falls back to the aggregate
    /// composition material.
    pub parts: Vec<GlbMeshPart>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GlbMeshPart {
    pub name: String,
    pub index_start: u32,
    pub index_count: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VrmSpringBoneChain {
    pub comment: String,
    pub stiffness: f32,
    pub gravity_power: f32,
    pub drag_force: f32,
    pub hit_radius: f32,
    pub bones: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VrmMtoonMaterial {
    pub name: String,
    pub shade_color: [f32; 3],
    pub toony_factor: f32,
    pub rim_color: [f32; 3],
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VrmMetadata {
    pub version: String,
    pub humanoid_bone_map: BTreeMap<String, String>,
    pub mtoon_materials: Vec<VrmMtoonMaterial>,
    pub spring_chains: Vec<VrmSpringBoneChain>,
}

pub fn map_vrm_humanoid_bone_to_oasis(vrm_bone: &str) -> Option<&'static str> {
    match vrm_bone.trim() {
        "hips" => Some("Pelvis"),
        "spine" => Some("Spine"),
        "chest" | "upperChest" => Some("Chest"),
        "neck" => Some("Neck"),
        "head" => Some("Head"),
        "leftShoulder" => Some("Clavicle.L"),
        "leftUpperArm" => Some("UpperArm.L"),
        "leftLowerArm" => Some("Forearm.L"),
        "leftHand" => Some("Hand.L"),
        "rightShoulder" => Some("Clavicle.R"),
        "rightUpperArm" => Some("UpperArm.R"),
        "rightLowerArm" => Some("Forearm.R"),
        "rightHand" => Some("Hand.R"),
        "leftUpperLeg" => Some("Thigh.L"),
        "leftLowerLeg" => Some("Calf.L"),
        "leftFoot" => Some("Foot.L"),
        "rightUpperLeg" => Some("Thigh.R"),
        "rightLowerLeg" => Some("Calf.R"),
        "rightFoot" => Some("Foot.R"),
        _ => None,
    }
}

pub fn extract_vrm_metadata(bytes: &[u8]) -> Result<Option<VrmMetadata>, String> {
    if bytes.len() < 20 {
        return Err("GLB/VRM truncated".to_string());
    }
    let magic = u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
    let version = u32::from_le_bytes([bytes[4], bytes[5], bytes[6], bytes[7]]);
    if magic != GLB_MAGIC || version != GLB_VERSION {
        return Err("Invalid GLB/VRM header".to_string());
    }
    let chunk_len = u32::from_le_bytes([bytes[12], bytes[13], bytes[14], bytes[15]]) as usize;
    let chunk_type = u32::from_le_bytes([bytes[16], bytes[17], bytes[18], bytes[19]]);
    if chunk_type != CHUNK_JSON || 20usize.saturating_add(chunk_len) > bytes.len() {
        return Err("Missing glTF JSON chunk".to_string());
    }
    let gltf: serde_json::Value = serde_json::from_slice(&bytes[20..20 + chunk_len])
        .map_err(|e| format!("Invalid glTF JSON chunk: {e}"))?;
    let Some(exts) = gltf.get("extensions").and_then(|v| v.as_object()) else {
        return Ok(None);
    };
    let nodes = gltf.get("nodes").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
    let node_name = |idx: u64| -> String {
        nodes
            .get(idx as usize)
            .and_then(|n| n.get("name"))
            .and_then(|s| s.as_str())
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| format!("node_{idx}"))
    };

    let mut humanoid_bone_map = BTreeMap::new();
    let mut mtoon_materials = Vec::new();
    let mut spring_chains = Vec::new();
    let version_tag: String;

    if let Some(vrm1) = exts.get("VRMC_vrm").and_then(|v| v.as_object()) {
        version_tag = "1.0".to_string();
        if let Some(bones) = vrm1
            .get("humanoid")
            .and_then(|h| h.get("humanBones"))
            .and_then(|b| b.as_object())
        {
            for (vname, val) in bones {
                if let Some(node_idx) = val.get("node").and_then(|n| n.as_u64()) {
                    let target = map_vrm_humanoid_bone_to_oasis(vname)
                        .unwrap_or(vname.as_str())
                        .to_string();
                    humanoid_bone_map.insert(node_name(node_idx), target);
                }
            }
        }
        if let Some(sb) = exts.get("VRMC_springBone").and_then(|v| v.as_object()) {
            if let Some(springs) = sb.get("springs").and_then(|v| v.as_array()) {
                for sp in springs {
                    let comment = sp.get("name").and_then(|s| s.as_str()).unwrap_or("spring").to_string();
                    let joints = sp.get("joints").and_then(|j| j.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
                    let first = joints.first();
                    let stiffness = first.and_then(|j| j.get("stiffness")).and_then(|v| v.as_f64()).unwrap_or(1.0) as f32;
                    let gravity_power = first.and_then(|j| j.get("gravityPower")).and_then(|v| v.as_f64()).unwrap_or(0.2) as f32;
                    let drag_force = first.and_then(|j| j.get("dragForce")).and_then(|v| v.as_f64()).unwrap_or(0.4) as f32;
                    let hit_radius = first.and_then(|j| j.get("hitRadius")).and_then(|v| v.as_f64()).unwrap_or(0.03) as f32;
                    let bones = joints
                        .iter()
                        .filter_map(|j| j.get("node").and_then(|n| n.as_u64()))
                        .map(&node_name)
                        .collect();
                    spring_chains.push(VrmSpringBoneChain {
                        comment,
                        stiffness,
                        gravity_power,
                        drag_force,
                        hit_radius,
                        bones,
                    });
                }
            }
        }
    } else if let Some(vrm0) = exts.get("VRM").and_then(|v| v.as_object()) {
        version_tag = "0.x".to_string();
        if let Some(hb) = vrm0.get("humanoid").and_then(|h| h.get("humanBones")).and_then(|b| b.as_array()) {
            for entry in hb {
                if let (Some(vname), Some(node_idx)) = (
                    entry.get("bone").and_then(|s| s.as_str()),
                    entry.get("node").and_then(|n| n.as_u64()),
                ) {
                    let target = map_vrm_humanoid_bone_to_oasis(vname)
                        .unwrap_or(vname)
                        .to_string();
                    humanoid_bone_map.insert(node_name(node_idx), target);
                }
            }
        }
        if let Some(bgroups) = vrm0
            .get("secondaryAnimation")
            .and_then(|s| s.get("boneGroups"))
            .and_then(|b| b.as_array())
        {
            for bg in bgroups {
                let bones = bg
                    .get("bones")
                    .and_then(|a| a.as_array())
                    .map(|a| a.iter().filter_map(|v| v.as_u64()).map(&node_name).collect())
                    .unwrap_or_default();
                spring_chains.push(VrmSpringBoneChain {
                    comment: bg.get("comment").and_then(|s| s.as_str()).unwrap_or("chain").to_string(),
                    stiffness: bg.get("stiffiness").or_else(|| bg.get("stiffness")).and_then(|v| v.as_f64()).unwrap_or(1.0) as f32,
                    gravity_power: bg.get("gravityPower").and_then(|v| v.as_f64()).unwrap_or(0.2) as f32,
                    drag_force: bg.get("dragForce").and_then(|v| v.as_f64()).unwrap_or(0.4) as f32,
                    hit_radius: bg.get("hitRadius").and_then(|v| v.as_f64()).unwrap_or(0.03) as f32,
                    bones,
                });
            }
        }
        if let Some(mps) = vrm0.get("materialProperties").and_then(|v| v.as_array()) {
            for mp in mps {
                let name = mp.get("name").and_then(|s| s.as_str()).unwrap_or("mtoon").to_string();
                let vecs = mp.get("vectorProperties").and_then(|v| v.as_object());
                let flts = mp.get("floatProperties").and_then(|v| v.as_object());
                let shade = vecs
                    .and_then(|o| o.get("_ShadeColor"))
                    .and_then(|a| a.as_array())
                    .map(|a| [
                        a.first().and_then(|x| x.as_f64()).unwrap_or(0.6) as f32,
                        a.get(1).and_then(|x| x.as_f64()).unwrap_or(0.6) as f32,
                        a.get(2).and_then(|x| x.as_f64()).unwrap_or(0.7) as f32,
                    ])
                    .unwrap_or([0.6, 0.6, 0.7]);
                let rim = vecs
                    .and_then(|o| o.get("_RimColor"))
                    .and_then(|a| a.as_array())
                    .map(|a| [
                        a.first().and_then(|x| x.as_f64()).unwrap_or(0.9) as f32,
                        a.get(1).and_then(|x| x.as_f64()).unwrap_or(0.9) as f32,
                        a.get(2).and_then(|x| x.as_f64()).unwrap_or(1.0) as f32,
                    ])
                    .unwrap_or([0.9, 0.9, 1.0]);
                let toony_factor = flts.and_then(|o| o.get("_ShadeToony")).and_then(|v| v.as_f64()).unwrap_or(0.85) as f32;
                mtoon_materials.push(VrmMtoonMaterial {
                    name,
                    shade_color: shade,
                    toony_factor: toony_factor.clamp(0.0, 1.0),
                    rim_color: rim,
                });
            }
        }
    } else {
        return Ok(None);
    }

    Ok(Some(VrmMetadata {
        version: version_tag,
        humanoid_bone_map,
        mtoon_materials,
        spring_chains,
    }))
}

pub fn step_vrm_spring_bones(
    chains: &[VrmSpringBoneChain],
    prev_tips: &mut BTreeMap<String, [f32; 3]>,
    curr_tips: &mut BTreeMap<String, [f32; 3]>,
    actor_vel: [f32; 3],
    dt: f32,
) {
    let dt_s = dt.clamp(0.001, 0.05);
    for chain in chains {
        let damp = (1.0 - chain.drag_force.clamp(0.0, 0.95)).max(0.05);
        for bone in &chain.bones {
            let cur = curr_tips.get(bone).copied().unwrap_or([0.0, -0.15, 0.0]);
            let prv = prev_tips.get(bone).copied().unwrap_or(cur);
            let mut next = [
                cur[0] + (cur[0] - prv[0]) * damp - actor_vel[0] * dt_s * 0.25,
                cur[1] + (cur[1] - prv[1]) * damp - chain.gravity_power * 9.81 * dt_s * dt_s,
                cur[2] + (cur[2] - prv[2]) * damp - actor_vel[2] * dt_s * 0.25,
            ];
            let stiff = (chain.stiffness * dt_s * 8.0).clamp(0.0, 0.95);
            let rest = [0.0f32, -0.15, 0.0];
            for axis in 0..3 {
                next[axis] += (rest[axis] - next[axis]) * stiff;
            }
            let len = (next[0] * next[0] + next[1] * next[1] + next[2] * next[2]).sqrt().max(1e-4);
            let target_len = 0.15;
            next = [next[0] / len * target_len, next[1] / len * target_len, next[2] / len * target_len];
            prev_tips.insert(bone.clone(), cur);
            curr_tips.insert(bone.clone(), next);
        }
    }
}

pub struct GlbSummary {
    pub is_vrm: bool,
    pub vrm_version: Option<String>,
    pub has_skin: bool,
    pub mesh_count: usize,
    pub vertex_count: usize,
    pub aabb_min: [f32; 3],
    pub aabb_max: [f32; 3],
    pub dimensions_m: [f32; 3],
    pub morph_targets: Vec<String>,
    pub animation_names: Vec<String>,
}

pub fn inspect_glb_summary(bytes: &[u8], rel_path: &str) -> Result<GlbSummary, String> {
    if bytes.len() < 20 {
        return Err("GLB/VRM truncated".to_string());
    }
    let magic = u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
    let version = u32::from_le_bytes([bytes[4], bytes[5], bytes[6], bytes[7]]);
    if magic != GLB_MAGIC || version != GLB_VERSION {
        return Err("Invalid binary glTF header".to_string());
    }
    let chunk_len = u32::from_le_bytes([bytes[12], bytes[13], bytes[14], bytes[15]]) as usize;
    let chunk_type = u32::from_le_bytes([bytes[16], bytes[17], bytes[18], bytes[19]]);
    if chunk_type != CHUNK_JSON || 20usize.saturating_add(chunk_len) > bytes.len() {
        return Err("Missing glTF JSON chunk".to_string());
    }
    let gltf: serde_json::Value = serde_json::from_slice(&bytes[20..20 + chunk_len])
        .map_err(|e| format!("Invalid glTF JSON chunk: {e}"))?;

    let accessors = gltf.get("accessors").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
    let meshes = gltf.get("meshes").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
    let skins = gltf.get("skins").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
    let animations = gltf.get("animations").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);

    let mut min_v = [f32::INFINITY; 3];
    let mut max_v = [f32::NEG_INFINITY; 3];
    let mut vertex_count = 0usize;
    let mut morph_targets = Vec::new();

    for mesh in meshes {
        if let Some(names) = mesh
            .get("extras")
            .and_then(|e| e.get("targetNames"))
            .and_then(|t| t.as_array())
        {
            for tn in names {
                if let Some(s) = tn.as_str().map(str::trim).filter(|s| !s.is_empty()) {
                    if !morph_targets.iter().any(|existing| existing == s) {
                        morph_targets.push(s.to_string());
                    }
                }
            }
        }
        if let Some(prims) = mesh.get("primitives").and_then(|p| p.as_array()) {
            for prim in prims {
                if let Some(pos_idx) = prim
                    .get("attributes")
                    .and_then(|a| a.get("POSITION"))
                    .and_then(|v| v.as_u64())
                {
                    if let Some(acc) = accessors.get(pos_idx as usize) {
                        vertex_count += acc.get("count").and_then(|c| c.as_u64()).unwrap_or(0) as usize;
                        if let (Some(lo), Some(hi)) = (
                            acc.get("min").and_then(|v| v.as_array()),
                            acc.get("max").and_then(|v| v.as_array()),
                        ) {
                            if lo.len() >= 3 && hi.len() >= 3 {
                                for axis in 0..3 {
                                    if let (Some(lv), Some(hv)) = (lo[axis].as_f64(), hi[axis].as_f64()) {
                                        if lv.is_finite() && hv.is_finite() {
                                            min_v[axis] = min_v[axis].min(lv as f32);
                                            max_v[axis] = max_v[axis].max(hv as f32);
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    if !min_v[0].is_finite() {
        min_v = [-0.25, 0.0, -0.25];
        max_v = [0.25, 0.5, 0.25];
    }
    let dimensions_m = [
        (max_v[0] - min_v[0]).max(0.05),
        (max_v[1] - min_v[1]).max(0.05),
        (max_v[2] - min_v[2]).max(0.05),
    ];

    let ext = gltf.get("extensions").and_then(|v| v.as_object());
    let has_vrm0 = ext.map(|m| m.contains_key("VRM")).unwrap_or(false);
    let has_vrm1 = ext.map(|m| m.contains_key("VRMC_vrm")).unwrap_or(false);
    let is_vrm = rel_path.to_ascii_lowercase().ends_with(".vrm") || has_vrm0 || has_vrm1;
    let vrm_version = if has_vrm1 {
        Some("1.0".to_string())
    } else if has_vrm0 {
        Some("0.x".to_string())
    } else if is_vrm {
        Some("unknown".to_string())
    } else {
        None
    };

    let animation_names = animations
        .iter()
        .enumerate()
        .map(|(idx, a)| {
            a.get("name")
                .and_then(|n| n.as_str())
                .filter(|s| !s.is_empty())
                .map(|s| s.to_string())
                .unwrap_or_else(|| format!("clip_{idx}"))
        })
        .collect();

    Ok(GlbSummary {
        is_vrm,
        vrm_version,
        has_skin: !skins.is_empty(),
        mesh_count: meshes.len(),
        vertex_count,
        aabb_min: min_v,
        aabb_max: max_v,
        dimensions_m,
        morph_targets,
        animation_names,
    })
}

const GLB_MAGIC: u32 = 0x4654_6C67; // "glTF"
const GLB_VERSION: u32 = 2;
const CHUNK_JSON: u32 = 0x4E4F_534A; // "JSON"
const CHUNK_BIN: u32 = 0x004E_4942; // "BIN\0"

#[derive(Serialize, Deserialize)]
struct GltfAsset {
    version: String,
    #[serde(default)]
    generator: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct GltfBuffer {
    #[serde(rename = "byteLength")]
    byte_length: usize,
}

#[derive(Serialize, Deserialize)]
struct GltfBufferView {
    buffer: usize,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "byteLength")]
    byte_length: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    target: Option<u32>,
    #[serde(rename = "byteStride", default, skip_serializing_if = "Option::is_none")]
    byte_stride: Option<usize>,
}

#[derive(Serialize, Deserialize)]
struct GltfAccessorSparseIndices {
    #[serde(rename = "bufferView")]
    buffer_view: usize,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "componentType")]
    component_type: u32,
}

#[derive(Serialize, Deserialize)]
struct GltfAccessorSparseValues {
    #[serde(rename = "bufferView")]
    buffer_view: usize,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
}

#[derive(Serialize, Deserialize)]
struct GltfAccessorSparse {
    count: usize,
    indices: GltfAccessorSparseIndices,
    values: GltfAccessorSparseValues,
}

#[derive(Serialize, Deserialize)]
struct GltfAccessor {
    #[serde(rename = "bufferView", default, skip_serializing_if = "Option::is_none")]
    buffer_view: Option<usize>,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "componentType")]
    component_type: u32,
    count: usize,
    #[serde(rename = "type")]
    acc_type: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    min: Option<Vec<f32>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    max: Option<Vec<f32>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    sparse: Option<GltfAccessorSparse>,
}

#[derive(Serialize, Deserialize)]
struct GltfPrimitive {
    attributes: BTreeMap<String, usize>,
    indices: usize,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    targets: Vec<BTreeMap<String, usize>>,
    /// Oasis material-part name, carries through GLB round-trips.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct GltfMeshExtras {
    #[serde(rename = "targetNames", default, skip_serializing_if = "Vec::is_empty")]
    target_names: Vec<String>,
}

#[derive(Serialize, Deserialize)]
struct GltfMesh {
    primitives: Vec<GltfPrimitive>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extras: Option<GltfMeshExtras>,
}

#[derive(Serialize, Deserialize)]
struct GltfNode {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    mesh: Option<usize>,
}

#[derive(Serialize, Deserialize)]
struct GltfScene {
    nodes: Vec<usize>,
}

#[derive(Serialize, Deserialize)]
struct GltfDoc {
    asset: GltfAsset,
    #[serde(default)]
    scene: usize,
    scenes: Vec<GltfScene>,
    nodes: Vec<GltfNode>,
    meshes: Vec<GltfMesh>,
    buffers: Vec<GltfBuffer>,
    #[serde(rename = "bufferViews")]
    buffer_views: Vec<GltfBufferView>,
    accessors: Vec<GltfAccessor>,
}

fn push_f32_slice(bin: &mut Vec<u8>, slice: &[f32]) -> (usize, usize) {
    while bin.len() % 4 != 0 {
        bin.push(0);
    }
    let off = bin.len();
    for &v in slice {
        bin.extend_from_slice(&v.to_le_bytes());
    }
    (off, bin.len() - off)
}

fn push_u16_slice(bin: &mut Vec<u8>, slice: &[u16]) -> (usize, usize) {
    while bin.len() % 4 != 0 {
        bin.push(0);
    }
    let off = bin.len();
    for &v in slice {
        bin.extend_from_slice(&v.to_le_bytes());
    }
    (off, bin.len() - off)
}

fn push_u32_slice(bin: &mut Vec<u8>, slice: &[u32]) -> (usize, usize) {
    while bin.len() % 4 != 0 {
        bin.push(0);
    }
    let off = bin.len();
    for &v in slice {
        bin.extend_from_slice(&v.to_le_bytes());
    }
    (off, bin.len() - off)
}

impl GlbMesh {
    pub fn compute_smooth_normals_and_tangents(&mut self) {
        let nv = self.vertices.len();
        if nv == 0 {
            return;
        }
        let mut n_acc = vec![[0.0f32; 3]; nv];
        let mut t_acc = vec![[0.0f32; 3]; nv];
        let mut b_acc = vec![[0.0f32; 3]; nv];

        for tri in self.indices.chunks_exact(3) {
            let (i0, i1, i2) = (tri[0] as usize, tri[1] as usize, tri[2] as usize);
            if i0 >= nv || i1 >= nv || i2 >= nv {
                continue;
            }
            let p0 = self.vertices[i0].pos;
            let p1 = self.vertices[i1].pos;
            let p2 = self.vertices[i2].pos;
            let uv0 = self.vertices[i0].uv;
            let uv1 = self.vertices[i1].uv;
            let uv2 = self.vertices[i2].uv;

            let e1 = [p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]];
            let e2 = [p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]];
            let fn_ = [
                e1[1] * e2[2] - e1[2] * e2[1],
                e1[2] * e2[0] - e1[0] * e2[2],
                e1[0] * e2[1] - e1[1] * e2[0],
            ];
            for &idx in &[i0, i1, i2] {
                n_acc[idx][0] += fn_[0];
                n_acc[idx][1] += fn_[1];
                n_acc[idx][2] += fn_[2];
            }

            let du1 = uv1[0] - uv0[0];
            let dv1 = uv1[1] - uv0[1];
            let du2 = uv2[0] - uv0[0];
            let dv2 = uv2[1] - uv0[1];
            let det = du1 * dv2 - du2 * dv1;
            if det.abs() > 1e-8 {
                let r = 1.0 / det;
                let tan = [
                    (e1[0] * dv2 - e2[0] * dv1) * r,
                    (e1[1] * dv2 - e2[1] * dv1) * r,
                    (e1[2] * dv2 - e2[2] * dv1) * r,
                ];
                let bitan = [
                    (e2[0] * du1 - e1[0] * du2) * r,
                    (e2[1] * du1 - e1[1] * du2) * r,
                    (e2[2] * du1 - e1[2] * du2) * r,
                ];
                for &idx in &[i0, i1, i2] {
                    t_acc[idx][0] += tan[0];
                    t_acc[idx][1] += tan[1];
                    t_acc[idx][2] += tan[2];
                    b_acc[idx][0] += bitan[0];
                    b_acc[idx][1] += bitan[1];
                    b_acc[idx][2] += bitan[2];
                }
            }
        }

        for i in 0..nv {
            let n = n_acc[i];
            let nlen = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
            let norm = if nlen > 1e-6 {
                [n[0] / nlen, n[1] / nlen, n[2] / nlen]
            } else {
                [0.0, 1.0, 0.0]
            };
            self.vertices[i].norm = norm;

            let t = t_acc[i];
            let ndott = norm[0] * t[0] + norm[1] * t[1] + norm[2] * t[2];
            let mut ortho = [
                t[0] - norm[0] * ndott,
                t[1] - norm[1] * ndott,
                t[2] - norm[2] * ndott,
            ];
            let tlen = (ortho[0] * ortho[0] + ortho[1] * ortho[1] + ortho[2] * ortho[2]).sqrt();
            if tlen > 1e-6 {
                ortho[0] /= tlen;
                ortho[1] /= tlen;
                ortho[2] /= tlen;
                let c = [
                    norm[1] * ortho[2] - norm[2] * ortho[1],
                    norm[2] * ortho[0] - norm[0] * ortho[2],
                    norm[0] * ortho[1] - norm[1] * ortho[0],
                ];
                let sign = if c[0] * b_acc[i][0] + c[1] * b_acc[i][1] + c[2] * b_acc[i][2] < 0.0 {
                    -1.0
                } else {
                    1.0
                };
                self.vertices[i].tangent = [ortho[0], ortho[1], ortho[2], sign];
            } else {
                let up = if norm[1].abs() < 0.95 { [0.0, 1.0, 0.0] } else { [1.0, 0.0, 0.0] };
                let c = [
                    up[1] * norm[2] - up[2] * norm[1],
                    up[2] * norm[0] - up[0] * norm[2],
                    up[0] * norm[1] - up[1] * norm[0],
                ];
                let clen = (c[0] * c[0] + c[1] * c[1] + c[2] * c[2]).sqrt().max(1e-6);
                self.vertices[i].tangent = [c[0] / clen, c[1] / clen, c[2] / clen, 1.0];
            }
        }
    }

    pub fn evaluate_morph_weights(&self, weights: &BTreeMap<String, f32>) -> Vec<GlbVertex> {
        let mut out = self.vertices.clone();
        for target in &self.morph_targets {
            let weight = weights.get(&target.name).copied().unwrap_or(0.0).clamp(0.0, 1.0);
            if weight == 0.0 {
                continue;
            }
            for (i, vertex) in out.iter_mut().enumerate() {
                if let Some(delta) = target.pos_deltas.get(i) {
                    vertex.pos[0] += delta[0] * weight;
                    vertex.pos[1] += delta[1] * weight;
                    vertex.pos[2] += delta[2] * weight;
                }
            }
        }
        out
    }

    pub fn to_glb_bytes(&self) -> Vec<u8> {
        let nv = self.vertices.len();
        let mut bin = Vec::with_capacity(nv * 72 + self.indices.len() * 4);
        let mut buffer_views = Vec::new();
        let mut accessors = Vec::new();

        let mut add_view = |off: usize, len: usize, target: Option<u32>| -> usize {
            let idx = buffer_views.len();
            buffer_views.push(GltfBufferView {
                buffer: 0,
                byte_offset: off,
                byte_length: len,
                target,
                byte_stride: None,
            });
            idx
        };

        // Indices (34963 = ELEMENT_ARRAY_BUFFER, 5125 = UNSIGNED_INT)
        let (idx_off, idx_len) = push_u32_slice(&mut bin, &self.indices);
        let idx_bv = add_view(idx_off, idx_len, Some(34963));
        let idx_acc = accessors.len();
        accessors.push(GltfAccessor {
            buffer_view: Some(idx_bv),
            byte_offset: 0,
            component_type: 5125,
            count: self.indices.len(),
            acc_type: "SCALAR".to_string(),
            min: None,
            max: None,
            sparse: None,
        });

        let mut pos_flat = Vec::with_capacity(nv * 3);
        let mut norm_flat = Vec::with_capacity(nv * 3);
        let mut tan_flat = Vec::with_capacity(nv * 4);
        let mut uv_flat = Vec::with_capacity(nv * 2);
        let mut joints_flat = Vec::with_capacity(nv * 4);
        let mut weights_flat = Vec::with_capacity(nv * 4);

        let mut min_p = [f32::MAX; 3];
        let mut max_p = [f32::MIN; 3];
        for v in &self.vertices {
            for k in 0..3 {
                min_p[k] = min_p[k].min(v.pos[k]);
                max_p[k] = max_p[k].max(v.pos[k]);
            }
            pos_flat.extend_from_slice(&v.pos);
            norm_flat.extend_from_slice(&v.norm);
            tan_flat.extend_from_slice(&v.tangent);
            uv_flat.extend_from_slice(&v.uv);
            joints_flat.extend_from_slice(&v.joints);
            weights_flat.extend_from_slice(&v.weights);
        }
        if nv == 0 {
            min_p = [0.0; 3];
            max_p = [0.0; 3];
        }

        let mut attributes = BTreeMap::new();

        let (po, pl) = push_f32_slice(&mut bin, &pos_flat);
        let pbv = add_view(po, pl, Some(34962));
        attributes.insert("POSITION".to_string(), accessors.len());
        accessors.push(GltfAccessor {
            buffer_view: Some(pbv),
            byte_offset: 0,
            component_type: 5126,
            count: nv,
            acc_type: "VEC3".to_string(),
            min: Some(min_p.to_vec()),
            max: Some(max_p.to_vec()),
            sparse: None,
        });

        let (no, nl) = push_f32_slice(&mut bin, &norm_flat);
        let nbv = add_view(no, nl, Some(34962));
        attributes.insert("NORMAL".to_string(), accessors.len());
        accessors.push(GltfAccessor {
            buffer_view: Some(nbv),
            byte_offset: 0,
            component_type: 5126,
            count: nv,
            acc_type: "VEC3".to_string(),
            min: None,
            max: None,
            sparse: None,
        });

        let (to, tl) = push_f32_slice(&mut bin, &tan_flat);
        let tbv = add_view(to, tl, Some(34962));
        attributes.insert("TANGENT".to_string(), accessors.len());
        accessors.push(GltfAccessor {
            buffer_view: Some(tbv),
            byte_offset: 0,
            component_type: 5126,
            count: nv,
            acc_type: "VEC4".to_string(),
            min: None,
            max: None,
            sparse: None,
        });

        let (uo, ul) = push_f32_slice(&mut bin, &uv_flat);
        let ubv = add_view(uo, ul, Some(34962));
        attributes.insert("TEXCOORD_0".to_string(), accessors.len());
        accessors.push(GltfAccessor {
            buffer_view: Some(ubv),
            byte_offset: 0,
            component_type: 5126,
            count: nv,
            acc_type: "VEC2".to_string(),
            min: None,
            max: None,
            sparse: None,
        });

        let (jo, jl) = push_u16_slice(&mut bin, &joints_flat);
        let jbv = add_view(jo, jl, Some(34962));
        attributes.insert("JOINTS_0".to_string(), accessors.len());
        accessors.push(GltfAccessor {
            buffer_view: Some(jbv),
            byte_offset: 0,
            component_type: 5123,
            count: nv,
            acc_type: "VEC4".to_string(),
            min: None,
            max: None,
            sparse: None,
        });

        let (wo, wl) = push_f32_slice(&mut bin, &weights_flat);
        let wbv = add_view(wo, wl, Some(34962));
        attributes.insert("WEIGHTS_0".to_string(), accessors.len());
        accessors.push(GltfAccessor {
            buffer_view: Some(wbv),
            byte_offset: 0,
            component_type: 5126,
            count: nv,
            acc_type: "VEC4".to_string(),
            min: None,
            max: None,
            sparse: None,
        });

        let mut targets = Vec::new();
        let mut target_names = Vec::new();
        for mt in &self.morph_targets {
            if mt.pos_deltas.len() != nv {
                continue;
            }
            let mut flat = Vec::with_capacity(nv * 3);
            for d in &mt.pos_deltas {
                flat.extend_from_slice(d);
            }
            let (mo, ml) = push_f32_slice(&mut bin, &flat);
            let mbv = add_view(mo, ml, None);
            let macc = accessors.len();
            accessors.push(GltfAccessor {
                buffer_view: Some(mbv),
                byte_offset: 0,
                component_type: 5126,
                count: nv,
                acc_type: "VEC3".to_string(),
                min: None,
                max: None,
                sparse: None,
            });
            let mut tmap = BTreeMap::new();
            tmap.insert("POSITION".to_string(), macc);
            targets.push(tmap);
            target_names.push(mt.name.clone());
        }

        while bin.len() % 4 != 0 {
            bin.push(0);
        }

        let doc = GltfDoc {
            asset: GltfAsset {
                version: "2.0".to_string(),
                generator: Some("OasisEngine".to_string()),
            },
            scene: 0,
            scenes: vec![GltfScene { nodes: vec![0] }],
            nodes: vec![GltfNode { mesh: Some(0) }],
            meshes: vec![GltfMesh {
                primitives: vec![GltfPrimitive {
                    attributes,
                    indices: idx_acc,
                    targets,
                    name: if self.parts.is_empty() {
                        None
                    } else {
                        Some(
                            serde_json::to_string(&self.parts)
                                .expect("serialize oasis mesh parts"),
                        )
                    },
                }],
                extras: if target_names.is_empty() {
                    None
                } else {
                    Some(GltfMeshExtras { target_names })
                },
            }],
            buffers: vec![GltfBuffer {
                byte_length: bin.len(),
            }],
            buffer_views,
            accessors,
        };

        let mut json_bytes = serde_json::to_vec(&doc).expect("serialize gltf json");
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

    pub fn from_glb_bytes(bytes: &[u8]) -> Result<Self, String> {
        if bytes.len() < 20 {
            return Err("GLB truncated".to_string());
        }
        let magic = u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
        let version = u32::from_le_bytes([bytes[4], bytes[5], bytes[6], bytes[7]]);
        if magic != GLB_MAGIC || version != GLB_VERSION {
            return Err("Invalid GLB header".to_string());
        }

        let mut pos = 12usize;
        let mut json_slice: Option<&[u8]> = None;
        let mut bin_slice: Option<&[u8]> = None;

        while pos + 8 <= bytes.len() {
            let chunk_len = u32::from_le_bytes([bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]]) as usize;
            let chunk_type = u32::from_le_bytes([bytes[pos + 4], bytes[pos + 5], bytes[pos + 6], bytes[pos + 7]]);
            pos += 8;
            if pos + chunk_len > bytes.len() {
                return Err("GLB chunk extends past EOF".to_string());
            }
            if chunk_type == CHUNK_JSON {
                json_slice = Some(&bytes[pos..pos + chunk_len]);
            } else if chunk_type == CHUNK_BIN {
                bin_slice = Some(&bytes[pos..pos + chunk_len]);
            }
            pos += chunk_len;
        }

        let json_raw = json_slice.ok_or("Missing GLB JSON chunk")?;
        let bin = bin_slice.ok_or("Missing GLB BIN chunk")?;
        let doc: GltfDoc = serde_json::from_slice(json_raw)
            .map_err(|e| format!("Invalid GLB JSON: {e}"))?;

        let mesh = doc.meshes.first().ok_or("GLB has no meshes")?;
        let prim = mesh.primitives.first().ok_or("GLB mesh has no primitives")?;

        let read_bv_slice = |bv_idx: usize, rel_offset: usize| -> Result<(&GltfBufferView, &[u8]), String> {
            let bv = doc.buffer_views.get(bv_idx).ok_or("BufferView OOB")?;
            let start = bv
                .byte_offset
                .checked_add(rel_offset)
                .ok_or("BufferView offset overflow")?;
            let end = bv
                .byte_offset
                .checked_add(bv.byte_length)
                .ok_or("BufferView length overflow")?;
            if end > bin.len() || start > end {
                return Err("Accessor slice OOB".to_string());
            }
            Ok((bv, &bin[start..end]))
        };

        let check_strided = |count: usize, elem_size: usize, stride: usize, len: usize| -> Result<(), String> {
            if count > 0 {
                let needed = (count - 1)
                    .checked_mul(stride)
                    .and_then(|v| v.checked_add(elem_size))
                    .ok_or("Accessor size overflow")?;
                if needed > len {
                    return Err("Accessor slice OOB".to_string());
                }
            }
            Ok(())
        };

        let read_acc = |acc_idx: usize| -> Result<(&GltfAccessor, &[u8], Option<usize>), String> {
            let acc = doc.accessors.get(acc_idx).ok_or("Accessor OOB")?;
            let bv_idx = acc.buffer_view.ok_or("Accessor missing bufferView")?;
            let (bv, bytes) = read_bv_slice(bv_idx, acc.byte_offset)?;
            Ok((acc, bytes, bv.byte_stride))
        };

        let read_vec3_f32 = |acc_idx: usize| -> Result<Vec<[f32; 3]>, String> {
            let acc = doc.accessors.get(acc_idx).ok_or("Accessor OOB")?;
            if acc.component_type != 5126 || acc.acc_type != "VEC3" {
                return Err(format!("Expected VEC3 f32 accessor at {acc_idx}"));
            }
            let mut out = vec![[0.0_f32; 3]; acc.count];
            if let Some(bv_idx) = acc.buffer_view {
                let (bv, bytes) = read_bv_slice(bv_idx, acc.byte_offset)?;
                let stride = bv.byte_stride.unwrap_or(12);
                if stride < 12 {
                    return Err("Invalid byteStride for VEC3".to_string());
                }
                check_strided(acc.count, 12, stride, bytes.len())?;
                for (i, dst) in out.iter_mut().enumerate() {
                    let o = i * stride;
                    *dst = [
                        f32::from_le_bytes(bytes[o..o + 4].try_into().unwrap()),
                        f32::from_le_bytes(bytes[o + 4..o + 8].try_into().unwrap()),
                        f32::from_le_bytes(bytes[o + 8..o + 12].try_into().unwrap()),
                    ];
                }
            }
            if let Some(sp) = &acc.sparse {
                if sp.count > 0 {
                    let (_, idx_bytes) = read_bv_slice(sp.indices.buffer_view, sp.indices.byte_offset)?;
                    let idx_step = match sp.indices.component_type {
                        5121 => 1usize,
                        5123 => 2usize,
                        5125 => 4usize,
                        other => return Err(format!("Unsupported sparse index componentType {other}")),
                    };
                    let idx_needed = sp.count.checked_mul(idx_step).ok_or("Sparse index size overflow")?;
                    if idx_needed > idx_bytes.len() {
                        return Err("Sparse indices slice OOB".to_string());
                    }
                    let (_, val_bytes) = read_bv_slice(sp.values.buffer_view, sp.values.byte_offset)?;
                    let val_needed = sp.count.checked_mul(12).ok_or("Sparse values size overflow")?;
                    if val_needed > val_bytes.len() {
                        return Err("Sparse values slice OOB".to_string());
                    }
                    for k in 0..sp.count {
                        let target_idx = match sp.indices.component_type {
                            5121 => idx_bytes[k] as usize,
                            5123 => u16::from_le_bytes(idx_bytes[k * 2..k * 2 + 2].try_into().unwrap()) as usize,
                            5125 => u32::from_le_bytes(idx_bytes[k * 4..k * 4 + 4].try_into().unwrap()) as usize,
                            _ => unreachable!(),
                        };
                        if target_idx >= out.len() {
                            return Err("Sparse accessor index OOB".to_string());
                        }
                        let vo = k * 12;
                        out[target_idx] = [
                            f32::from_le_bytes(val_bytes[vo..vo + 4].try_into().unwrap()),
                            f32::from_le_bytes(val_bytes[vo + 4..vo + 8].try_into().unwrap()),
                            f32::from_le_bytes(val_bytes[vo + 8..vo + 12].try_into().unwrap()),
                        ];
                    }
                }
            }
            Ok(out)
        };

        let (idx_acc, idx_bytes, idx_stride) = read_acc(prim.indices)?;
        let idx_elem = match idx_acc.component_type {
            5125 => 4,
            5123 => 2,
            5121 => 1,
            _ => return Err("Unsupported index componentType".to_string()),
        };
        let idx_step = idx_stride.unwrap_or(idx_elem);
        check_strided(idx_acc.count, idx_elem, idx_step, idx_bytes.len())?;
        let mut indices = Vec::with_capacity(idx_acc.count);
        for c in 0..idx_acc.count {
            let o = c * idx_step;
            let v = match idx_acc.component_type {
                5125 => u32::from_le_bytes(idx_bytes[o..o + 4].try_into().unwrap()),
                5123 => u16::from_le_bytes(idx_bytes[o..o + 2].try_into().unwrap()) as u32,
                5121 => idx_bytes[o] as u32,
                _ => unreachable!(),
            };
            indices.push(v);
        }

        let pos_idx = *prim.attributes.get("POSITION").ok_or("GLB missing POSITION")?;
        let positions = read_vec3_f32(pos_idx)?;
        let nv = positions.len();
        let mut vertices = vec![GlbVertex::default(); nv];
        for i in 0..nv {
            vertices[i].pos = positions[i];
        }

        if let Some(&n_idx) = prim.attributes.get("NORMAL") {
            let normals = read_vec3_f32(n_idx)?;
            if normals.len() != nv {
                return Err("NORMAL vertex count mismatch".to_string());
            }
            for i in 0..nv {
                vertices[i].norm = normals[i];
            }
        }
        if let Some(&t_idx) = prim.attributes.get("TANGENT") {
            let (_, tb, t_stride) = read_acc(t_idx)?;
            let stride = t_stride.unwrap_or(16);
            check_strided(nv, 16, stride, tb.len())?;
            for i in 0..nv {
                let o = i * stride;
                vertices[i].tangent = [
                    f32::from_le_bytes(tb[o..o + 4].try_into().unwrap()),
                    f32::from_le_bytes(tb[o + 4..o + 8].try_into().unwrap()),
                    f32::from_le_bytes(tb[o + 8..o + 12].try_into().unwrap()),
                    f32::from_le_bytes(tb[o + 12..o + 16].try_into().unwrap()),
                ];
            }
        }
        if let Some(&u_idx) = prim.attributes.get("TEXCOORD_0") {
            let (_, ub, u_stride) = read_acc(u_idx)?;
            let stride = u_stride.unwrap_or(8);
            check_strided(nv, 8, stride, ub.len())?;
            for i in 0..nv {
                let o = i * stride;
                vertices[i].uv = [
                    f32::from_le_bytes(ub[o..o + 4].try_into().unwrap()),
                    f32::from_le_bytes(ub[o + 4..o + 8].try_into().unwrap()),
                ];
            }
        }
        if let Some(&j_idx) = prim.attributes.get("JOINTS_0") {
            let (ja, jb, j_stride) = read_acc(j_idx)?;
            let elem = match ja.component_type {
                5123 => 8,
                5121 => 4,
                other => return Err(format!("Unsupported JOINTS_0 componentType {other}")),
            };
            let stride = j_stride.unwrap_or(elem);
            check_strided(nv, elem, stride, jb.len())?;
            for i in 0..nv {
                let o = i * stride;
                if ja.component_type == 5123 {
                    vertices[i].joints = [
                        u16::from_le_bytes(jb[o..o + 2].try_into().unwrap()),
                        u16::from_le_bytes(jb[o + 2..o + 4].try_into().unwrap()),
                        u16::from_le_bytes(jb[o + 4..o + 6].try_into().unwrap()),
                        u16::from_le_bytes(jb[o + 6..o + 8].try_into().unwrap()),
                    ];
                } else {
                    vertices[i].joints = [jb[o] as u16, jb[o + 1] as u16, jb[o + 2] as u16, jb[o + 3] as u16];
                }
            }
        }
        if let Some(&w_idx) = prim.attributes.get("WEIGHTS_0") {
            let (wa, wb, w_stride) = read_acc(w_idx)?;
            let elem = match wa.component_type {
                5126 => 16,
                5123 => 8,
                5121 => 4,
                other => return Err(format!("Unsupported WEIGHTS_0 componentType {other}")),
            };
            let stride = w_stride.unwrap_or(elem);
            check_strided(nv, elem, stride, wb.len())?;
            for i in 0..nv {
                let o = i * stride;
                vertices[i].weights = match wa.component_type {
                    5126 => [
                        f32::from_le_bytes(wb[o..o + 4].try_into().unwrap()),
                        f32::from_le_bytes(wb[o + 4..o + 8].try_into().unwrap()),
                        f32::from_le_bytes(wb[o + 8..o + 12].try_into().unwrap()),
                        f32::from_le_bytes(wb[o + 12..o + 16].try_into().unwrap()),
                    ],
                    5123 => [
                        u16::from_le_bytes(wb[o..o + 2].try_into().unwrap()) as f32 / 65535.0,
                        u16::from_le_bytes(wb[o + 2..o + 4].try_into().unwrap()) as f32 / 65535.0,
                        u16::from_le_bytes(wb[o + 4..o + 6].try_into().unwrap()) as f32 / 65535.0,
                        u16::from_le_bytes(wb[o + 6..o + 8].try_into().unwrap()) as f32 / 65535.0,
                    ],
                    5121 => [
                        wb[o] as f32 / 255.0,
                        wb[o + 1] as f32 / 255.0,
                        wb[o + 2] as f32 / 255.0,
                        wb[o + 3] as f32 / 255.0,
                    ],
                    _ => unreachable!(),
                };
            }
        }

        let target_names = mesh
            .extras
            .as_ref()
            .map(|e| e.target_names.clone())
            .unwrap_or_default();
        let mut morph_targets = Vec::new();
        for (ti, tmap) in prim.targets.iter().enumerate() {
            if let Some(&mp_acc) = tmap.get("POSITION") {
                let deltas = read_vec3_f32(mp_acc)?;
                if deltas.len() != nv {
                    return Err(format!("Morph target {ti} vertex count mismatch"));
                }
                let name = target_names
                    .get(ti)
                    .cloned()
                    .unwrap_or_else(|| format!("target_{ti}"));
                morph_targets.push(MorphTarget {
                    name,
                    pos_deltas: deltas,
                });
            }
        }

        let needs_frame = !prim.attributes.contains_key("NORMAL") || !prim.attributes.contains_key("TANGENT");
        let parts = prim
            .name
            .as_ref()
            .and_then(|n| serde_json::from_str::<Vec<GlbMeshPart>>(n).ok())
            .unwrap_or_default();
        let mut out = Self {
            vertices,
            indices,
            morph_targets,
            parts,
        };
        if needs_frame {
            out.compute_smooth_normals_and_tangents();
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrips_skinned_glb_with_tangents_and_morphs() {
        let mut mesh = GlbMesh {
            vertices: vec![
                GlbVertex { pos: [0.0, 0.0, 0.0], uv: [0.0, 0.0], joints: [1, 2, 0, 0], weights: [0.75, 0.25, 0.0, 0.0], ..Default::default() },
                GlbVertex { pos: [1.0, 0.0, 0.0], uv: [1.0, 0.0], joints: [1, 0, 0, 0], weights: [1.0, 0.0, 0.0, 0.0], ..Default::default() },
                GlbVertex { pos: [0.0, 1.0, 0.0], uv: [0.0, 1.0], joints: [2, 0, 0, 0], weights: [1.0, 0.0, 0.0, 0.0], ..Default::default() },
            ],
            indices: vec![0, 1, 2],
            morph_targets: vec![MorphTarget {
                name: "Athletic".to_string(),
                pos_deltas: vec![[0.0, 0.0, 0.0], [0.2, 0.0, 0.0], [0.0, 0.1, 0.0]],
            }],
            parts: vec![GlbMeshPart {
                name: "test_part".to_string(),
                index_start: 0,
                index_count: 3,
            }],
        };
        mesh.compute_smooth_normals_and_tangents();
        let bytes = mesh.to_glb_bytes();
        let parsed = GlbMesh::from_glb_bytes(&bytes).unwrap();
        assert_eq!(parsed.vertices.len(), 3);
        assert_eq!(parsed.indices, vec![0, 1, 2]);
        assert_eq!(parsed.vertices[0].joints, [1, 2, 0, 0]);
        assert_eq!(parsed.morph_targets.len(), 1);
        assert_eq!(parsed.morph_targets[0].name, "Athletic");
        assert_eq!(parsed.parts.len(), 1);
        assert_eq!(parsed.parts[0].name, "test_part");
        assert_eq!((parsed.parts[0].index_start, parsed.parts[0].index_count), (0, 3));
        let morphed = parsed.evaluate_morph_weights(&BTreeMap::from([("Athletic".to_string(), 1.0)]));
        assert!((morphed[1].pos[0] - 1.2).abs() < 1e-5);
    }

    #[test]
    fn morph_weight_map_composes_independent_targets_and_clamps_weights() {
        let mesh = GlbMesh {
            parts: Vec::new(),
            vertices: vec![GlbVertex::default()],
            indices: vec![],
            morph_targets: vec![
                MorphTarget {
                    name: "ShoulderWidth".to_string(),
                    pos_deltas: vec![[0.2, 0.0, 0.0]],
                },
                MorphTarget {
                    name: "TorsoLength".to_string(),
                    pos_deltas: vec![[0.0, 0.4, 0.0]],
                },
            ],
        };
        let weights = BTreeMap::from([
            ("ShoulderWidth".to_string(), 0.5),
            ("TorsoLength".to_string(), 2.0),
        ]);
        let morphed = mesh.evaluate_morph_weights(&weights);
        assert!((morphed[0].pos[0] - 0.1).abs() < 1e-6);
        assert!((morphed[0].pos[1] - 0.4).abs() < 1e-6);
    }

    #[test]
    fn decodes_sparse_morph_target_accessors_without_buffer_view() {
        let mut bin = Vec::new();
        // bv 0: indices u16 [0, 1, 2]
        let (io, il) = push_u16_slice(&mut bin, &[0, 1, 2]);
        // bv 1: positions 3 * VEC3 f32
        let (po, pl) = push_f32_slice(&mut bin, &[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]);
        // bv 2: sparse indices u16 [1] (padded to 4 bytes)
        let (sio, sil) = push_u16_slice(&mut bin, &[1]);
        // bv 3: sparse values VEC3 f32 [0.25, -0.1, 0.05]
        let (svo, svl) = push_f32_slice(&mut bin, &[0.25, -0.1, 0.05]);
        while bin.len() % 4 != 0 {
            bin.push(0);
        }

        let doc = GltfDoc {
            asset: GltfAsset {
                version: "2.0".to_string(),
                generator: Some("SparseTest".to_string()),
            },
            scene: 0,
            scenes: vec![GltfScene { nodes: vec![0] }],
            nodes: vec![GltfNode { mesh: Some(0) }],
            meshes: vec![GltfMesh {
                primitives: vec![GltfPrimitive {
                    attributes: BTreeMap::from([("POSITION".to_string(), 1)]),
                    indices: 0,
                    targets: vec![BTreeMap::from([("POSITION".to_string(), 2)])],
                    name: None,
                }],
                extras: Some(GltfMeshExtras {
                    target_names: vec!["Lusty".to_string()],
                }),
            }],
            buffers: vec![GltfBuffer {
                byte_length: bin.len(),
            }],
            buffer_views: vec![
                GltfBufferView { buffer: 0, byte_offset: io, byte_length: il, target: Some(34963), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: po, byte_length: pl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: sio, byte_length: sil, target: None, byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: svo, byte_length: svl, target: None, byte_stride: None },
            ],
            accessors: vec![
                GltfAccessor {
                    buffer_view: Some(0),
                    byte_offset: 0,
                    component_type: 5123,
                    count: 3,
                    acc_type: "SCALAR".to_string(),
                    min: None,
                    max: None,
                    sparse: None,
                },
                GltfAccessor {
                    buffer_view: Some(1),
                    byte_offset: 0,
                    component_type: 5126,
                    count: 3,
                    acc_type: "VEC3".to_string(),
                    min: None,
                    max: None,
                    sparse: None,
                },
                GltfAccessor {
                    buffer_view: None,
                    byte_offset: 0,
                    component_type: 5126,
                    count: 3,
                    acc_type: "VEC3".to_string(),
                    min: None,
                    max: None,
                    sparse: Some(GltfAccessorSparse {
                        count: 1,
                        indices: GltfAccessorSparseIndices {
                            buffer_view: 2,
                            byte_offset: 0,
                            component_type: 5123,
                        },
                        values: GltfAccessorSparseValues {
                            buffer_view: 3,
                            byte_offset: 0,
                        },
                    }),
                },
            ],
        };

        let mut json_bytes = serde_json::to_vec(&doc).unwrap();
        while json_bytes.len() % 4 != 0 {
            json_bytes.push(0x20);
        }
        let total_len = 12 + 8 + json_bytes.len() + 8 + bin.len();
        let mut glb = Vec::with_capacity(total_len);
        glb.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        glb.extend_from_slice(&2u32.to_le_bytes());
        glb.extend_from_slice(&(total_len as u32).to_le_bytes());
        glb.extend_from_slice(&(json_bytes.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        glb.extend_from_slice(&json_bytes);
        glb.extend_from_slice(&(bin.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_BIN.to_le_bytes());
        glb.extend_from_slice(&bin);

        let parsed = GlbMesh::from_glb_bytes(&glb).expect("sparse morph GLB should parse");
        assert_eq!(parsed.morph_targets.len(), 1);
        assert_eq!(parsed.morph_targets[0].name, "Lusty");
        assert_eq!(
            parsed.morph_targets[0].pos_deltas,
            vec![[0.0, 0.0, 0.0], [0.25, -0.1, 0.05], [0.0, 0.0, 0.0]]
        );
        let morphed = parsed.evaluate_morph_weights(&BTreeMap::from([("Lusty".to_string(), 1.0)]));
        assert!((morphed[1].pos[0] - 1.25).abs() < 1e-6);
        assert!((morphed[1].pos[1] - (-0.1)).abs() < 1e-6);
        assert!((morphed[1].pos[2] - 0.05).abs() < 1e-6);
    }

    #[test]
    fn vrm_metadata_mapping_and_spring_bone_step() {
        let gltf = serde_json::json!({
            "asset": { "version": "2.0" },
            "nodes": [
                { "name": "J_Bip_C_Hips" },
                { "name": "J_Sec_Hair1_L" }
            ],
            "extensions": {
                "VRMC_vrm": {
                    "humanoid": {
                        "humanBones": {
                            "hips": { "node": 0 }
                        }
                    }
                },
                "VRMC_springBone": {
                    "springs": [{
                        "name": "HairLeft",
                        "joints": [{ "node": 1, "stiffness": 1.2, "gravityPower": 0.4, "dragForce": 0.3, "hitRadius": 0.04 }]
                    }]
                }
            }
        });
        let mut json_bytes = serde_json::to_vec(&gltf).unwrap();
        while json_bytes.len() % 4 != 0 {
            json_bytes.push(0x20);
        }
        let total = 12 + 8 + json_bytes.len();
        let mut vrm = Vec::with_capacity(total);
        vrm.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        vrm.extend_from_slice(&2u32.to_le_bytes());
        vrm.extend_from_slice(&(total as u32).to_le_bytes());
        vrm.extend_from_slice(&(json_bytes.len() as u32).to_le_bytes());
        vrm.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        vrm.extend_from_slice(&json_bytes);

        let meta = extract_vrm_metadata(&vrm).unwrap().expect("vrm meta");
        assert_eq!(meta.version, "1.0");
        assert_eq!(meta.humanoid_bone_map.get("J_Bip_C_Hips").map(String::as_str), Some("Pelvis"));
        assert_eq!(meta.spring_chains.len(), 1);
        assert_eq!(meta.spring_chains[0].bones, vec!["J_Sec_Hair1_L".to_string()]);

        let mut prev = BTreeMap::new();
        let mut curr = BTreeMap::new();
        step_vrm_spring_bones(&meta.spring_chains, &mut prev, &mut curr, [2.0, 0.0, 0.0], 0.016);
        let tip = curr.get("J_Sec_Hair1_L").expect("tip updated");
        assert!(tip[0] < 0.0, "forward velocity should trail spring bone backwards");
    }
}
