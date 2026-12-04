struct ShadowUniforms {
  light_vp: mat4x4<f32>,
  light_pos_radius: vec4<f32>, // xyz = light pos, w = radius_m
  shadow_params: vec4<f32>,    // x = mode (0=spot persp, 1=omni +Z paraboloid, 2=omni -Z paraboloid)
};

struct InstanceData {
  model_col0: vec4<f32>,
  model_col1: vec4<f32>,
  model_col2: vec4<f32>,
  model_col3: vec4<f32>,
  albedo_metallic: vec4<f32>,
  pbr_state: vec4<f32>,
  surface_ratios: vec4<f32>,
  extra_flags: vec4<f32>,
  skin_meta: vec4<f32>,
  elem_ratios: vec4<f32>,
};

@group(0) @binding(0) var<uniform> shadow_u: ShadowUniforms;
@group(0) @binding(1) var<storage, read> instances: array<InstanceData>;
@group(0) @binding(2) var<storage, read> joint_palettes: array<mat4x4<f32>>;

fn eval_skin_matrix(palette_offset: f32, joints: vec4<u32>, weights: vec4<f32>) -> mat4x4<f32> {
  if (palette_offset < 0.0) {
    return mat4x4<f32>(
      vec4<f32>(1.0, 0.0, 0.0, 0.0),
      vec4<f32>(0.0, 1.0, 0.0, 0.0),
      vec4<f32>(0.0, 0.0, 1.0, 0.0),
      vec4<f32>(0.0, 0.0, 0.0, 1.0),
    );
  }
  let base = u32(palette_offset);
  let w_sum = max(weights.x + weights.y + weights.z + weights.w, 0.0001);
  let w = weights / w_sum;
  return joint_palettes[base + min(joints.x, 127u)] * w.x
       + joint_palettes[base + min(joints.y, 127u)] * w.y
       + joint_palettes[base + min(joints.z, 127u)] * w.z
       + joint_palettes[base + min(joints.w, 127u)] * w.w;
}

@vertex
fn vs_main(
  @location(0) pos: vec3<f32>,
  @location(1) _norm: vec3<f32>,
  @location(2) _tangent: vec4<f32>,
  @location(3) _uv: vec2<f32>,
  @location(4) joints: vec4<u32>,
  @location(5) weights: vec4<f32>,
  @builtin(instance_index) idx: u32,
) -> @builtin(position) vec4<f32> {
  let inst = instances[idx];
  let model = mat4x4<f32>(inst.model_col0, inst.model_col1, inst.model_col2, inst.model_col3);
  let skin = eval_skin_matrix(inst.skin_meta.y, joints, weights);
  let wp = (model * vec4<f32>((skin * vec4<f32>(pos, 1.0)).xyz, 1.0)).xyz;

  if (shadow_u.shadow_params.x > 0.5) {
    var L = wp - shadow_u.light_pos_radius.xyz;
    if (shadow_u.shadow_params.x > 1.5) {
      L.z = -L.z;
    }
    let dist = length(L);
    let dir = L / max(dist, 0.0001);
    let denom = dir.z + 1.0;
    let px = dir.x / max(denom, 0.08);
    let py = dir.y / max(denom, 0.08);
    let depth = clamp(dist / max(shadow_u.light_pos_radius.w, 0.1), 0.0, 1.0);
    let clip_z = select(depth, -1.0, dir.z < -0.2);
    return vec4<f32>(px, py, clip_z, 1.0);
  }

  return shadow_u.light_vp * vec4<f32>(wp, 1.0);
}
