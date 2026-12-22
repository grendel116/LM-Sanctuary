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
    pub norm_deltas: Option<Vec<[f32; 3]>>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct GlbSkinJoint {
    pub name: String,
    pub ancestor_names: Vec<String>,
    pub inverse_bind_matrix: Option<[f32; 16]>,
    pub rest_world_matrix: [f32; 16],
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
    pub skin_joints: Vec<GlbSkinJoint>,
    pub skin_remapped: bool,
    pub attach_socket: Option<String>,
    pub physics_mode: Option<String>,
    pub use_skin_pigment: Option<bool>,
    pub base_color_factor: Option<[f32; 4]>,
    pub metallic_factor: Option<f32>,
    pub roughness_factor: Option<f32>,
    pub cloth_sim: Option<crate::records::ClothSimConfig>,
    pub cloth_pin_mask: Option<Vec<bool>>,
    pub local_skeleton: Option<crate::skeleton::CompiledSkeleton>,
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

#[derive(Debug, Clone, serde::Serialize)]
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    material: Option<usize>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    targets: Vec<BTreeMap<String, usize>>,
    /// Oasis material-part name, carries through GLB round-trips.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfMeshExtras {
    #[serde(rename = "targetNames", default, skip_serializing_if = "Vec::is_empty")]
    target_names: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    use_skin_pigment: Option<bool>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfPbrMetallicRoughness {
    #[serde(rename = "baseColorFactor", default, skip_serializing_if = "Option::is_none")]
    base_color_factor: Option<[f32; 4]>,
    #[serde(rename = "metallicFactor", default, skip_serializing_if = "Option::is_none")]
    metallic_factor: Option<f32>,
    #[serde(rename = "roughnessFactor", default, skip_serializing_if = "Option::is_none")]
    roughness_factor: Option<f32>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfMaterialExtras {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    use_skin_pigment: Option<bool>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfMaterial {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    #[serde(rename = "pbrMetallicRoughness", default, skip_serializing_if = "Option::is_none")]
    pbr_metallic_roughness: Option<GltfPbrMetallicRoughness>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extras: Option<GltfMaterialExtras>,
}

#[derive(Serialize, Deserialize)]
struct GltfMesh {
    primitives: Vec<GltfPrimitive>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extras: Option<GltfMeshExtras>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfNode {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    children: Vec<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    mesh: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    skin: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    translation: Option<[f32; 3]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    rotation: Option<[f32; 4]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    scale: Option<[f32; 3]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    matrix: Option<[f32; 16]>,
}

#[derive(Serialize, Deserialize)]
struct GltfSkin {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    name: Option<String>,
    joints: Vec<usize>,
    #[serde(rename = "inverseBindMatrices", default, skip_serializing_if = "Option::is_none")]
    inverse_bind_matrices: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    skeleton: Option<usize>,
}

#[derive(Serialize, Deserialize)]
struct GltfScene {
    nodes: Vec<usize>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfAttachmentMeta {
    #[serde(default)]
    attach_socket: Option<String>,
    #[serde(default)]
    physics_mode: Option<String>,
    #[serde(default)]
    use_skin_pigment: Option<bool>,
    #[serde(default)]
    cloth_sim: Option<crate::records::ClothSimConfig>,
}

#[derive(Serialize, Deserialize, Default)]
struct GltfDocExtras {
    #[serde(default)]
    oasis_attachment: Option<GltfAttachmentMeta>,
    #[serde(default)]
    attach_socket: Option<String>,
    #[serde(default)]
    physics_mode: Option<String>,
    #[serde(default)]
    use_skin_pigment: Option<bool>,
    #[serde(default)]
    cloth_sim: Option<crate::records::ClothSimConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    cloth_pin_mask_b64: Option<String>,
}

fn encode_lsb_bitset_b64(bits: &[bool]) -> String {
    const B64: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut raw = vec![0u8; bits.len().div_ceil(8)];
    for (i, &flag) in bits.iter().enumerate() {
        if flag {
            raw[i / 8] |= 1u8 << (i % 8);
        }
    }
    let mut out = String::with_capacity(raw.len().div_ceil(3) * 4);
    for chunk in raw.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let v = (b0 << 16) | (b1 << 8) | b2;
        out.push(B64[((v >> 18) & 0x3f) as usize] as char);
        out.push(B64[((v >> 12) & 0x3f) as usize] as char);
        out.push(if chunk.len() > 1 { B64[((v >> 6) & 0x3f) as usize] as char } else { '=' });
        out.push(if chunk.len() > 2 { B64[(v & 0x3f) as usize] as char } else { '=' });
    }
    out
}

fn decode_lsb_bitset_b64(s: &str, vert_count: usize) -> Option<Vec<bool>> {
    let mut raw = Vec::with_capacity((s.len() / 4) * 3);
    let mut quad = [0u32; 4];
    let mut qlen = 0usize;
    let mut pad = 0usize;
    for ch in s.bytes() {
        if ch.is_ascii_whitespace() {
            continue;
        }
        let val = match ch {
            b'A'..=b'Z' => (ch - b'A') as u32,
            b'a'..=b'z' => (ch - b'a' + 26) as u32,
            b'0'..=b'9' => (ch - b'0' + 52) as u32,
            b'+' => 62,
            b'/' => 63,
            b'=' => {
                pad += 1;
                0
            }
            _ => return None,
        };
        quad[qlen] = val;
        qlen += 1;
        if qlen == 4 {
            let v = (quad[0] << 18) | (quad[1] << 12) | (quad[2] << 6) | quad[3];
            raw.push(((v >> 16) & 0xff) as u8);
            if pad < 2 {
                raw.push(((v >> 8) & 0xff) as u8);
            }
            if pad < 1 {
                raw.push((v & 0xff) as u8);
            }
            qlen = 0;
            pad = 0;
        }
    }
    let need_bytes = vert_count.div_ceil(8);
    if raw.len() < need_bytes {
        return None;
    }
    Some((0..vert_count).map(|i| ((raw[i / 8] >> (i % 8)) & 1) != 0).collect())
}

#[derive(Serialize, Deserialize)]
struct GltfDoc {
    asset: GltfAsset,
    #[serde(default)]
    scene: usize,
    scenes: Vec<GltfScene>,
    nodes: Vec<GltfNode>,
    meshes: Vec<GltfMesh>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    materials: Vec<GltfMaterial>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    skins: Vec<GltfSkin>,
    buffers: Vec<GltfBuffer>,
    #[serde(rename = "bufferViews")]
    buffer_views: Vec<GltfBufferView>,
    accessors: Vec<GltfAccessor>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extras: Option<GltfDocExtras>,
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

            let area = 0.5 * (fn_[0] * fn_[0] + fn_[1] * fn_[1] + fn_[2] * fn_[2]).sqrt();
            let du1 = uv1[0] - uv0[0];
            let dv1 = uv1[1] - uv0[1];
            let du2 = uv2[0] - uv0[0];
            let dv2 = uv2[1] - uv0[1];
            let det = du1 * dv2 - du2 * dv1;
            if det.abs() > 1e-10 && area > 1e-10 {
                let sgn = det.signum();
                let mut tan = [
                    (e1[0] * dv2 - e2[0] * dv1) * sgn,
                    (e1[1] * dv2 - e2[1] * dv1) * sgn,
                    (e1[2] * dv2 - e2[2] * dv1) * sgn,
                ];
                let mut bitan = [
                    (e2[0] * du1 - e1[0] * du2) * sgn,
                    (e2[1] * du1 - e1[1] * du2) * sgn,
                    (e2[2] * du1 - e1[2] * du2) * sgn,
                ];
                let tlen = (tan[0] * tan[0] + tan[1] * tan[1] + tan[2] * tan[2]).sqrt();
                let blen = (bitan[0] * bitan[0] + bitan[1] * bitan[1] + bitan[2] * bitan[2]).sqrt();
                if tlen > 1e-8 && blen > 1e-8 {
                    let wt_t = area / tlen;
                    let wt_b = area / blen;
                    tan = [tan[0] * wt_t, tan[1] * wt_t, tan[2] * wt_t];
                    bitan = [bitan[0] * wt_b, bitan[1] * wt_b, bitan[2] * wt_b];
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

    /// Compute UV tangents orthogonalized to existing vertex normals without overwriting welded normals.
    pub fn compute_tangents_preserving_normals(&mut self) {
        let nv = self.vertices.len();
        if nv == 0 {
            return;
        }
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
            let area = 0.5 * (fn_[0] * fn_[0] + fn_[1] * fn_[1] + fn_[2] * fn_[2]).sqrt();
            let du1 = uv1[0] - uv0[0];
            let dv1 = uv1[1] - uv0[1];
            let du2 = uv2[0] - uv0[0];
            let dv2 = uv2[1] - uv0[1];
            let det = du1 * dv2 - du2 * dv1;
            if det.abs() > 1e-10 && area > 1e-10 {
                let sgn = det.signum();
                let mut tan = [
                    (e1[0] * dv2 - e2[0] * dv1) * sgn,
                    (e1[1] * dv2 - e2[1] * dv1) * sgn,
                    (e1[2] * dv2 - e2[2] * dv1) * sgn,
                ];
                let mut bitan = [
                    (e2[0] * du1 - e1[0] * du2) * sgn,
                    (e2[1] * du1 - e1[1] * du2) * sgn,
                    (e2[2] * du1 - e1[2] * du2) * sgn,
                ];
                let tlen = (tan[0] * tan[0] + tan[1] * tan[1] + tan[2] * tan[2]).sqrt();
                let blen = (bitan[0] * bitan[0] + bitan[1] * bitan[1] + bitan[2] * bitan[2]).sqrt();
                if tlen > 1e-8 && blen > 1e-8 {
                    let wt_t = area / tlen;
                    let wt_b = area / blen;
                    tan = [tan[0] * wt_t, tan[1] * wt_t, tan[2] * wt_t];
                    bitan = [bitan[0] * wt_b, bitan[1] * wt_b, bitan[2] * wt_b];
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
        }
        for i in 0..nv {
            let n = self.vertices[i].norm;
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

    pub fn effective_morph_weight(&self, target_name: &str, weights: &BTreeMap<String, f32>) -> f32 {
        let w_female = weights.get("female").copied().unwrap_or(0.0).clamp(0.0, 1.0);
        let has_target = |name: &str| self.morph_targets.iter().any(|t| t.name == name);
        match target_name {
            "slim" if has_target("female_slim") => {
                (1.0 - w_female) * weights.get("slim").copied().unwrap_or(0.0).clamp(0.0, 1.0)
            }
            "muscular" if has_target("female_muscular") => {
                (1.0 - w_female) * weights.get("muscular").copied().unwrap_or(0.0).clamp(0.0, 1.0)
            }
            "large" if has_target("female_large") => {
                (1.0 - w_female) * weights.get("large").copied().unwrap_or(0.0).clamp(0.0, 1.0)
            }
            "female_slim" => {
                let base_w = weights.get("slim").copied().unwrap_or(0.0).clamp(0.0, 1.0);
                let direct_w = weights.get("female_slim").copied().unwrap_or(0.0).clamp(0.0, 1.0);
                (w_female * base_w + direct_w).clamp(0.0, 1.0)
            }
            "female_muscular" => {
                let base_w = weights.get("muscular").copied().unwrap_or(0.0).clamp(0.0, 1.0);
                let direct_w = weights.get("female_muscular").copied().unwrap_or(0.0).clamp(0.0, 1.0);
                (w_female * base_w + direct_w).clamp(0.0, 1.0)
            }
            "female_large" => {
                let base_w = weights.get("large").copied().unwrap_or(0.0).clamp(0.0, 1.0);
                let direct_w = weights.get("female_large").copied().unwrap_or(0.0).clamp(0.0, 1.0);
                (w_female * base_w + direct_w).clamp(0.0, 1.0)
            }
            _ => weights.get(target_name).copied().unwrap_or(0.0).clamp(0.0, 1.0),
        }
    }

    pub fn evaluate_morph_weights(&self, weights: &BTreeMap<String, f32>) -> Vec<GlbVertex> {
        let mut out = self.vertices.clone();
        let mut any_pos_applied = false;
        let mut any_missing_norm_deltas = false;

        for target in &self.morph_targets {
            let weight = self.effective_morph_weight(&target.name, weights);
            if weight == 0.0 {
                continue;
            }
            any_pos_applied = true;
            for (i, vertex) in out.iter_mut().enumerate() {
                if let Some(delta) = target.pos_deltas.get(i) {
                    vertex.pos[0] += delta[0] * weight;
                    vertex.pos[1] += delta[1] * weight;
                    vertex.pos[2] += delta[2] * weight;
                }
            }
            if let Some(nd) = &target.norm_deltas {
                for (i, vertex) in out.iter_mut().enumerate() {
                    if let Some(dn) = nd.get(i) {
                        vertex.norm[0] += dn[0] * weight;
                        vertex.norm[1] += dn[1] * weight;
                        vertex.norm[2] += dn[2] * weight;
                    }
                }
            } else {
                any_missing_norm_deltas = true;
            }
        }

        if any_pos_applied && any_missing_norm_deltas {
            let nv = out.len();
            let mut n_acc = vec![[0.0f32; 3]; nv];
            for tri in self.indices.chunks_exact(3) {
                let (i0, i1, i2) = (tri[0] as usize, tri[1] as usize, tri[2] as usize);
                if i0 >= nv || i1 >= nv || i2 >= nv {
                    continue;
                }
                let p0 = out[i0].pos;
                let p1 = out[i1].pos;
                let p2 = out[i2].pos;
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
            }
            for (i, v) in out.iter_mut().enumerate() {
                let len = (n_acc[i][0] * n_acc[i][0] + n_acc[i][1] * n_acc[i][1] + n_acc[i][2] * n_acc[i][2]).sqrt();
                if len > 1e-6 {
                    v.norm = [n_acc[i][0] / len, n_acc[i][1] / len, n_acc[i][2] / len];
                } else {
                    let old_len = (v.norm[0] * v.norm[0] + v.norm[1] * v.norm[1] + v.norm[2] * v.norm[2]).sqrt();
                    if old_len > 1e-6 {
                        v.norm = [v.norm[0] / old_len, v.norm[1] / old_len, v.norm[2] / old_len];
                    }
                }
                Self::reorthogonalize_tangent(v);
            }
        } else if any_pos_applied {
            for v in &mut out {
                let nlen = (v.norm[0] * v.norm[0] + v.norm[1] * v.norm[1] + v.norm[2] * v.norm[2]).sqrt();
                if nlen > 1e-6 {
                    v.norm = [v.norm[0] / nlen, v.norm[1] / nlen, v.norm[2] / nlen];
                }
                Self::reorthogonalize_tangent(v);
            }
        }
        out
    }

    fn reorthogonalize_tangent(v: &mut GlbVertex) {
        let n = v.norm;
        let t = [v.tangent[0], v.tangent[1], v.tangent[2]];
        let ndott = n[0] * t[0] + n[1] * t[1] + n[2] * t[2];
        let mut ortho = [t[0] - n[0] * ndott, t[1] - n[1] * ndott, t[2] - n[2] * ndott];
        let tlen = (ortho[0] * ortho[0] + ortho[1] * ortho[1] + ortho[2] * ortho[2]).sqrt();
        if tlen > 1e-6 {
            ortho[0] /= tlen;
            ortho[1] /= tlen;
            ortho[2] /= tlen;
            v.tangent = [ortho[0], ortho[1], ortho[2], v.tangent[3]];
        }
    }

    pub fn remap_skin_to_skeleton(&mut self, skel: &crate::skeleton::CompiledSkeleton) {
        if self.skin_remapped || self.skin_joints.is_empty() {
            return;
        }
        // Socket-mounted sub-rigged attachments preserve their local joint indices (0..K-1)
        // instead of collapsing into the humanoid skeleton palette.
        if self.attach_socket.is_some() {
            self.skin_remapped = true;
            return;
        }
        let mut old_to_new: Vec<u16> = Vec::with_capacity(self.skin_joints.len());
        let mut align_mats: Vec<[f32; 16]> = Vec::with_capacity(self.skin_joints.len());
        let mut needs_bind_align = false;
        let id = crate::skeleton::mat4_identity();

        for j in &self.skin_joints {
            let mapped = skel
                .bone_index(&j.name)
                .or_else(|| j.ancestor_names.iter().find_map(|a| skel.bone_index(a)))
                .unwrap_or(0);
            old_to_new.push(mapped as u16);

            let align = match j.inverse_bind_matrix {
                Some(ibm) => crate::skeleton::mat4_mul(&j.rest_world_matrix, &ibm),
                None => id,
            };
            if align.iter().zip(id.iter()).any(|(a, b)| (a - b).abs() > 1e-4) {
                needs_bind_align = true;
            }
            align_mats.push(align);
        }

        if needs_bind_align {
            let transform_point = |m: &[f32; 16], p: [f32; 3]| -> [f32; 3] {
                [
                    m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
                    m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
                    m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
                ]
            };
            let transform_dir = |m: &[f32; 16], d: [f32; 3]| -> [f32; 3] {
                [
                    m[0] * d[0] + m[4] * d[1] + m[8] * d[2],
                    m[1] * d[0] + m[5] * d[1] + m[9] * d[2],
                    m[2] * d[0] + m[6] * d[1] + m[10] * d[2],
                ]
            };
            let mut v_mats: Vec<[f32; 16]> = Vec::with_capacity(self.vertices.len());
            for v in &mut self.vertices {
                let mut m_bind = [0.0f32; 16];
                let mut w_sum = 0.0f32;
                for slot in 0..4 {
                    let w = v.weights[slot];
                    let ji = v.joints[slot] as usize;
                    if w > 0.0 && ji < align_mats.len() {
                        w_sum += w;
                        for k in 0..16 {
                            m_bind[k] += align_mats[ji][k] * w;
                        }
                    }
                }
                if w_sum <= 1e-6 {
                    m_bind = id;
                } else if (w_sum - 1.0).abs() > 1e-4 {
                    for k in 0..16 {
                        m_bind[k] /= w_sum;
                    }
                }
                v.pos = transform_point(&m_bind, v.pos);
                let n = transform_dir(&m_bind, v.norm);
                let nlen = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
                if nlen > 1e-6 {
                    v.norm = [n[0] / nlen, n[1] / nlen, n[2] / nlen];
                }
                let t3 = transform_dir(&m_bind, [v.tangent[0], v.tangent[1], v.tangent[2]]);
                let tlen = (t3[0] * t3[0] + t3[1] * t3[1] + t3[2] * t3[2]).sqrt();
                if tlen > 1e-6 {
                    v.tangent = [t3[0] / tlen, t3[1] / tlen, t3[2] / tlen, v.tangent[3]];
                }
                Self::reorthogonalize_tangent(v);
                v_mats.push(m_bind);
            }
            for mt in &mut self.morph_targets {
                for (vi, d) in mt.pos_deltas.iter_mut().enumerate() {
                    if let Some(m_bind) = v_mats.get(vi) {
                        *d = transform_dir(m_bind, *d);
                    }
                }
                if let Some(nd) = &mut mt.norm_deltas {
                    for (vi, d) in nd.iter_mut().enumerate() {
                        if let Some(m_bind) = v_mats.get(vi) {
                            *d = transform_dir(m_bind, *d);
                        }
                    }
                }
            }
        }

        for v in &mut self.vertices {
            let mut accum: Vec<(u16, f32)> = Vec::with_capacity(4);
            for slot in 0..4 {
                let w = v.weights[slot];
                if w <= 0.0 {
                    continue;
                }
                let new_j = old_to_new.get(v.joints[slot] as usize).copied().unwrap_or(0);
                if let Some(entry) = accum.iter_mut().find(|(j, _)| *j == new_j) {
                    entry.1 += w;
                } else {
                    accum.push((new_j, w));
                }
            }
            accum.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
            accum.truncate(4);
            let total: f32 = accum.iter().map(|(_, w)| *w).sum();
            if total <= 1e-6 {
                v.joints = [0, 0, 0, 0];
                v.weights = [1.0, 0.0, 0.0, 0.0];
            } else {
                let mut new_j = [0u16; 4];
                let mut new_w = [0.0f32; 4];
                for (slot, (ji, w)) in accum.into_iter().enumerate() {
                    new_j[slot] = ji;
                    new_w[slot] = w / total;
                }
                v.joints = new_j;
                v.weights = new_w;
            }
        }
        self.skin_remapped = true;
    }

    pub fn from_glb_bytes_for_skeleton(
        bytes: &[u8],
        skel: &crate::skeleton::CompiledSkeleton,
    ) -> Result<Self, String> {
        let mut mesh = Self::from_glb_bytes(bytes)?;
        mesh.remap_skin_to_skeleton(skel);
        Ok(mesh)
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
            if let Some(nd) = &mt.norm_deltas {
                if nd.len() == nv {
                    let mut nflat = Vec::with_capacity(nv * 3);
                    for d in nd {
                        nflat.extend_from_slice(d);
                    }
                    let (no, nl) = push_f32_slice(&mut bin, &nflat);
                    let nbv = add_view(no, nl, None);
                    let nacc = accessors.len();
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
                    tmap.insert("NORMAL".to_string(), nacc);
                }
            }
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
            nodes: vec![GltfNode {
                mesh: Some(0),
                ..Default::default()
            }],
            meshes: vec![GltfMesh {
                primitives: vec![GltfPrimitive {
                    attributes,
                    indices: idx_acc,
                    material: None,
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
                extras: if target_names.is_empty() && self.use_skin_pigment.is_none() {
                    None
                } else {
                    Some(GltfMeshExtras {
                        target_names,
                        use_skin_pigment: self.use_skin_pigment,
                    })
                },
            }],
            materials: Vec::new(),
            skins: Vec::new(),
            buffers: vec![GltfBuffer {
                byte_length: bin.len(),
            }],
            buffer_views,
            accessors,
            extras: if self.attach_socket.is_some()
                || self.use_skin_pigment.is_some()
                || self.cloth_sim.is_some()
                || self.cloth_pin_mask.is_some()
            {
                Some(GltfDocExtras {
                    oasis_attachment: self.attach_socket.as_ref().map(|s| GltfAttachmentMeta {
                        attach_socket: Some(s.clone()),
                        physics_mode: self.physics_mode.clone(),
                        use_skin_pigment: self.use_skin_pigment,
                        cloth_sim: None,
                    }),
                    use_skin_pigment: if self.attach_socket.is_none() {
                        self.use_skin_pigment
                    } else {
                        None
                    },
                    cloth_sim: self.cloth_sim.clone(),
                    cloth_pin_mask_b64: self.cloth_pin_mask.as_deref().map(encode_lsb_bitset_b64),
                    ..Default::default()
                })
            } else {
                None
            },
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
                let norm_deltas = if let Some(&mn_acc) = tmap.get("NORMAL") {
                    let nd = read_vec3_f32(mn_acc)?;
                    if nd.len() != nv {
                        return Err(format!("Morph target {ti} normal delta count mismatch"));
                    }
                    Some(nd)
                } else {
                    None
                };
                let name = target_names
                    .get(ti)
                    .cloned()
                    .unwrap_or_else(|| format!("target_{ti}"));
                morph_targets.push(MorphTarget {
                    name,
                    pos_deltas: deltas,
                    norm_deltas,
                });
            }
        }

        let skin_idx = doc
            .nodes
            .iter()
            .find_map(|n| {
                if n.mesh == Some(0) {
                    n.skin
                } else {
                    None
                }
            })
            .or_else(|| (!doc.skins.is_empty()).then_some(0));

        let mut skin_joints = Vec::new();
        if let Some(si) = skin_idx {
            if let Some(skin) = doc.skins.get(si) {
                let mut parent_of: BTreeMap<usize, usize> = BTreeMap::new();
                for (pi, n) in doc.nodes.iter().enumerate() {
                    for &ci in &n.children {
                        parent_of.insert(ci, pi);
                    }
                }
                let node_local_mat4 = |n: &GltfNode| -> [f32; 16] {
                    if let Some(m) = n.matrix {
                        return m;
                    }
                    let pos = n.translation.unwrap_or([0.0, 0.0, 0.0]);
                    let rot = n
                        .rotation
                        .map(crate::skeleton::quat_normalize)
                        .unwrap_or_else(crate::skeleton::quat_identity);
                    let scale = n.scale.unwrap_or([1.0, 1.0, 1.0]);
                    crate::skeleton::mat4_from_trs(pos, rot, scale)
                };
                let mut world_cache: BTreeMap<usize, [f32; 16]> = BTreeMap::new();
                let mut node_world = |ni: usize| -> [f32; 16] {
                    let mut chain = Vec::new();
                    let mut cur = Some(ni);
                    let mut depth = 0usize;
                    while let Some(idx) = cur {
                        if world_cache.contains_key(&idx) || depth > doc.nodes.len() {
                            break;
                        }
                        chain.push(idx);
                        cur = parent_of.get(&idx).copied();
                        depth += 1;
                    }
                    let mut acc = cur
                        .and_then(|c| world_cache.get(&c).copied())
                        .unwrap_or_else(crate::skeleton::mat4_identity);
                    for &idx in chain.iter().rev() {
                        if let Some(n) = doc.nodes.get(idx) {
                            acc = crate::skeleton::mat4_mul(&acc, &node_local_mat4(n));
                        }
                        world_cache.insert(idx, acc);
                    }
                    acc
                };

                let mut ibms: Option<Vec<[f32; 16]>> = None;
                if let Some(ibm_acc_idx) = skin.inverse_bind_matrices {
                    let acc = doc.accessors.get(ibm_acc_idx).ok_or("Skin IBM accessor OOB")?;
                    if acc.component_type != 5126 || acc.acc_type != "MAT4" {
                        return Err(format!(
                            "Unsupported Skin IBM accessor type {}/{}",
                            acc.component_type, acc.acc_type
                        ));
                    }
                    if let Some(bv_idx) = acc.buffer_view {
                        let (bv, bytes) = read_bv_slice(bv_idx, acc.byte_offset)?;
                        let stride = bv.byte_stride.unwrap_or(64);
                        if stride < 64 {
                            return Err("Invalid byteStride for Skin IBM MAT4".to_string());
                        }
                        check_strided(acc.count, 64, stride, bytes.len())?;
                        let mut mats = Vec::with_capacity(acc.count);
                        for k in 0..acc.count {
                            let o = k * stride;
                            let mut m = [0.0f32; 16];
                            for j in 0..16 {
                                m[j] = f32::from_le_bytes(
                                    bytes[o + j * 4..o + j * 4 + 4].try_into().unwrap(),
                                );
                            }
                            mats.push(m);
                        }
                        ibms = Some(mats);
                    }
                }

                for (ji, &ni) in skin.joints.iter().enumerate() {
                    let name = doc
                        .nodes
                        .get(ni)
                        .and_then(|n| n.name.clone())
                        .unwrap_or_default();
                    let mut ancestor_names = Vec::new();
                    let mut cur = parent_of.get(&ni).copied();
                    let mut depth = 0usize;
                    while let Some(pi) = cur {
                        if depth > doc.nodes.len() {
                            break;
                        }
                        if let Some(pname) = doc.nodes.get(pi).and_then(|n| n.name.clone()) {
                            if !pname.is_empty() {
                                ancestor_names.push(pname);
                            }
                        }
                        cur = parent_of.get(&pi).copied();
                        depth += 1;
                    }
                    let rest_world_matrix = node_world(ni);
                    let inverse_bind_matrix = ibms.as_ref().and_then(|m| m.get(ji).copied());
                    skin_joints.push(GlbSkinJoint {
                        name,
                        ancestor_names,
                        inverse_bind_matrix,
                        rest_world_matrix,
                    });
                }
            }
        }

        let has_normals = prim.attributes.contains_key("NORMAL");
        let has_tangents = prim.attributes.contains_key("TANGENT");
        let parts = prim
            .name
            .as_ref()
            .and_then(|n| serde_json::from_str::<Vec<GlbMeshPart>>(n).ok())
            .unwrap_or_default();
        let att_meta = doc.extras.as_ref().and_then(|e| e.oasis_attachment.as_ref());
        let attach_socket = att_meta
            .and_then(|m| m.attach_socket.as_deref())
            .or_else(|| doc.extras.as_ref().and_then(|e| e.attach_socket.as_deref()))
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let physics_mode = att_meta
            .and_then(|m| m.physics_mode.as_deref())
            .or_else(|| doc.extras.as_ref().and_then(|e| e.physics_mode.as_deref()))
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let prim_mat = prim
            .material
            .and_then(|mi| doc.materials.get(mi))
            .or_else(|| doc.materials.first());
        let use_skin_pigment = att_meta
            .and_then(|m| m.use_skin_pigment)
            .or_else(|| doc.extras.as_ref().and_then(|e| e.use_skin_pigment))
            .or_else(|| mesh.extras.as_ref().and_then(|e| e.use_skin_pigment))
            .or_else(|| prim_mat.and_then(|m| m.extras.as_ref()).and_then(|e| e.use_skin_pigment));
        let pbr = prim_mat.and_then(|m| m.pbr_metallic_roughness.as_ref());
        let base_color_factor = pbr.and_then(|p| p.base_color_factor);
        let metallic_factor = pbr.and_then(|p| p.metallic_factor);
        let roughness_factor = pbr.and_then(|p| p.roughness_factor);
        let cloth_sim = doc
            .extras
            .as_ref()
            .and_then(|e| e.cloth_sim.clone())
            .or_else(|| att_meta.and_then(|m| m.cloth_sim.clone()));
        let cloth_pin_mask = doc
            .extras
            .as_ref()
            .and_then(|e| e.cloth_pin_mask_b64.as_deref())
            .and_then(|b64| decode_lsb_bitset_b64(b64, vertices.len()));
        let local_skeleton = if attach_socket.is_some() && !skin_joints.is_empty() {
            crate::skeleton::SkeletonDef::from_glb_bytes(bytes)
                .ok()
                .and_then(|d| crate::skeleton::CompiledSkeleton::from_def(&d).ok())
        } else {
            None
        };
        let mut out = Self {
            vertices,
            indices,
            morph_targets,
            parts,
            skin_joints,
            skin_remapped: false,
            attach_socket,
            physics_mode,
            use_skin_pigment,
            base_color_factor,
            metallic_factor,
            roughness_factor,
            cloth_sim,
            cloth_pin_mask,
            local_skeleton,
        };
        if !has_normals {
            out.compute_smooth_normals_and_tangents();
        } else if !has_tangents {
            out.compute_tangents_preserving_normals();
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::skeleton::{mat4_from_quat_pos, mat4_inverse, quat_from_axis_angle, BoneDef, CompiledSkeleton, SkeletonDef};

    #[test]
    fn remaps_out_of_order_skin_joints_and_merges_leaf_weights() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.9, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.4, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("Chest".into()), rest_pos: [0.6, 0.1, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        // Build a synthetic GLB with out-of-order joints ["Hand.L", "index_01_l", "Chest", "Pelvis"]
        // where index_01_l is a child of Hand.L and has a +0.1 X bind offset baked into IBM.
        let mut bin = Vec::new();
        let verts = [
            [0.0f32, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
        ];
        let mut pos_flat = Vec::new();
        for v in &verts {
            pos_flat.extend_from_slice(v);
        }
        let (po, pl) = push_f32_slice(&mut bin, &pos_flat);
        // Vertex 0: 0.4 on old joint 0 (Hand.L) + 0.6 on old joint 1 (index_01_l -> collapses to Hand.L)
        // Vertex 1: 1.0 on old joint 2 (Chest)
        // Vertex 2: 0.5 on old joint 3 (Pelvis) + 0.5 on old joint 2 (Chest)
        let joints_flat: Vec<u16> = vec![
            0, 1, 0, 0,
            2, 0, 0, 0,
            3, 2, 0, 0,
        ];
        let (jo, jl) = push_u16_slice(&mut bin, &joints_flat);
        let weights_flat: Vec<f32> = vec![
            0.4, 0.6, 0.0, 0.0,
            1.0, 0.0, 0.0, 0.0,
            0.5, 0.5, 0.0, 0.0,
        ];
        let (wo, wl) = push_f32_slice(&mut bin, &weights_flat);
        let (io, il) = push_u16_slice(&mut bin, &[0, 1, 2]);

        // IBMs: rest_world * IBM = Identity for joints 0,2,3; for joint 1 (index_01_l) shift X by +0.1
        let rw_hand = [0.6f32, 1.4, 0.0];
        let rw_leaf = [0.7f32, 1.4, 0.0];
        let rw_chest = [0.0f32, 1.3, 0.0];
        let rw_pelvis = [0.0f32, 0.9, 0.0];
        let ibm_hand = crate::skeleton::mat4_translation([-rw_hand[0], -rw_hand[1], -rw_hand[2]]);
        let ibm_leaf = crate::skeleton::mat4_translation([-rw_leaf[0] + 0.1, -rw_leaf[1], -rw_leaf[2]]);
        let ibm_chest = crate::skeleton::mat4_translation([-rw_chest[0], -rw_chest[1], -rw_chest[2]]);
        let ibm_pelvis = crate::skeleton::mat4_translation([-rw_pelvis[0], -rw_pelvis[1], -rw_pelvis[2]]);
        let mut ibm_flat = Vec::new();
        for m in [ibm_hand, ibm_leaf, ibm_chest, ibm_pelvis] {
            ibm_flat.extend_from_slice(&m);
        }
        let (ibmo, ibml) = push_f32_slice(&mut bin, &ibm_flat);

        let mut attributes = BTreeMap::new();
        attributes.insert("POSITION".to_string(), 1);
        attributes.insert("JOINTS_0".to_string(), 2);
        attributes.insert("WEIGHTS_0".to_string(), 3);

        let doc = GltfDoc {
            asset: GltfAsset { version: "2.0".into(), generator: None },
            scene: 0,
            scenes: vec![GltfScene { nodes: vec![0, 1] }],
            nodes: vec![
                GltfNode { mesh: Some(0), skin: Some(0), ..Default::default() },
                GltfNode { name: Some("Pelvis".into()), children: vec![2], translation: Some(rw_pelvis), ..Default::default() },
                GltfNode { name: Some("Chest".into()), children: vec![3], translation: Some([0.0, 0.4, 0.0]), ..Default::default() },
                GltfNode { name: Some("Hand.L".into()), children: vec![4], translation: Some([0.6, 0.1, 0.0]), ..Default::default() },
                GltfNode { name: Some("index_01_l".into()), translation: Some([0.1, 0.0, 0.0]), ..Default::default() },
            ],
            meshes: vec![GltfMesh {
                primitives: vec![GltfPrimitive { attributes, indices: 0, material: Some(0), targets: Vec::new(), name: None }],
                extras: None,
            }],
            materials: vec![GltfMaterial {
                name: Some("Mat_Wing".into()),
                pbr_metallic_roughness: Some(GltfPbrMetallicRoughness {
                    base_color_factor: Some([1.0, 0.9, 0.8, 1.0]),
                    metallic_factor: Some(0.15),
                    roughness_factor: Some(0.42),
                }),
                extras: Some(GltfMaterialExtras { use_skin_pigment: Some(true) }),
            }],
            skins: vec![GltfSkin {
                name: Some("Armature".into()),
                joints: vec![3, 4, 2, 1],
                inverse_bind_matrices: Some(4),
                skeleton: Some(1),
            }],
            buffers: vec![GltfBuffer { byte_length: bin.len() }],
            buffer_views: vec![
                GltfBufferView { buffer: 0, byte_offset: io, byte_length: il, target: Some(34963), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: po, byte_length: pl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: jo, byte_length: jl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: wo, byte_length: wl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: ibmo, byte_length: ibml, target: None, byte_stride: None },
            ],
            accessors: vec![
                GltfAccessor { buffer_view: Some(0), byte_offset: 0, component_type: 5123, count: 3, acc_type: "SCALAR".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(1), byte_offset: 0, component_type: 5126, count: 3, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(2), byte_offset: 0, component_type: 5123, count: 3, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(3), byte_offset: 0, component_type: 5126, count: 3, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(4), byte_offset: 0, component_type: 5126, count: 4, acc_type: "MAT4".into(), min: None, max: None, sparse: None },
            ],
            extras: None,
        };
        let mut jb = serde_json::to_vec(&doc).unwrap();
        while jb.len() % 4 != 0 { jb.push(0x20); }
        let total = 12 + 8 + jb.len() + 8 + bin.len();
        let mut glb = Vec::with_capacity(total);
        glb.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        glb.extend_from_slice(&GLB_VERSION.to_le_bytes());
        glb.extend_from_slice(&(total as u32).to_le_bytes());
        glb.extend_from_slice(&(jb.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        glb.extend_from_slice(&jb);
        glb.extend_from_slice(&(bin.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_BIN.to_le_bytes());
        glb.extend_from_slice(&bin);

        let mesh = GlbMesh::from_glb_bytes_for_skeleton(&glb, &skel).unwrap();
        assert!(mesh.skin_remapped);
        // Vertex 0 collapsed Hand.L (idx 3) + index_01_l -> Hand.L (idx 3) with weight 1.0, and IBM shifted X by 0.6 * 0.1 = 0.06
        assert_eq!(mesh.vertices[0].joints[0], 3);
        assert!((mesh.vertices[0].weights[0] - 1.0).abs() < 1e-5);
        assert!((mesh.vertices[0].pos[0] - 0.06).abs() < 1e-4, "pos0.x={}", mesh.vertices[0].pos[0]);
        // Vertex 1: Chest -> idx 2
        assert_eq!(mesh.vertices[1].joints[0], 2);
        assert!((mesh.vertices[1].weights[0] - 1.0).abs() < 1e-5);
        // Vertex 2: Pelvis (1) + Chest (2)
        let jset = [mesh.vertices[2].joints[0], mesh.vertices[2].joints[1]];
        assert!(jset.contains(&1) && jset.contains(&2));
        let wsum: f32 = mesh.vertices[2].weights.iter().sum();
        assert!((wsum - 1.0).abs() < 1e-5);

        let _ = (mat4_from_quat_pos, mat4_inverse, quat_from_axis_angle);
    }

    #[test]
    fn evaluate_morph_weights_applies_normal_deltas_and_recomputes_when_absent() {
        let base_verts = vec![
            GlbVertex { pos: [0.0, 0.0, 0.0], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [1.0, 0.0, 0.0], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [0.0, 0.0, -1.0], norm: [0.0, 1.0, 0.0], ..Default::default() },
        ];
        // Case 1: POSITION-only morph tilts vertex 2 upward (+Y) -> recomputed normal must tilt toward -Z
        let mesh_pos_only = GlbMesh {
            vertices: base_verts.clone(),
            indices: vec![0, 1, 2],
            morph_targets: vec![MorphTarget {
                name: "muscular".into(),
                pos_deltas: vec![[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
                norm_deltas: None,
            }],
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: false,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        let mut weights = BTreeMap::new();
        weights.insert("muscular".to_string(), 1.0);
        let morphed = mesh_pos_only.evaluate_morph_weights(&weights);
        let inv_sqrt2 = std::f32::consts::FRAC_1_SQRT_2;
        assert!((morphed[0].norm[1] - inv_sqrt2).abs() < 1e-4, "norm={:?}", morphed[0].norm);
        assert!((morphed[0].norm[2] - inv_sqrt2).abs() < 1e-4 || (morphed[0].norm[2] + inv_sqrt2).abs() < 1e-4);

        // Case 2: Explicit NORMAL deltas are blended and normalized
        let mesh_with_norm = GlbMesh {
            vertices: base_verts,
            indices: vec![0, 1, 2],
            morph_targets: vec![MorphTarget {
                name: "slim".into(),
                pos_deltas: vec![[0.0, 0.0, 0.0]; 3],
                norm_deltas: Some(vec![[1.0, 0.0, 0.0]; 3]),
            }],
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: false,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        let mut w2 = BTreeMap::new();
        w2.insert("slim".to_string(), 1.0);
        let morphed2 = mesh_with_norm.evaluate_morph_weights(&w2);
        assert!((morphed2[0].norm[0] - inv_sqrt2).abs() < 1e-4);
        assert!((morphed2[0].norm[1] - inv_sqrt2).abs() < 1e-4);
    }

    #[test]
    fn compute_smooth_normals_and_tangents_ignores_degenerate_uv_slivers() {
        // Two clean unit quads' tris aligned along +X/+Z with +X tangent, plus one near-degenerate UV sliver pointing -Y.
        let mut mesh = GlbMesh {
            vertices: vec![
                GlbVertex { pos: [0.0, 0.0, 0.0], uv: [0.0, 0.0], ..Default::default() },
                GlbVertex { pos: [1.0, 0.0, 0.0], uv: [1.0, 0.0], ..Default::default() },
                GlbVertex { pos: [0.0, 0.0, -1.0], uv: [0.0, 1.0], ..Default::default() },
                // Sliver neighbor sharing vertex 0 with tiny reversed UV det (~2e-7)
                GlbVertex { pos: [0.0, 0.01, 0.0], uv: [0.0, 0.0001], ..Default::default() },
                GlbVertex { pos: [0.0, -0.01, 0.002], uv: [-0.002, 0.0], ..Default::default() },
            ],
            indices: vec![0, 1, 2, 0, 3, 4],
            morph_targets: Vec::new(),
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: false,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        mesh.compute_smooth_normals_and_tangents();
        for v in &mesh.vertices {
            let tlen = (v.tangent[0] * v.tangent[0] + v.tangent[1] * v.tangent[1] + v.tangent[2] * v.tangent[2]).sqrt();
            assert!(tlen.is_finite() && (tlen - 1.0).abs() < 1e-4, "non-unit tangent: {:?}", v.tangent);
        }
        // Vertex 0 must keep its tangent dominated by the clean large triangle (+X), NOT overwhelmed by 1/det sliver.
        assert!(mesh.vertices[0].tangent[0] > 0.95, "v0 tangent={:?}", mesh.vertices[0].tangent);
    }

    #[test]
    fn evaluate_morph_weights_blends_gender_conditioned_macros_with_fallback() {
        let base_verts = vec![
            GlbVertex { pos: [0.0, 0.0, 0.0], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [1.0, 0.0, 0.0], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [0.0, 0.0, -1.0], norm: [0.0, 1.0, 0.0], ..Default::default() },
        ];
        // Mesh with gender-conditioned female_muscular target
        let mesh = GlbMesh {
            vertices: base_verts.clone(),
            indices: vec![0, 1, 2],
            morph_targets: vec![
                MorphTarget { name: "female".into(), pos_deltas: vec![[0.0, 1.0, 0.0]; 3], norm_deltas: None },
                MorphTarget { name: "muscular".into(), pos_deltas: vec![[2.0, 0.0, 0.0]; 3], norm_deltas: None },
                MorphTarget { name: "female_muscular".into(), pos_deltas: vec![[0.0, 0.0, 4.0]; 3], norm_deltas: None },
            ],
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: false,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        // Male (female=0, muscular=1) -> +2.0 X only
        let w_m = BTreeMap::from([("muscular".to_string(), 1.0)]);
        let vm = mesh.evaluate_morph_weights(&w_m);
        assert!((vm[0].pos[0] - 2.0).abs() < 1e-5 && vm[0].pos[2].abs() < 1e-5);

        // Female (female=1, muscular=1) -> +1.0 Y (female) + 4.0 Z (female_muscular), 0.0 X (no male muscular bleed!)
        let w_f = BTreeMap::from([("female".to_string(), 1.0), ("muscular".to_string(), 1.0)]);
        let vf = mesh.evaluate_morph_weights(&w_f);
        assert!(vf[0].pos[0].abs() < 1e-5 && (vf[0].pos[1] - 1.0).abs() < 1e-5 && (vf[0].pos[2] - 4.0).abs() < 1e-5);

        // Blend (female=0.5, muscular=1) -> +1.0 X, +0.5 Y, +2.0 Z
        let w_mid = BTreeMap::from([("female".to_string(), 0.5), ("muscular".to_string(), 1.0)]);
        let vmid = mesh.evaluate_morph_weights(&w_mid);
        assert!((vmid[0].pos[0] - 1.0).abs() < 1e-5 && (vmid[0].pos[1] - 0.5).abs() < 1e-5 && (vmid[0].pos[2] - 2.0).abs() < 1e-5);

        // Legacy fallback when female_muscular is absent -> full muscular (+2.0 X) even when female=1.0
        let legacy = GlbMesh {
            vertices: base_verts,
            indices: vec![0, 1, 2],
            morph_targets: vec![
                MorphTarget { name: "female".into(), pos_deltas: vec![[0.0, 1.0, 0.0]; 3], norm_deltas: None },
                MorphTarget { name: "muscular".into(), pos_deltas: vec![[2.0, 0.0, 0.0]; 3], norm_deltas: None },
            ],
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: false,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        let vl = legacy.evaluate_morph_weights(&w_f);
        assert!((vl[0].pos[0] - 2.0).abs() < 1e-5 && (vl[0].pos[1] - 1.0).abs() < 1e-5);
    }

    #[test]
    fn split_collar_seam_preserves_zero_pos_and_sub_quarter_deg_normal_across_morphs() {
        // Synthetic 8-segment welded vertical cylinder split at collar ring y=1.50 into body (y=1.2..1.5) & head (y=1.5..1.8)
        let n_seg = 8usize;
        let mut make_ring = |y: f32, r: f32| -> Vec<[f32; 3]> {
            (0..n_seg)
                .map(|k| {
                    let a = std::f32::consts::TAU * (k as f32) / (n_seg as f32);
                    [r * a.cos(), y, r * a.sin()]
                })
                .collect()
        };
        let b_bot = make_ring(1.20, 0.12);
        let seam = make_ring(1.50, 0.08);
        let h_top = make_ring(1.80, 0.09);

        // Unified welded normals on Basis (radial + slight slope matching combined cylinder)
        let mut u_pos = Vec::new();
        u_pos.extend_from_slice(&b_bot);
        u_pos.extend_from_slice(&seam);
        u_pos.extend_from_slice(&h_top);
        let mut u_idx = Vec::new();
        for k in 0..n_seg {
            let kn = (k + 1) % n_seg;
            u_idx.extend_from_slice(&[k as u32, kn as u32, (n_seg + kn) as u32, k as u32, (n_seg + kn) as u32, (n_seg + k) as u32]);
            u_idx.extend_from_slice(&[(n_seg + k) as u32, (n_seg + kn) as u32, (2 * n_seg + kn) as u32, (n_seg + k) as u32, (2 * n_seg + kn) as u32, (2 * n_seg + k) as u32]);
        }
        let compute_norms = |pts: &[[f32; 3]]| -> Vec<[f32; 3]> {
            let mut acc = vec![[0.0f32; 3]; pts.len()];
            for tri in u_idx.chunks_exact(3) {
                let (i0, i1, i2) = (tri[0] as usize, tri[1] as usize, tri[2] as usize);
                let e1 = [pts[i1][0] - pts[i0][0], pts[i1][1] - pts[i0][1], pts[i1][2] - pts[i0][2]];
                let e2 = [pts[i2][0] - pts[i0][0], pts[i2][1] - pts[i0][1], pts[i2][2] - pts[i0][2]];
                let fn_ = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]];
                for &idx in &[i0, i1, i2] {
                    acc[idx][0] += fn_[0]; acc[idx][1] += fn_[1]; acc[idx][2] += fn_[2];
                }
            }
            acc.into_iter().map(|n| {
                let l = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt().max(1e-6);
                [n[0] / l, n[1] / l, n[2] / l]
            }).collect()
        };
        let n_basis = compute_norms(&u_pos);

        // Build morph targets: female shifts seam; muscular/large/female_muscular/female_large lock seam to 0 delta
        let morph_defs: Vec<(&str, Vec<[f32; 3]>)> = vec![
            ("female", u_pos.iter().enumerate().map(|(i, p)| if i < n_seg { [p[0]*0.9, p[1], p[2]*0.9] } else if i < 2*n_seg { [p[0]*0.92, p[1]-0.01, p[2]*0.92] } else { [p[0]*0.94, p[1]-0.01, p[2]*0.94] }).collect()),
            ("muscular", u_pos.iter().enumerate().map(|(i, p)| if i < n_seg { [p[0]*1.25, p[1], p[2]*1.25] } else { *p }).collect()),
            ("large", u_pos.iter().enumerate().map(|(i, p)| if i < n_seg { [p[0]*1.32, p[1], p[2]*1.32] } else { *p }).collect()),
            ("female_muscular", u_pos.iter().enumerate().map(|(i, p)| if i < n_seg { [p[0]*1.15, p[1], p[2]*1.15] } else { *p }).collect()),
            ("female_large", u_pos.iter().enumerate().map(|(i, p)| if i < n_seg { [p[0]*1.22, p[1], p[2]*1.22] } else { *p }).collect()),
        ];

        let mut b_verts: Vec<GlbVertex> = (0..2*n_seg).map(|i| GlbVertex { pos: u_pos[i], norm: n_basis[i], ..Default::default() }).collect();
        let mut h_verts: Vec<GlbVertex> = (n_seg..3*n_seg).map(|i| GlbVertex { pos: u_pos[i], norm: n_basis[i], ..Default::default() }).collect();
        let mut b_idx = Vec::new();
        let mut h_idx = Vec::new();
        for k in 0..n_seg {
            let kn = (k + 1) % n_seg;
            b_idx.extend_from_slice(&[k as u32, kn as u32, (n_seg + kn) as u32, k as u32, (n_seg + kn) as u32, (n_seg + k) as u32]);
            h_idx.extend_from_slice(&[k as u32, kn as u32, (n_seg + kn) as u32, k as u32, (n_seg + kn) as u32, (n_seg + k) as u32]);
        }
        let mut b_targets = Vec::new();
        let mut h_targets = Vec::new();
        for (mname, mpos) in &morph_defs {
            let mn = compute_norms(mpos);
            let dp: Vec<[f32; 3]> = mpos.iter().zip(u_pos.iter()).map(|(a, b)| [a[0]-b[0], a[1]-b[1], a[2]-b[2]]).collect();
            let dn: Vec<[f32; 3]> = mn.iter().zip(n_basis.iter()).map(|(a, b)| [a[0]-b[0], a[1]-b[1], a[2]-b[2]]).collect();
            b_targets.push(MorphTarget { name: (*mname).into(), pos_deltas: dp[0..2*n_seg].to_vec(), norm_deltas: Some(dn[0..2*n_seg].to_vec()) });
            h_targets.push(MorphTarget { name: (*mname).into(), pos_deltas: dp[n_seg..3*n_seg].to_vec(), norm_deltas: Some(dn[n_seg..3*n_seg].to_vec()) });
        }
        for v in &mut b_verts { v.uv = [v.pos[0] + 0.5, v.pos[1]]; }
        for v in &mut h_verts { v.uv = [v.pos[0] + 0.5, v.pos[1]]; }

        let body_rt = GlbMesh::from_glb_bytes(&GlbMesh { vertices: b_verts, indices: b_idx, morph_targets: b_targets, parts: vec![], skin_joints: vec![], skin_remapped: false, attach_socket: None, physics_mode: None, use_skin_pigment: None, base_color_factor: None, metallic_factor: None, roughness_factor: None, cloth_sim: None, cloth_pin_mask: None, local_skeleton: None }.to_glb_bytes()).unwrap();
        let head_rt = GlbMesh::from_glb_bytes(&GlbMesh { vertices: h_verts, indices: h_idx, morph_targets: h_targets, parts: vec![], skin_joints: vec![], skin_remapped: false, attach_socket: None, physics_mode: None, use_skin_pigment: None, base_color_factor: None, metallic_factor: None, roughness_factor: None, cloth_sim: None, cloth_pin_mask: None, local_skeleton: None }.to_glb_bytes()).unwrap();

        let states: Vec<(&str, BTreeMap<String, f32>)> = vec![
            ("Basis", BTreeMap::new()),
            ("female", BTreeMap::from([("female".into(), 1.0)])),
            ("muscular", BTreeMap::from([("muscular".into(), 1.0)])),
            ("large", BTreeMap::from([("large".into(), 1.0)])),
            ("female+muscular", BTreeMap::from([("female".into(), 1.0), ("muscular".into(), 1.0)])),
            ("female+large", BTreeMap::from([("female".into(), 1.0), ("large".into(), 1.0)])),
        ];
        for (sname, w) in states {
            let bv = body_rt.evaluate_morph_weights(&w);
            let hv = head_rt.evaluate_morph_weights(&w);
            for k in 0..n_seg {
                let bp = bv[n_seg + k].pos;
                let hp = hv[k].pos;
                let pos_err = ((bp[0]-hp[0]).powi(2) + (bp[1]-hp[1]).powi(2) + (bp[2]-hp[2]).powi(2)).sqrt();
                assert!(pos_err < 1e-6, "{sname} seam vert {k} pos_err={pos_err}");
                let bn = bv[n_seg + k].norm;
                let hn = hv[k].norm;
                let dot = (bn[0]*hn[0] + bn[1]*hn[1] + bn[2]*hn[2]).clamp(-1.0, 1.0);
                let ang_deg = dot.acos().to_degrees();
                assert!(ang_deg < 0.25, "{sname} seam vert {k} normal_angle_err={ang_deg:.4} deg");
            }
        }
    }

    #[test]
    fn preserves_local_sub_rig_on_socket_attachment() {
        let actor_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Root".into()), rest_pos: [0.0, 1.2, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let mut bin = Vec::new();
        let (po, pl) = push_f32_slice(&mut bin, &[0.0, 0.0, 0.0, 0.2, 0.0, 0.0, 0.0, 0.2, 0.0]);
        let (jo, jl) = push_u16_slice(&mut bin, &[0, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0]);
        let (wo, wl) = push_f32_slice(&mut bin, &[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]);
        let (io, il) = push_u16_slice(&mut bin, &[0, 1, 2]);
        let mut ibm_flat = Vec::new();
        for wp in [[0.0, 0.0, 0.0], [0.1, 0.0, 0.0], [0.25, 0.0, 0.0]] {
            ibm_flat.extend_from_slice(&crate::skeleton::mat4_translation([-wp[0], -wp[1], -wp[2]]));
        }
        let (ibmo, ibml) = push_f32_slice(&mut bin, &ibm_flat);
        let mut attributes = BTreeMap::new();
        attributes.insert("POSITION".to_string(), 1);
        attributes.insert("JOINTS_0".to_string(), 2);
        attributes.insert("WEIGHTS_0".to_string(), 3);
        let doc = GltfDoc {
            asset: GltfAsset { version: "2.0".into(), generator: None },
            scene: 0,
            scenes: vec![GltfScene { nodes: vec![0, 1] }],
            nodes: vec![
                GltfNode { mesh: Some(0), skin: Some(0), ..Default::default() },
                GltfNode { name: Some("WingMount".into()), children: vec![2], translation: Some([0.0, 0.0, 0.0]), ..Default::default() },
                GltfNode { name: Some("WingRoot.L".into()), children: vec![3], translation: Some([0.1, 0.0, 0.0]), ..Default::default() },
                GltfNode { name: Some("WingTip.L".into()), translation: Some([0.15, 0.0, 0.0]), ..Default::default() },
            ],
            meshes: vec![GltfMesh {
                primitives: vec![GltfPrimitive { attributes, indices: 0, material: Some(0), targets: Vec::new(), name: None }],
                extras: None,
            }],
            materials: vec![GltfMaterial {
                name: Some("Mat_Wing".into()),
                pbr_metallic_roughness: Some(GltfPbrMetallicRoughness {
                    base_color_factor: Some([1.0, 0.9, 0.8, 1.0]),
                    metallic_factor: Some(0.15),
                    roughness_factor: Some(0.42),
                }),
                extras: Some(GltfMaterialExtras { use_skin_pigment: Some(true) }),
            }],
            skins: vec![GltfSkin {
                name: Some("WingRig".into()),
                joints: vec![1, 2, 3],
                inverse_bind_matrices: Some(4),
                skeleton: Some(1),
            }],
            buffers: vec![GltfBuffer { byte_length: bin.len() }],
            buffer_views: vec![
                GltfBufferView { buffer: 0, byte_offset: io, byte_length: il, target: Some(34963), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: po, byte_length: pl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: jo, byte_length: jl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: wo, byte_length: wl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: ibmo, byte_length: ibml, target: None, byte_stride: None },
            ],
            accessors: vec![
                GltfAccessor { buffer_view: Some(0), byte_offset: 0, component_type: 5123, count: 3, acc_type: "SCALAR".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(1), byte_offset: 0, component_type: 5126, count: 3, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(2), byte_offset: 0, component_type: 5123, count: 3, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(3), byte_offset: 0, component_type: 5126, count: 3, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(4), byte_offset: 0, component_type: 5126, count: 3, acc_type: "MAT4".into(), min: None, max: None, sparse: None },
            ],
            extras: Some(GltfDocExtras {
                oasis_attachment: Some(GltfAttachmentMeta {
                    attach_socket: Some("back_mount".into()),
                    physics_mode: Some("wings".into()),
                    use_skin_pigment: Some(true),
                    cloth_sim: None,
                }),
                ..Default::default()
            }),
        };
        let mut jb = serde_json::to_vec(&doc).unwrap();
        while jb.len() % 4 != 0 { jb.push(0x20); }
        let total = 12 + 8 + jb.len() + 8 + bin.len();
        let mut glb = Vec::with_capacity(total);
        glb.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        glb.extend_from_slice(&GLB_VERSION.to_le_bytes());
        glb.extend_from_slice(&(total as u32).to_le_bytes());
        glb.extend_from_slice(&(jb.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        glb.extend_from_slice(&jb);
        glb.extend_from_slice(&(bin.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_BIN.to_le_bytes());
        glb.extend_from_slice(&bin);

        let att = GlbMesh::from_glb_bytes_for_skeleton(&glb, &actor_skel).unwrap();
        assert_eq!(att.attach_socket.as_deref(), Some("back_mount"));
        assert_eq!(att.physics_mode.as_deref(), Some("wings"));
        assert_eq!(att.use_skin_pigment, Some(true));
        assert_eq!(att.base_color_factor, Some([1.0, 0.9, 0.8, 1.0]));
        assert_eq!(att.metallic_factor, Some(0.15));
        assert_eq!(att.roughness_factor, Some(0.42));
        let lskel = att.local_skeleton.as_ref().expect("local_skeleton present");
        assert_eq!(lskel.names, vec!["WingMount", "WingRoot.L", "WingTip.L"]);
        assert_eq!(att.vertices[0].joints[0], 0);
        assert_eq!(att.vertices[1].joints[0], 1);
        assert_eq!(att.vertices[2].joints[0], 2);
    }

    #[test]
    fn skinned_glb_from_bytes_deforms_hand_vertices_under_animation() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef {
                    name: "Root".into(),
                    parent: None,
                    rest_pos: [0.0, 0.0, 0.0],
                },
                BoneDef {
                    name: "UpperArm.L".into(),
                    parent: Some("Root".into()),
                    rest_pos: [0.2, 1.4, 0.0],
                },
                BoneDef {
                    name: "Hand.L".into(),
                    parent: Some("UpperArm.L".into()),
                    rest_pos: [0.5, 0.0, 0.0],
                },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let mut bin = Vec::new();
        // Hand-weighted vertex sits out along +X in T-pose at [0.7, 1.4, 0.0]
        let (po, pl) = push_f32_slice(&mut bin, &[0.0, 0.0, 0.0, 0.2, 1.4, 0.0, 0.7, 1.4, 0.0]);
        let (jo, jl) = push_u16_slice(&mut bin, &[0, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0]);
        let (wo, wl) = push_f32_slice(&mut bin, &[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]);
        let (io, il) = push_u16_slice(&mut bin, &[0, 1, 2]);
        let mut ibm_flat = Vec::new();
        for wp in [[0.0, 0.0, 0.0], [0.2, 1.4, 0.0], [0.7, 1.4, 0.0]] {
            ibm_flat.extend_from_slice(&crate::skeleton::mat4_translation([-wp[0], -wp[1], -wp[2]]));
        }
        let (ibmo, ibml) = push_f32_slice(&mut bin, &ibm_flat);
        let mut attributes = BTreeMap::new();
        attributes.insert("POSITION".to_string(), 1);
        attributes.insert("JOINTS_0".to_string(), 2);
        attributes.insert("WEIGHTS_0".to_string(), 3);
        let doc = GltfDoc {
            asset: GltfAsset { version: "2.0".into(), generator: None },
            scene: 0,
            scenes: vec![GltfScene { nodes: vec![0, 1] }],
            nodes: vec![
                GltfNode { mesh: Some(0), skin: Some(0), ..Default::default() },
                GltfNode { name: Some("Root".into()), children: vec![2], translation: Some([0.0, 0.0, 0.0]), ..Default::default() },
                GltfNode { name: Some("UpperArm.L".into()), children: vec![3], translation: Some([0.2, 1.4, 0.0]), ..Default::default() },
                GltfNode { name: Some("Hand.L".into()), translation: Some([0.5, 0.0, 0.0]), ..Default::default() },
            ],
            meshes: vec![GltfMesh {
                primitives: vec![GltfPrimitive { attributes, indices: 0, material: Some(0), targets: Vec::new(), name: None }],
                extras: None,
            }],
            materials: vec![GltfMaterial {
                name: Some("Mat_Wing".into()),
                pbr_metallic_roughness: Some(GltfPbrMetallicRoughness {
                    base_color_factor: Some([1.0, 0.9, 0.8, 1.0]),
                    metallic_factor: Some(0.15),
                    roughness_factor: Some(0.42),
                }),
                extras: Some(GltfMaterialExtras { use_skin_pigment: Some(true) }),
            }],
            skins: vec![GltfSkin {
                name: Some("ArmRig".into()),
                joints: vec![1, 2, 3],
                inverse_bind_matrices: Some(4),
                skeleton: Some(1),
            }],
            buffers: vec![GltfBuffer { byte_length: bin.len() }],
            buffer_views: vec![
                GltfBufferView { buffer: 0, byte_offset: io, byte_length: il, target: Some(34963), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: po, byte_length: pl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: jo, byte_length: jl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: wo, byte_length: wl, target: Some(34962), byte_stride: None },
                GltfBufferView { buffer: 0, byte_offset: ibmo, byte_length: ibml, target: None, byte_stride: None },
            ],
            accessors: vec![
                GltfAccessor { buffer_view: Some(0), byte_offset: 0, component_type: 5123, count: 3, acc_type: "SCALAR".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(1), byte_offset: 0, component_type: 5126, count: 3, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(2), byte_offset: 0, component_type: 5123, count: 3, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(3), byte_offset: 0, component_type: 5126, count: 3, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                GltfAccessor { buffer_view: Some(4), byte_offset: 0, component_type: 5126, count: 3, acc_type: "MAT4".into(), min: None, max: None, sparse: None },
            ],
            extras: None,
        };
        let mut jb = serde_json::to_vec(&doc).unwrap();
        while jb.len() % 4 != 0 { jb.push(0x20); }
        let total = 12 + 8 + jb.len() + 8 + bin.len();
        let mut glb = Vec::with_capacity(total);
        glb.extend_from_slice(&GLB_MAGIC.to_le_bytes());
        glb.extend_from_slice(&GLB_VERSION.to_le_bytes());
        glb.extend_from_slice(&(total as u32).to_le_bytes());
        glb.extend_from_slice(&(jb.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_JSON.to_le_bytes());
        glb.extend_from_slice(&jb);
        glb.extend_from_slice(&(bin.len() as u32).to_le_bytes());
        glb.extend_from_slice(&CHUNK_BIN.to_le_bytes());
        glb.extend_from_slice(&bin);

        let mesh = GlbMesh::from_glb_bytes_for_skeleton(&glb, &skel).unwrap();
        assert!(!mesh.skin_joints.is_empty() && mesh.skin_remapped);
        assert!(mesh.vertices[2].weights[0] > 0.99);

        let mut tracks = BTreeMap::new();
        tracks.insert(
            "UpperArm.L".to_string(),
            vec![
                crate::skeleton::BoneKeyframe {
                    time_s: 0.0,
                    rot_deg: [0.0, 0.0, -70.0],
                    rot_quat: None,
                    pos_offset: [0.0; 3],
                },
                crate::skeleton::BoneKeyframe {
                    time_s: 1.0,
                    rot_deg: [0.0, 0.0, -70.0],
                    rot_quat: None,
                    pos_offset: [0.0; 3],
                },
            ],
        );
        let clip = crate::skeleton::AnimationClip {
            schema_version: 1,
            name: "lower_arm".into(),
            duration_s: 1.0,
            looping: true,
            tracks,
        };
        let pal = skel.evaluate_palette(Some(&clip), 0.5);
        let m = pal[mesh.vertices[2].joints[0] as usize];
        let p = mesh.vertices[2].pos;
        let q = [
            m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
            m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
            m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
        ];
        let disp = ((q[0] - p[0]).powi(2) + (q[1] - p[1]).powi(2) + (q[2] - p[2]).powi(2)).sqrt();
        assert!(disp > 0.15, "Expected >0.15m hand displacement, got {disp}");
    }

    #[test]
    fn collar_seam_zero_gap_and_smooth_normals_under_extreme_morph_and_twist() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Spine1".into(), parent: Some("Root".into()), rest_pos: [0.0, 1.15, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine1".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Neck".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.22, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Neck".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Clavicle.L".into(), parent: Some("Chest".into()), rest_pos: [0.04, 0.18, 0.0] },
                BoneDef { name: "Clavicle.R".into(), parent: Some("Chest".into()), rest_pos: [-0.04, 0.18, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let make_part = |y_rings: [f32; 2], radii: [f32; 2], is_head: bool| -> Vec<u8> {
            let n_seg = 8usize;
            let mut pos = Vec::new();
            let mut nrm = Vec::new();
            let mut joints = Vec::new();
            let mut weights = Vec::new();
            let mut d_fem = Vec::new();
            let mut d_mus = Vec::new();
            let mut dn_zero = Vec::new();
            for (ri, &y) in y_rings.iter().enumerate() {
                let r = radii[ri];
                for k in 0..n_seg {
                    let a = (k as f32) * std::f32::consts::TAU / (n_seg as f32);
                    let (ca, sa) = (a.cos(), a.sin());
                    pos.extend_from_slice(&[r * ca, y, r * sa]);
                    nrm.extend_from_slice(&[ca, 0.15, sa]);
                    let len = (ca * ca + 0.0225 + sa * sa).sqrt();
                    let n_len = nrm.len();
                    nrm[n_len - 3] /= len;
                    nrm[n_len - 2] /= len;
                    nrm[n_len - 1] /= len;

                    // Seam ring sits at (y_rings[1] for body, y_rings[0] for head) with bit-identical Chest/Neck/Clavicle weights
                    let is_seam = (is_head && ri == 0) || (!is_head && ri == 1);
                    let clav = if ca >= 0.0 { 5u16 } else { 6u16 }; // Clavicle.L / .R
                    if is_seam {
                        joints.extend_from_slice(&[2, 3, clav, 4]);
                        weights.extend_from_slice(&[0.40, 0.35, 0.15, 0.10]);
                    } else if is_head {
                        joints.extend_from_slice(&[4, 3, 0, 0]);
                        weights.extend_from_slice(&[0.80, 0.20, 0.0, 0.0]);
                    } else {
                        joints.extend_from_slice(&[2, clav, 1, 0]);
                        weights.extend_from_slice(&[0.70, 0.20, 0.10, 0.0]);
                    }
                    let df_scale = if is_seam { -0.012 } else if is_head { -0.010 } else { -0.015 };
                    let dm_scale = if is_seam { 0.014 } else if is_head { 0.011 } else { 0.018 };
                    d_fem.extend_from_slice(&[ca * df_scale, 0.0, sa * df_scale]);
                    d_mus.extend_from_slice(&[ca * dm_scale, 0.0, sa * dm_scale]);
                    dn_zero.extend_from_slice(&[0.0f32, 0.0, 0.0]);
                }
            }
            let mut idx = Vec::new();
            for k in 0..n_seg {
                let kn = (k + 1) % n_seg;
                let a0 = k as u16;
                let a1 = kn as u16;
                let b0 = (n_seg + k) as u16;
                let b1 = (n_seg + kn) as u16;
                idx.extend_from_slice(&[a0, a1, b1, a0, b1, b0]);
            }

            let mut bin = Vec::new();
            let (po, pl) = push_f32_slice(&mut bin, &pos);
            let (no, nl) = push_f32_slice(&mut bin, &nrm);
            let (jo, jl) = push_u16_slice(&mut bin, &joints);
            let (wo, wl) = push_f32_slice(&mut bin, &weights);
            let (io, il) = push_u16_slice(&mut bin, &idx);
            let (fo, fl) = push_f32_slice(&mut bin, &d_fem);
            let (mo, ml) = push_f32_slice(&mut bin, &d_mus);
            let (dno, dnl) = push_f32_slice(&mut bin, &dn_zero);
            let mut ibm_flat = Vec::new();
            for wp in &skel.rest_world_pos {
                ibm_flat.extend_from_slice(&crate::skeleton::mat4_translation([-wp[0], -wp[1], -wp[2]]));
            }
            let (ibmo, ibml) = push_f32_slice(&mut bin, &ibm_flat);

            let mut attributes = BTreeMap::new();
            attributes.insert("POSITION".to_string(), 1);
            attributes.insert("NORMAL".to_string(), 2);
            attributes.insert("JOINTS_0".to_string(), 3);
            attributes.insert("WEIGHTS_0".to_string(), 4);
            let mut t_f = BTreeMap::new();
            t_f.insert("POSITION".to_string(), 6);
            t_f.insert("NORMAL".to_string(), 8);
            let mut t_m = BTreeMap::new();
            t_m.insert("POSITION".to_string(), 7);
            t_m.insert("NORMAL".to_string(), 8);

            let doc = GltfDoc {
                asset: GltfAsset { version: "2.0".into(), generator: None },
                scene: 0,
                scenes: vec![GltfScene { nodes: vec![0, 1] }],
                nodes: vec![
                    GltfNode { mesh: Some(0), skin: Some(0), ..Default::default() },
                    GltfNode { name: Some("Root".into()), children: vec![2], translation: Some([0.0, 0.0, 0.0]), ..Default::default() },
                    GltfNode { name: Some("Spine1".into()), children: vec![3], translation: Some([0.0, 1.15, 0.0]), ..Default::default() },
                    GltfNode { name: Some("Chest".into()), children: vec![4, 5, 6], translation: Some([0.0, 0.12, 0.0]), ..Default::default() },
                    GltfNode { name: Some("Neck".into()), children: vec![7], translation: Some([0.0, 0.22, 0.0]), ..Default::default() },
                    GltfNode { name: Some("Clavicle.L".into()), translation: Some([0.04, 0.18, 0.0]), ..Default::default() },
                    GltfNode { name: Some("Clavicle.R".into()), translation: Some([-0.04, 0.18, 0.0]), ..Default::default() },
                    GltfNode { name: Some("Head".into()), translation: Some([0.0, 0.12, 0.0]), ..Default::default() },
                ],
                meshes: vec![GltfMesh {
                    primitives: vec![GltfPrimitive { attributes, indices: 0, material: None, targets: vec![t_f, t_m], name: None }],
                    extras: Some(GltfMeshExtras { target_names: vec!["female".into(), "muscular".into()], use_skin_pigment: None }),
                }],
                materials: Vec::new(),
                skins: vec![GltfSkin {
                    name: Some("Rig".into()),
                    joints: vec![1, 2, 3, 4, 7, 5, 6],
                    inverse_bind_matrices: Some(5),
                    skeleton: Some(1),
                }],
                buffers: vec![GltfBuffer { byte_length: bin.len() }],
                buffer_views: vec![
                    GltfBufferView { buffer: 0, byte_offset: io, byte_length: il, target: Some(34963), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: po, byte_length: pl, target: Some(34962), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: no, byte_length: nl, target: Some(34962), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: jo, byte_length: jl, target: Some(34962), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: wo, byte_length: wl, target: Some(34962), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: ibmo, byte_length: ibml, target: None, byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: fo, byte_length: fl, target: Some(34962), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: mo, byte_length: ml, target: Some(34962), byte_stride: None },
                    GltfBufferView { buffer: 0, byte_offset: dno, byte_length: dnl, target: Some(34962), byte_stride: None },
                ],
                accessors: vec![
                    GltfAccessor { buffer_view: Some(0), byte_offset: 0, component_type: 5123, count: idx.len(), acc_type: "SCALAR".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(1), byte_offset: 0, component_type: 5126, count: 16, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(2), byte_offset: 0, component_type: 5126, count: 16, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(3), byte_offset: 0, component_type: 5123, count: 16, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(4), byte_offset: 0, component_type: 5126, count: 16, acc_type: "VEC4".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(5), byte_offset: 0, component_type: 5126, count: 7, acc_type: "MAT4".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(6), byte_offset: 0, component_type: 5126, count: 16, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(7), byte_offset: 0, component_type: 5126, count: 16, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                    GltfAccessor { buffer_view: Some(8), byte_offset: 0, component_type: 5126, count: 16, acc_type: "VEC3".into(), min: None, max: None, sparse: None },
                ],
                extras: None,
            };
            let mut jb = serde_json::to_vec(&doc).unwrap();
            while jb.len() % 4 != 0 { jb.push(0x20); }
            let total = 12 + 8 + jb.len() + 8 + bin.len();
            let mut glb = Vec::with_capacity(total);
            glb.extend_from_slice(&GLB_MAGIC.to_le_bytes());
            glb.extend_from_slice(&GLB_VERSION.to_le_bytes());
            glb.extend_from_slice(&(total as u32).to_le_bytes());
            glb.extend_from_slice(&(jb.len() as u32).to_le_bytes());
            glb.extend_from_slice(&CHUNK_JSON.to_le_bytes());
            glb.extend_from_slice(&jb);
            glb.extend_from_slice(&(bin.len() as u32).to_le_bytes());
            glb.extend_from_slice(&CHUNK_BIN.to_le_bytes());
            glb.extend_from_slice(&bin);
            glb
        };

        let body = GlbMesh::from_glb_bytes_for_skeleton(&make_part([1.34, 1.44], [0.095, 0.068], false), &skel).unwrap();
        let head = GlbMesh::from_glb_bytes_for_skeleton(&make_part([1.44, 1.54], [0.068, 0.060], true), &skel).unwrap();

        let mut morphs = BTreeMap::new();
        morphs.insert("female".to_string(), 1.0f32);
        morphs.insert("muscular".to_string(), 0.6f32);
        let m_body = body.evaluate_morph_weights(&morphs);
        let m_head = head.evaluate_morph_weights(&morphs);

        let mut tracks = BTreeMap::new();
        for (bn, rot) in [
            ("Chest", [25.0, 20.0, 0.0]),
            ("Neck", [-30.0, 0.0, 35.0]),
            ("Clavicle.L", [0.0, 0.0, 20.0]),
            ("Clavicle.R", [0.0, 0.0, -20.0]),
        ] {
            let kf = crate::skeleton::BoneKeyframe { time_s: 0.0, rot_deg: rot, rot_quat: None, pos_offset: [0.0; 3] };
            tracks.insert(bn.to_string(), vec![kf.clone(), crate::skeleton::BoneKeyframe { time_s: 1.0, ..kf }]);
        }
        let clip = crate::skeleton::AnimationClip {
            schema_version: 1,
            name: "twist".into(),
            duration_s: 1.0,
            looping: true,
            tracks,
        };
        let pal = skel.evaluate_palette(Some(&clip), 0.5);

        let skin_pt = |v: &GlbVertex| -> [f32; 3] {
            let mut p = [0.0f32; 3];
            for k in 0..4 {
                let w = v.weights[k];
                if w <= 1e-6 { continue; }
                let m = pal[v.joints[k] as usize];
                p[0] += w * (m[0] * v.pos[0] + m[4] * v.pos[1] + m[8] * v.pos[2] + m[12]);
                p[1] += w * (m[1] * v.pos[0] + m[5] * v.pos[1] + m[9] * v.pos[2] + m[13]);
                p[2] += w * (m[2] * v.pos[0] + m[6] * v.pos[1] + m[10] * v.pos[2] + m[14]);
            }
            p
        };

        for k in 0..8 {
            let bv = &m_body[8 + k];
            let hv = &m_head[k];
            assert_eq!(bv.joints, hv.joints, "seam {k} joints mismatch");
            assert_eq!(bv.weights, hv.weights, "seam {k} weights mismatch");
            let pb = skin_pt(bv);
            let ph = skin_pt(hv);
            let gap = ((pb[0]-ph[0]).powi(2) + (pb[1]-ph[1]).powi(2) + (pb[2]-ph[2]).powi(2)).sqrt();
            assert!(gap < 1e-6, "posed+morphed seam gap {gap} >= 1e-6");
            let dot = (bv.norm[0]*hv.norm[0] + bv.norm[1]*hv.norm[1] + bv.norm[2]*hv.norm[2]).clamp(-1.0, 1.0);
            let ang = dot.acos().to_degrees();
            assert!(ang < 0.5, "morphed seam normal angle {ang} >= 0.5 deg");
        }
    }
}

