struct ShadowUniforms {
  light_vp: mat4x4<f32>,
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

fn eval_body_shader_jiggle(rest_pos: vec3<f32>, base: u32) -> vec3<f32> {
  let jm = joint_palettes[base + 126u];
  let chest_off = jm[0].xyz;
  let chest_amp = jm[0].w;
  let pelv_off = jm[1].xyz;
  let pelv_amp = jm[1].w;
  let chest_c = jm[2].xyz;
  let pelv_c = jm[3].xyz;

  let dc = rest_pos - chest_c;
  let chest_r = length(vec3<f32>(dc.x * 0.85, dc.y * 1.10, dc.z * 0.90));
  let chest_w = smoothstep(0.24, 0.06, chest_r) * smoothstep(-0.02, 0.08, dc.z + 0.06);

  let dp = rest_pos - pelv_c;
  let pelv_r = length(vec3<f32>(dp.x * 0.80, dp.y * 1.05, dp.z * 0.90));
  let pelv_w = smoothstep(0.26, 0.07, pelv_r) * (1.0 - smoothstep(0.18, 0.30, abs(dp.y)));

  let limb_pin = 1.0 - smoothstep(0.24, 0.34, abs(rest_pos.x));
  let neck_pin = smoothstep(1.52, 1.44, rest_pos.y);
  let pin = limb_pin * neck_pin;

  return (chest_off * (chest_w * chest_amp) + pelv_off * (pelv_w * pelv_amp)) * pin;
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
  var rest_p = pos;
  if (inst.skin_meta.y >= 0.0 && inst.skin_meta.w < 0.0) {
    rest_p += eval_body_shader_jiggle(pos, u32(inst.skin_meta.y));
  }
  let wp = (model * vec4<f32>((skin * vec4<f32>(rest_p, 1.0)).xyz, 1.0)).xyz;

  return shadow_u.light_vp * vec4<f32>(wp, 1.0);
}
