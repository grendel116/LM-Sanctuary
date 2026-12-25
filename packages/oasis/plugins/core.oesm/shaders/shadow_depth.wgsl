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
  let chest_r = length(vec3<f32>(dc.x * 0.80, dc.y * 1.00, dc.z * 0.85));
  let chest_w = smoothstep(0.28, 0.06, chest_r) * smoothstep(-0.04, 0.06, dc.z + 0.08);

  let dp = rest_pos - pelv_c;
  let pelv_r = length(vec3<f32>(dp.x * 0.75, dp.y * 0.95, dp.z * 0.85));
  let pelv_w = smoothstep(0.32, 0.07, pelv_r) * (1.0 - smoothstep(0.20, 0.34, abs(dp.y)));

  let neck_pin_hi = select(chest_c.y + 0.16, jm[2].w, jm[2].w > 0.5 && jm[2].w != 1.0);
  let limb_pin = 1.0 - smoothstep(0.24, 0.34, abs(rest_pos.x));
  let neck_pin = smoothstep(neck_pin_hi, neck_pin_hi - 0.08, rest_pos.y);
  let pin = limb_pin * neck_pin;

  return (chest_off * (chest_w * chest_amp) + pelv_off * (pelv_w * pelv_amp)) * pin;
}

fn eval_hair_shader_jiggle(rest_pos: vec3<f32>, base: u32, time_s: f32) -> vec3<f32> {
  let jm = joint_palettes[base + 125u];
  let h_off = jm[0].xyz * jm[0].w;
  let wind_l = jm[1].xyz;
  let flutter_amp = jm[1].w;
  let pin_hi = select(0.035, jm[2].x, abs(jm[2].x) > 0.0001);
  let tip_lo = select(-0.15, jm[2].y, abs(jm[2].y) > 0.0001);
  let t_y = smoothstep(pin_hi, tip_lo, rest_pos.y);
  let hang_w = t_y * t_y;
  let sc = rest_pos - vec3<f32>(0.0, 0.005, 0.005);
  let er = length(vec3<f32>(sc.x / 0.092, sc.y / 0.102, sc.z / 0.108));
  let shell_t = smoothstep(1.08, 1.48, er);
  let shell_w = shell_t * shell_t * 0.72;
  let bang_t = smoothstep(0.07, 0.115, rest_pos.z) * smoothstep(0.06, -0.05, rest_pos.y);
  let bang_w = bang_t * bang_t * 0.85;
  let tip_w = clamp(max(hang_w, max(shell_w, bang_w)), 0.0, 1.0);
  var disp = h_off * tip_w;
  if (time_s > 0.0 && flutter_amp > 0.0) {
    let phase = rest_pos.x * 22.0 + rest_pos.z * 19.0 + rest_pos.y * 11.0;
    let breeze = vec3<f32>(
      sin(time_s * 3.1 + phase) * 0.7 + wind_l.x * 0.004,
      sin(time_s * 2.3 + phase * 0.7) * 0.25,
      cos(time_s * 2.7 + phase * 1.1) * 0.7 + wind_l.z * 0.004,
    ) * (flutter_amp * tip_w);
    disp += breeze;
  }
  let rad_3d = length(sc);
  if (rad_3d > 0.02) {
    let out_dir = sc / rad_3d;
    let radial = dot(disp, out_dir);
    if (radial < 0.0) {
      disp -= out_dir * (radial * 0.72);
    }
  }
  return disp;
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
  } else if (inst.skin_meta.y <= -1.5 && inst.skin_meta.w < 0.0) {
    let actor_base = u32(-(inst.skin_meta.y + 2.0) + 0.5);
    rest_p += eval_hair_shader_jiggle(pos, actor_base, 0.0);
  }
  let wp = (model * vec4<f32>((skin * vec4<f32>(rest_p, 1.0)).xyz, 1.0)).xyz;

  return shadow_u.light_vp * vec4<f32>(wp, 1.0);
}
