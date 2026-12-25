// Shared WGSL shaders for Oasis Builder WebGPU preview.
// Mirrors core.oesm/shaders/elemental_pbr.wgsl, shadow_depth.wgsl, and post_tonemap.wgsl
// as ES exports so Node --test can import them without ?raw Vite loaders.

export const ELEMENTAL_PBR_WGSL = /* wgsl */ `
struct FrameUniforms {
  view_proj: mat4x4<f32>,
  camera_pos: vec4<f32>,     // xyz, w = time_s
  ambient_top: vec4<f32>,    // rgb, w = exposure
  ambient_bottom: vec4<f32>, // rgb, w = light_count
  accent_rgb: vec4<f32>,     // rgb, w = ab_bypass
  fx_flags: vec4<f32>,          // x = detail_str, y = wetness_on, z = ceiling_clip_y (>1.5 clips world_pos.y), w = capsule_count
  fog_params: vec4<f32>,        // rgb = fog_color, w = fog_density
  toon_water_params: vec4<f32>, // x = stylized_toon_on, y = pool_surface_y, z = rim_strength, w = water_caustic_strength
  pool_bounds_xz: vec4<f32>,    // x = min_x, y = min_z, z = max_x, w = max_z
  cutaway_xz: vec4<f32>,        // x = min_x, y = max_x, z = min_z, w = max_z (clips world_pos.y > 0.05)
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

struct GpuLight {
  pos_radius: vec4<f32>,
  color_intensity: vec4<f32>,
  dir_inner: vec4<f32>,
  flags_outer: vec4<f32>,
  shadow_vp: mat4x4<f32>,
};

struct GpuCapsule {
  p0_r: vec4<f32>,
  p1_owner: vec4<f32>,
};

@group(0) @binding(0) var<uniform> frame: FrameUniforms;
@group(0) @binding(1) var<storage, read> instances: array<InstanceData>;
@group(0) @binding(2) var<storage, read> lights: array<GpuLight>;
@group(0) @binding(3) var<storage, read> joint_palettes: array<mat4x4<f32>>;
@group(0) @binding(4) var<storage, read> capsules: array<GpuCapsule>;
@group(0) @binding(5) var shadow_atlas: texture_depth_2d;
@group(0) @binding(6) var shadow_sampler: sampler_comparison;

@group(1) @binding(0) var diffuse_tex: texture_2d<f32>;
@group(1) @binding(1) var normal_tex: texture_2d<f32>;
@group(1) @binding(2) var pbr_tex: texture_2d<f32>;
@group(1) @binding(3) var emissive_tex: texture_2d<f32>;
@group(1) @binding(4) var tex_sampler: sampler;

struct VsOut {
  @builtin(position) clip_pos: vec4<f32>,
  @location(0) world_pos: vec3<f32>,
  @location(1) world_norm: vec3<f32>,
  @location(2) world_tangent: vec4<f32>,
  @location(3) uv: vec2<f32>,
  @location(4) local_pos: vec3<f32>,
  @location(5) @interpolate(flat) inst_idx: u32,
};

fn hash31(p: vec3<f32>) -> f32 {
  var q = fract(p * 0.1031);
  q += dot(q, q.yzx + 33.33);
  return fract((q.x + q.y) * q.z);
}

fn hash21(p: vec2<f32>) -> f32 {
  var q = fract(vec3<f32>(p.xyx) * 0.1031);
  q += dot(q, q.yzx + 33.33);
  return fract((q.x + q.y) * q.z);
}

fn triplanar_noise(p: vec3<f32>, n: vec3<f32>) -> f32 {
  let an = abs(n);
  let w = an / max(an.x + an.y + an.z, 0.0001);
  let nx = sin(p.y * 5.7) * cos(p.z * 6.3) * 0.5 + 0.5;
  let ny = sin(p.x * 6.1) * cos(p.z * 5.3) * 0.5 + 0.5;
  let nz = sin(p.x * 5.9) * cos(p.y * 6.7) * 0.5 + 0.5;
  return nx * w.x + ny * w.y + nz * w.z;
}

fn blackbody_rgb(temp_k: f32) -> vec3<f32> {
  if (temp_k <= 773.15) {
    return vec3<f32>(0.0);
  }
  let t = clamp((temp_k - 773.15) / 1400.0, 0.0, 1.0);
  let r = smoothstep(0.0, 0.45, t) * 2.4;
  let g = smoothstep(0.18, 0.85, t) * 1.4;
  let b = smoothstep(0.55, 1.0, t) * 0.9;
  return vec3<f32>(r, g, b);
}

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
  @location(1) norm: vec3<f32>,
  @location(2) tangent: vec4<f32>,
  @location(3) uv: vec2<f32>,
  @location(4) joints: vec4<u32>,
  @location(5) weights: vec4<f32>,
  @builtin(instance_index) idx: u32,
) -> VsOut {
  let inst = instances[idx];
  let model = mat4x4<f32>(inst.model_col0, inst.model_col1, inst.model_col2, inst.model_col3);
  let skin = eval_skin_matrix(inst.skin_meta.y, joints, weights);

  var rest_p = pos;
  if (inst.skin_meta.y >= 0.0 && inst.skin_meta.w < 0.0) {
    rest_p += eval_body_shader_jiggle(pos, u32(inst.skin_meta.y));
  } else if (inst.skin_meta.y <= -1.5 && inst.skin_meta.w < 0.0) {
    let actor_base = u32(-(inst.skin_meta.y + 2.0) + 0.5);
    rest_p += eval_hair_shader_jiggle(pos, actor_base, frame.camera_pos.w);
  }
  var local_pos = (skin * vec4<f32>(rest_p, 1.0)).xyz;
  let local_norm = normalize((skin * vec4<f32>(norm, 0.0)).xyz);
  let local_tan = normalize((skin * vec4<f32>(tangent.xyz, 0.0)).xyz);

  if (inst.extra_flags.z > 0.5) {
    let t = frame.camera_pos.w;
    let w1 = sin(local_pos.x * 18.0 + t * 2.1) * cos(local_pos.z * 16.0 - t * 1.7);
    let w2 = sin((local_pos.x + local_pos.z) * 26.0 - t * 2.9);
    local_pos.y += (w1 * 0.010 + w2 * 0.005);
  } else if (inst.extra_flags.w > 0.5) {
    let flutter = sin(frame.camera_pos.w * 5.2 + abs(local_pos.x) * 4.5) * 0.025 * abs(local_pos.x);
    local_pos.z += flutter;
  } else if (inst.skin_meta.x > 3.5) {
    let t = frame.camera_pos.w;
    let h = clamp(local_pos.y, 0.0, 2.0);
    let wind_str = max(inst.extra_flags.x, 0.14);
    let wp_pre = (model * vec4<f32>(local_pos, 1.0)).xyz;
    let gust = sin(wp_pre.x * 1.9 + t * 2.4) * cos(wp_pre.z * 1.7 - t * 1.9);
    local_pos.x += gust * wind_str * h * 0.26;
    local_pos.z += cos(wp_pre.z * 2.3 + t * 2.1) * wind_str * h * 0.18;
    let trample_r = max(inst.extra_flags.y, 0.55);
    let delta_xz = wp_pre.xz - frame.camera_pos.xz;
    let dist = length(delta_xz);
    if (dist < trample_r && wp_pre.y < frame.camera_pos.y + 1.4) {
      let push = (1.0 - dist / trample_r) * h * 0.45;
      let dir_xz = delta_xz / max(dist, 0.001);
      local_pos.x += dir_xz.x * push;
      local_pos.z += dir_xz.y * push;
      local_pos.y -= push * 0.35;
    }
  }

  let wp = (model * vec4<f32>(local_pos, 1.0)).xyz;
  let wn = normalize((model * vec4<f32>(local_norm, 0.0)).xyz);
  let wt = normalize((model * vec4<f32>(local_tan, 0.0)).xyz);

  var out: VsOut;
  out.clip_pos = frame.view_proj * vec4<f32>(wp, 1.0);
  out.world_pos = wp;
  out.world_norm = wn;
  out.world_tangent = vec4<f32>(wt, tangent.w);
  out.uv = uv;
  out.local_pos = local_pos;
  out.inst_idx = idx;
  return out;
}

fn ggx_d(ndoth: f32, a2: f32) -> f32 {
  let denom = ndoth * ndoth * (a2 - 1.0) + 1.0;
  return a2 / max(3.14159265 * denom * denom, 0.0001);
}

fn smith_g(ndotv: f32, ndotl: f32, k: f32) -> f32 {
  let gv = ndotv / (ndotv * (1.0 - k) + k);
  let gl = ndotl / (ndotl * (1.0 - k) + k);
  return gv * gl;
}

fn fresnel_schlick(cos_theta: f32, f0: vec3<f32>) -> vec3<f32> {
  return f0 + (1.0 - f0) * pow(clamp(1.0 - cos_theta, 0.0, 1.0), 5.0);
}

fn sample_shadow_pcf9(atlas_uv: vec2<f32>, cmp_z: f32, spread: f32, tile_min: vec2<f32>, tile_max: vec2<f32>, rot: f32) -> f32 {
  let vogel = array<vec2<f32>, 9>(
    vec2<f32>(0.0, 0.0),
    vec2<f32>(0.33, 0.14), vec2<f32>(-0.29, 0.25),
    vec2<f32>(-0.14, -0.45), vec2<f32>(0.48, -0.28),
    vec2<f32>(-0.62, -0.05), vec2<f32>(0.10, 0.72),
    vec2<f32>(0.68, 0.42), vec2<f32>(-0.46, -0.70),
  );
  let sr = sin(rot);
  let cr = cos(rot);
  var vis = 0.0;
  for (var k = 0u; k < 9u; k = k + 1u) {
    let o = vogel[k];
    let ro = vec2<f32>(o.x * cr - o.y * sr, o.x * sr + o.y * cr) * spread;
    let suv = clamp(atlas_uv + ro, tile_min, tile_max);
    vis += textureSampleCompareLevel(shadow_atlas, shadow_sampler, suv, cmp_z);
  }
  return vis / 9.0;
}

fn sample_shadow_atlas(world_pos: vec3<f32>, world_norm: vec3<f32>, light: GpuLight) -> f32 {
  if (light.flags_outer.z < 0.0) {
    return 1.0;
  }
  let base_tile = u32(light.flags_outer.z);
  let rot = hash31(floor(world_pos * 120.0)) * 6.28318;
  let spread = (1.5 + light.flags_outer.w * 4.5) / 2048.0;

  if (light.flags_outer.x > 0.5) {
    let biased_pos = world_pos + world_norm * 0.030;
    let lclip = light.shadow_vp * vec4<f32>(biased_pos, 1.0);
    if (lclip.w <= 0.001) {
      return 1.0;
    }
    let ndc = lclip.xyz / lclip.w;
    let uv_tile = vec2<f32>(ndc.x * 0.5 + 0.5, 0.5 - ndc.y * 0.5);
    if (uv_tile.x <= 0.01 || uv_tile.x >= 0.99 || uv_tile.y <= 0.01 || uv_tile.y >= 0.99 || ndc.z <= 0.0 || ndc.z >= 1.0) {
      return 1.0;
    }
    let tx = f32(base_tile % 4u) * 0.25;
    let ty = f32(base_tile / 4u) * 0.25;
    let atlas_uv = vec2<f32>(tx + uv_tile.x * 0.25, ty + uv_tile.y * 0.25);
    let pad = 2.0 / 2048.0;
    return sample_shadow_pcf9(atlas_uv, ndc.z, spread, vec2<f32>(tx + pad, ty + pad), vec2<f32>(tx + 0.25 - pad, ty + 0.25 - pad), rot);
  }

  var L = (world_pos + world_norm * 0.042) - light.pos_radius.xyz;
  let is_neg = L.z < 0.0;
  if (is_neg) {
    L.z = -L.z;
  }
  let tile = base_tile + select(0u, 1u, is_neg);
  let dist = length(L);
  let dir = L / max(dist, 0.0001);
  let denom = dir.z + 1.0;
  let px = dir.x / max(denom, 0.08);
  let py = dir.y / max(denom, 0.08);
  let uv_tile = vec2<f32>(px * 0.5 + 0.5, 0.5 - py * 0.5);
  let cmp_z = clamp(dist / max(light.pos_radius.w, 0.1), 0.0, 1.0) - 0.006;
  let tx = f32(tile % 4u) * 0.25;
  let ty = f32(tile / 4u) * 0.25;
  let atlas_uv = vec2<f32>(tx + clamp(uv_tile.x, 0.01, 0.99) * 0.25, ty + clamp(uv_tile.y, 0.01, 0.99) * 0.25);
  let pad = 2.0 / 2048.0;
  return sample_shadow_pcf9(atlas_uv, cmp_z, spread, vec2<f32>(tx + pad, ty + pad), vec2<f32>(tx + 0.25 - pad, ty + 0.25 - pad), rot);
}

fn capsule_shadow_factor(world_pos: vec3<f32>, l_dir: vec3<f32>, light_dist: f32, owner_palette: f32) -> f32 {
  let eff_owner = select(owner_palette, -(owner_palette + 2.0), owner_palette <= -1.5);
  let count = min(u32(frame.fx_flags.w), 64u);
  var vis = 1.0;
  for (var i = 0u; i < count; i = i + 1u) {
    let cap = capsules[i];
    let cap_owner = select(-1.0, floor(cap.p1_owner.w), cap.p1_owner.w >= 0.0);
    if (eff_owner >= 0.0 && abs(cap_owner - eff_owner) < 0.5) {
      continue;
    }
    let pa = cap.p0_r.xyz - world_pos;
    let ba = cap.p1_owner.xyz - cap.p0_r.xyz;
    let b_len2 = max(dot(ba, ba), 0.0001);
    let t_seg = clamp(dot(-pa, ba) / b_len2, 0.0, 1.0);
    let closest = cap.p0_r.xyz + ba * t_seg;
    let to_cap = closest - world_pos;
    let proj = dot(to_cap, l_dir);
    if (proj > 0.05 && proj < light_dist) {
      let perp = length(to_cap - l_dir * proj);
      let r = cap.p0_r.w;
      let pen = smoothstep(r * 0.55, r * 1.85 + 0.08 * proj, perp);
      vis = min(vis, mix(0.28, 1.0, pen));
    }
  }
  return vis;
}

fn jimenez_sss_wrap(ndotl_signed: f32, sss_amount: f32) -> vec3<f32> {
  let wrap = clamp((ndotl_signed + 0.42 * sss_amount) / (1.0 + 0.42 * sss_amount), 0.0, 1.0);
  let scatter_band = exp(-pow(max(ndotl_signed + 0.08, -0.35) * 2.1, 2.0)) * sss_amount;
  let skin_tint = vec3<f32>(0.88, 0.36, 0.28);
  return vec3<f32>(max(ndotl_signed, 0.0)) + skin_tint * (wrap * 0.32 + scatter_band * 0.36);
}

fn water_caustics(xz: vec2<f32>, t: f32) -> f32 {
  let p1 = xz * 2.4 + vec2<f32>(t * 0.32, -t * 0.24);
  let p2 = xz * 3.1 + vec2<f32>(-t * 0.27, t * 0.35);
  let c1 = abs(sin(p1.x + sin(p1.y * 1.3)) + cos(p1.y + cos(p1.x * 1.2)));
  let c2 = abs(sin(p2.x - cos(p2.y * 1.1)) + cos(p2.y + sin(p2.x * 1.4)));
  return pow(clamp(1.0 - min(c1, c2) * 0.48, 0.0, 1.0), 4.0);
}

fn voronoi_edge(p: vec2<f32>) -> f32 {
  let g = floor(p);
  let f = fract(p);
  var d1 = 8.0;
  var d2 = 8.0;
  for (var j = -1; j <= 1; j = j + 1) {
    for (var i = -1; i <= 1; i = i + 1) {
      let off = vec2<f32>(f32(i), f32(j));
      let cell = g + off;
      let jitter = vec2<f32>(hash21(cell), hash21(cell + vec2<f32>(19.31, 47.17))) * 0.82 + 0.09;
      let r = off + jitter - f;
      let d = dot(r, r);
      if (d < d1) {
        d2 = d1;
        d1 = d;
      } else if (d < d2) {
        d2 = d;
      }
    }
  }
  return clamp(1.0 - (sqrt(d2) - sqrt(d1)) * 1.65, 0.0, 1.0);
}

fn stylized_water_caustics(xz: vec2<f32>, t: f32) -> f32 {
  let v1 = voronoi_edge(xz * 1.65 + vec2<f32>(t * 0.21, -t * 0.16));
  let v2 = voronoi_edge(xz * 2.35 + vec2<f32>(-t * 0.18, t * 0.23));
  let combined = max(v1, v2 * 0.88);
  return smoothstep(0.62, 0.70, combined) * 0.62 + smoothstep(0.80, 0.86, combined) * 0.55;
}

fn fs_shade(in: VsOut) -> vec4<f32> {
  let n_curv = clamp(length(fwidth(in.world_norm)) * 2.4, 0.0, 1.0);
  let inst = instances[in.inst_idx];
  let bypass = frame.accent_rgb.w > 0.5;
  let stylized_toon = !bypass && frame.toon_water_params.x > 0.5;
  let time_s = frame.camera_pos.w;

  let organic_r = inst.elem_ratios.x;
  let mineral_r = inst.elem_ratios.y;
  let fiber_r = inst.elem_ratios.z;
  let fluid_r = inst.elem_ratios.w;

  var albedo = inst.albedo_metallic.rgb;
  var metallic = inst.albedo_metallic.a;
  var roughness = max(inst.pbr_state.x, abs(inst.skin_meta.w));
  var subsurface = inst.pbr_state.y;
  let temp_k = inst.pbr_state.z;
  let exotic_flux = inst.pbr_state.w;

  let oxidation = inst.surface_ratios.x;
  let wetness = inst.surface_ratios.y;
  let oil_coat = inst.surface_ratios.z;
  let char_ratio = inst.surface_ratios.w;

  var N = normalize(in.world_norm);
  let V = normalize(frame.camera_pos.xyz - in.world_pos);
  var ao = 1.0;
  var tex_alpha = 1.0;
  var custom_emissive = vec3<f32>(0.0);

  if (!bypass && inst.skin_meta.z < 0.5 && inst.skin_meta.x > 0.5 && inst.skin_meta.x < 2.5) {
    albedo = pow(max(albedo, vec3<f32>(0.0)), vec3<f32>(2.2));
  }

  if (!bypass && inst.skin_meta.z > 0.5) {
    let tex_diff = textureSample(diffuse_tex, tex_sampler, in.uv);
    let diff_lin = pow(max(tex_diff.rgb, vec3<f32>(0.0)), vec3<f32>(2.2));
    let tex_norm = textureSample(normal_tex, tex_sampler, in.uv).xyz * 2.0 - 1.0;
    let tex_pbr = textureSample(pbr_tex, tex_sampler, in.uv);
    let tex_emit = pow(max(textureSample(emissive_tex, tex_sampler, in.uv).rgb, vec3<f32>(0.0)), vec3<f32>(2.2));

    let tex_blend = select(1.0, 0.88, inst.skin_meta.x > 0.5);
    albedo = mix(albedo, albedo * diff_lin, tex_blend);
    tex_alpha = tex_diff.a;
    let raw_t = in.world_tangent.xyz;
    var t_orth = raw_t - N * dot(N, raw_t);
    if (dot(t_orth, t_orth) < 1e-4) {
      let fb = select(vec3<f32>(1.0, 0.0, 0.0), vec3<f32>(0.0, 0.0, 1.0), abs(N.x) > 0.9);
      t_orth = fb - N * dot(N, fb);
    }
    let T = normalize(t_orth);
    let B = cross(N, T) * in.world_tangent.w;
    let norm_scale = select(0.60, 0.18, inst.skin_meta.x > 0.5);
    N = normalize(T * (tex_norm.x * norm_scale) + B * (tex_norm.y * norm_scale) + N * max(tex_norm.z, 0.2));
    if (tex_pbr.a > 0.5) {
      subsurface = clamp(subsurface * (0.65 + tex_pbr.r * 0.55), 0.0, 1.0);
      roughness = max(mix(roughness, tex_pbr.g, 0.45), abs(inst.skin_meta.w));
      ao = mix(0.75, 1.0, tex_pbr.b);
    }
    custom_emissive = tex_emit;
  }

  let ndotv = max(dot(N, V), 0.001);
  var alpha = tex_alpha;

  if (!bypass) {
    if (inst.skin_meta.x < 0.5 && inst.skin_meta.z < 0.5) {
      let detail_str = frame.fx_flags.x;
      let n_detail = triplanar_noise(in.world_pos * 1.6, N);
      albedo *= mix(1.0, 0.88 + n_detail * 0.24, detail_str * 0.45);
    }

    if (inst.skin_meta.z < 0.5 && mineral_r > 0.55 && fiber_r < 0.08 && abs(N.y) > 0.85 && in.world_pos.y < 0.18) {
      let tile_uv = in.world_pos.xz * 0.85;
      let f = fract(tile_uv);
      let cell_id = floor(tile_uv);
      let edge = min(min(f.x, 1.0 - f.x), min(f.y, 1.0 - f.y));
      let mortar = smoothstep(0.0, 0.045, edge);
      let bevel_x = smoothstep(0.08, 0.0, f.x) - smoothstep(0.92, 1.0, f.x);
      let bevel_z = smoothstep(0.08, 0.0, f.y) - smoothstep(0.92, 1.0, f.y);
      N = normalize(N + vec3<f32>(bevel_x * 0.14, 0.0, bevel_z * 0.14));
      let tile_var = 0.88 + hash21(cell_id) * 0.24;
      albedo *= tile_var * mix(0.45, 1.0, mortar);
      roughness = mix(0.88, roughness, mortar);

      let pool_d = max(abs(in.world_pos.x), abs(in.world_pos.z));
      if (pool_d < 3.6 && in.world_pos.y < 0.35) {
        let rim_wet = smoothstep(3.6, 2.9, pool_d);
        albedo *= mix(1.0, 0.60, rim_wet);
        roughness = mix(roughness, 0.16, rim_wet);
      }
    }

    if (mineral_r > 0.45 && fiber_r < 0.08 && temp_k >= 273.15) {
      let g1 = triplanar_noise(in.world_pos * 8.5, N);
      let g2 = triplanar_noise(in.world_pos * 21.0 + vec3<f32>(3.7, 1.9, 5.3), N);
      let stone_grain = g1 * 0.65 + g2 * 0.35;
      albedo *= 0.96 + stone_grain * 0.08;
      let grain_bump = (g2 - 0.5) * 0.03;
      N = normalize(N + vec3<f32>(grain_bump, 0.0, -grain_bump));
      if (wetness <= 0.01) {
        roughness = clamp(max(roughness, 0.84) + (stone_grain - 0.5) * 0.12, 0.78, 0.98);
      }
    }

    if (fiber_r > 0.20) {
      let weave = sin(in.world_pos.x * 160.0) * sin(in.world_pos.z * 160.0) * 0.035 * fiber_r;
      albedo *= 1.0 + weave * 0.6;
      roughness = clamp(roughness - weave, 0.22, 0.98);
    }

    if (mineral_r > 0.4 && fiber_r < 0.08 && temp_k < 273.15) {
      let frost_n = triplanar_noise(in.world_pos * 6.5, N) - 0.5;
      N = normalize(N + vec3<f32>(frost_n * 0.08, 0.0, frost_n * 0.08));
    }

    albedo = mix(albedo, vec3<f32>(0.04, 0.035, 0.03), char_ratio * 0.85);
    roughness = mix(roughness, 0.92, char_ratio * 0.6);

    if (oxidation > 0.01) {
      let patina = mix(vec3<f32>(0.22, 0.45, 0.38), vec3<f32>(0.42, 0.19, 0.11), metallic);
      albedo = mix(albedo, patina, oxidation * 0.55);
      roughness = mix(roughness, 0.85, oxidation * 0.45);
    }

    if (frame.fx_flags.y > 0.5 && wetness > 0.01) {
      albedo *= mix(1.0, 0.58, wetness * 0.72);
      roughness = max(roughness * mix(1.0, 0.14, wetness), 0.05);
    }

    if (fluid_r > 0.5 || inst.extra_flags.z > 0.5) {
      let w_uv = in.world_pos.xz;
      let r1 = sin(w_uv.x * 9.0 + time_s * 2.2) * cos(w_uv.y * 8.5 - time_s * 1.9);
      let r2 = sin((w_uv.x - w_uv.y) * 14.0 - time_s * 2.8);
      N = normalize(vec3<f32>(r1 * 0.07 + r2 * 0.04, 1.0, r1 * 0.07 - r2 * 0.04));
      roughness = 0.05;
    }
  }

  let is_ice = !bypass && (mineral_r > 0.4 && fiber_r < 0.08 && temp_k < 273.15);
  let f0 = mix(vec3<f32>(0.04), albedo, metallic);
  let light_count = min(u32(frame.ambient_bottom.w), 256u);
  var glint_base = 0.0;
  if (!bypass && inst.extra_flags.y > 0.05) {
    glint_base = pow(hash31(floor(in.world_pos * 64.0)), 18.0) * inst.extra_flags.y * 0.35;
  }
  var direct = vec3<f32>(0.0);
  var light_sum = vec3<f32>(0.0);

  for (var i = 0u; i < light_count; i = i + 1u) {
    let light = lights[i];
    let to_light = light.pos_radius.xyz - in.world_pos;
    let raw_d = length(to_light);
    let r = max(light.pos_radius.w, 0.1);
    if (raw_d >= r) {
      continue;
    }
    let L = to_light / max(raw_d, 0.0001);
    let d_eff = max(raw_d, max(light.flags_outer.w, 0.05));
    let d_over_r = raw_d / r;
    let window = clamp(1.0 - d_over_r * d_over_r * d_over_r * d_over_r, 0.0, 1.0);
    var atten = (window * window) / (d_eff * d_eff + 0.18);

    if (light.flags_outer.x > 0.5) {
      let cos_theta = dot(-L, normalize(light.dir_inner.xyz));
      atten *= smoothstep(light.flags_outer.y, light.dir_inner.w, cos_theta);
    }
    if (atten <= 0.0001) {
      continue;
    }

    let shadow_vis = sample_shadow_atlas(in.world_pos, N, light);
    let cap_vis = capsule_shadow_factor(in.world_pos, L, raw_d, inst.skin_meta.y);
    let radiance = light.color_intensity.rgb * light.color_intensity.w * atten * shadow_vis * cap_vis;
    light_sum += radiance;

    let H = normalize(V + L);
    let ndotl_signed = dot(N, L);
    let ndotl = max(ndotl_signed, 0.0);
    let ndoth = max(dot(N, H), 0.0);
    let vdoth = max(dot(V, H), 0.0);

    let rough_eff = clamp(roughness + light.flags_outer.w / (2.0 * max(raw_d, 0.25)), 0.04, 1.0);
    let a = rough_eff * rough_eff;
    let a2 = a * a;
    let k = (rough_eff + 1.0) * (rough_eff + 1.0) / 8.0;

    let f = fresnel_schlick(vdoth, f0);
    let k_d = (vec3<f32>(1.0) - f) * (1.0 - metallic);
    var spec = (ggx_d(ndoth, a2) * smith_g(ndotv, ndotl, k) * f) / max(4.0 * ndotv * ndotl, 0.001);
    if (glint_base > 0.0) {
      spec += vec3<f32>(glint_base * pow(ndoth, 8.0));
    }

    if (stylized_toon) {
      let base_rad = light.color_intensity.rgb * light.color_intensity.w * atten;
      let vis = shadow_vis * cap_vis;
      let lit_ndotl = max(ndotl_signed, 0.0);
      let lit_raw = ndotl_signed * mix(0.32, 1.0, vis) - (1.0 - vis) * 0.28;
      let toon_ramp = smoothstep(-0.02, 0.28, lit_raw);
      let form_shade = mix(0.68, 1.0, pow(lit_ndotl, 0.55));
      let shadow_tint = vec3<f32>(0.34, 0.38, 0.44);
      let back_fill = smoothstep(-0.75, 0.20, ndotl_signed) * 0.22;
      let ramp_rgb = mix(shadow_tint * back_fill, vec3<f32>(form_shade), toon_ramp);

      let gloss = clamp(1.0 - rough_eff, 0.0, 1.0);
      let spec_thresh = mix(0.985, 0.76, gloss);
      let spec_band = smoothstep(spec_thresh - 0.04, spec_thresh + 0.04, ndoth) * toon_ramp;
      var toon_spec = mix(f0, vec3<f32>(1.0), 0.14) * spec_band * (gloss * gloss) * mix(0.38, 0.72, metallic);
      if (glint_base > 0.0) {
        toon_spec += vec3<f32>(glint_base * smoothstep(0.82, 0.94, ndoth) * toon_ramp);
      }

      if (inst.skin_meta.x > 1.5) {
        let t_hair = normalize(in.world_tangent.xyz);
        let th1 = dot(normalize(t_hair + N * -0.09), H);
        let sin1 = sqrt(max(1.0 - th1 * th1, 0.0));
        let hair_band = smoothstep(0.88, 0.96, sin1) * toon_ramp * 0.24;
        let root_tip = mix(0.80, 1.04, clamp(in.uv.x, 0.0, 1.0));
        direct += ((albedo * root_tip * ramp_rgb) / 3.14159265 + mix(albedo * 1.25, vec3<f32>(1.0), 0.25) * hair_band) * base_rad;
      } else if (organic_r > 0.1 || subsurface > 0.08) {
        let sss_str = clamp(max(subsurface, organic_r * 0.75), 0.0, 1.0);
        let skin_ramp = smoothstep(-0.04, 0.20, lit_raw);
        let skin_lit = vec3<f32>(mix(0.76, 1.0, pow(lit_ndotl, 0.45)));
        let skin_shadow = vec3<f32>(0.62, 0.40, 0.36) * (0.24 + 0.16 * smoothstep(-0.70, 0.20, ndotl_signed));
        let skin_band = mix(skin_shadow, skin_lit, skin_ramp);
        let terminator = exp(-pow((lit_raw - 0.06) * 4.5, 2.0)) * smoothstep(-0.35, 0.25, ndotl_signed);
        let blush = vec3<f32>(0.90, 0.36, 0.26) * terminator * sss_str * 0.16;
        direct += (k_d * (albedo / 3.14159265) * (skin_band + blush) + toon_spec * 0.45) * base_rad;
      } else if (inst.extra_flags.w > 0.5) {
        let back_trans = smoothstep(-0.15, 0.45, dot(-N, L)) * vis * 0.36;
        let pink_vein = mix(vec3<f32>(1.0, 0.42, 0.78), frame.accent_rgb.rgb, 0.38);
        direct += ((albedo * ramp_rgb * 0.72 + pink_vein * back_trans) / 3.14159265 + toon_spec * 0.35) * base_rad;
      } else if (fiber_r > 0.35) {
        let cloth_rim = smoothstep(0.56, 0.86, 1.0 - ndotv) * albedo * 0.16 * fiber_r;
        direct += (k_d * (albedo / 3.14159265) * ramp_rgb + cloth_rim * toon_ramp + toon_spec * 0.40) * base_rad;
      } else {
        direct += (k_d * (albedo / 3.14159265) * ramp_rgb + toon_spec) * base_rad;
      }
    } else if (!bypass && inst.skin_meta.x > 1.5) {
      let t_hair = normalize(in.world_tangent.xyz);
      let t1 = normalize(t_hair + N * -0.09);
      let t2 = normalize(t_hair + N * 0.14);
      let th1 = dot(t1, H);
      let th2 = dot(t2, H);
      let sin1 = sqrt(max(1.0 - th1 * th1, 0.0));
      let sin2 = sqrt(max(1.0 - th2 * th2, 0.0));
      let exp1 = mix(46.0, 140.0, wetness);
      let crown_mask = pow(ndoth, 4.0);
      let lobe1 = pow(sin1, exp1) * crown_mask * 0.12;
      let lobe2 = pow(sin2, 24.0) * pow(ndoth, 2.0) * 0.16 * (albedo * 1.6);
      let hair_diff = jimenez_sss_wrap(ndotl_signed, 0.28);
      let root_tip = mix(0.80, 1.05, clamp(in.uv.x, 0.0, 1.0));
      direct += (albedo * root_tip * hair_diff / 3.14159265 + (vec3<f32>(lobe1) + lobe2) * ndotl) * radiance;
    } else if (!bypass && organic_r > 0.1 && subsurface > 0.05) {
      let a_sheen = 0.24;
      let spec_sheen = (ggx_d(ndoth, a_sheen * a_sheen * a_sheen * a_sheen) * f) * 0.18;
      spec = spec * 0.82 + spec_sheen;
      let diff_sss = jimenez_sss_wrap(ndotl_signed, subsurface);
      direct += (k_d * (albedo / 3.14159265) * diff_sss + spec * ndotl) * radiance;
    } else if (!bypass && fiber_r > 0.35) {
      let sheen = pow(1.0 - ndotv, 3.0) * albedo * 0.42 * fiber_r;
      direct += (k_d * (albedo / 3.14159265) + spec + sheen) * ndotl * radiance;
    } else if (is_ice) {
      let cryo_sss = jimenez_sss_wrap(ndotl_signed, subsurface) * vec3<f32>(0.55, 0.82, 1.0);
      direct += (k_d * (albedo / 3.14159265) * mix(vec3<f32>(ndotl), cryo_sss, 0.45) + spec * ndotl) * radiance;
    } else if (!bypass && inst.skin_meta.x > 2.5 && inst.skin_meta.x < 3.5) {
      let toony = clamp(abs(inst.skin_meta.w), 0.05, 0.98);
      let ramp = smoothstep(-0.14 + toony * 0.14, 0.18 - toony * 0.08, ndotl_signed);
      let toon_col = mix(albedo * vec3<f32>(0.54, 0.52, 0.66), albedo, ramp);
      let rim_toon = pow(1.0 - ndotv, 4.0) * 0.22;
      direct += (toon_col * 0.85 + vec3<f32>(rim_toon) + spec * max(ndotl, 0.1) * 0.25) * radiance;
    } else if (!bypass && inst.extra_flags.w > 0.5) {
      let wrap_trans = max(dot(-N, L), 0.0) * 0.55 + ndotl * 0.65;
      direct += (albedo * (wrap_trans / 3.14159265) + spec * max(ndotl, 0.15)) * radiance;
    } else {
      direct += (k_d * (albedo / 3.14159265) + spec) * ndotl * radiance;
    }

    if (!bypass && oil_coat > 0.01) {
      let coat_d = ggx_d(ndoth, 0.008);
      direct += fresnel_schlick(vdoth, vec3<f32>(0.04)) * coat_d * 0.35 * oil_coat * ndotl * radiance;
    }
  }

  let cavity = clamp(1.0 - (length(dpdx(in.world_norm)) + length(dpdy(in.world_norm))) * 0.22, 0.84, 1.0);
  var contact_shadow = 1.0;
  let sc_caps = min(u32(frame.fx_flags.w), 4u);
  for (var ci = 0u; ci < sc_caps; ci = ci + 1u) {
    let cap = capsules[ci];
    let foot_d = length(in.world_pos.xz - cap.p0_r.xz);
    let dy_foot = abs(in.world_pos.y - max(cap.p0_r.y - cap.p0_r.w, 0.0));
    if (dy_foot < 0.35 && foot_d < 0.55 && N.y > 0.4) {
      contact_shadow = min(contact_shadow, mix(0.45, 1.0, smoothstep(0.10, 0.55, foot_d)));
    }
  }
  let ao_eff = ao * cavity * contact_shadow;
  let hemi = N.y * 0.5 + 0.5;
  let dial_ambient = mix(frame.ambient_bottom.rgb, frame.ambient_top.rgb, hemi) * ao_eff;
  var color = albedo * dial_ambient + direct;

  if (stylized_toon) {
    let rim_fres = smoothstep(0.70, 0.90, 1.0 - ndotv);
    let rim_mat_mask = select(
      mix(smoothstep(0.92, 0.42, roughness), 0.08, step(0.45, mineral_r)),
      0.78,
      inst.skin_meta.x > 0.5 || organic_r > 0.1
    );
    let rim_light = min(
      mix(dial_ambient * 2.4 + vec3<f32>(0.05, 0.09, 0.15), light_sum * 0.26, 0.68),
      vec3<f32>(0.72)
    );
    color += mix(rim_light, rim_light * mix(vec3<f32>(1.0), albedo, 0.45), 0.55) * rim_fres * frame.toon_water_params.z * rim_mat_mask;
  } else if (!bypass && organic_r > 0.1) {
    let rim = pow(1.0 - ndotv, 3.5) * 0.18 * organic_r;
    color += light_sum * rim * 0.22;
  }

  if (!bypass && (fluid_r > 0.5 || inst.extra_flags.z > 0.5)) {
    if (stylized_toon) {
      let caustics = stylized_water_caustics(in.world_pos.xz, time_s) * frame.toon_water_params.w;
      let edge_d = max(abs(in.local_pos.x), abs(in.local_pos.z));
      let shallow = clamp(edge_d * 1.65, 0.0, 1.0);
      let depth_col = mix(vec3<f32>(0.03, 0.42, 0.68), vec3<f32>(0.10, 0.74, 0.86), shallow);
      let rim_ring = smoothstep(0.435, 0.485, edge_d);
      let fres = smoothstep(0.35, 0.88, 1.0 - ndotv);
      let surf_y = frame.toon_water_params.y;
      var cap_ripple = 0.0;
      let cap_count = min(u32(frame.fx_flags.w), 64u);
      for (var ci = 0u; ci < cap_count; ci = ci + 1u) {
        let cap = capsules[ci];
        let rip_w = select(0.0, clamp(fract(cap.p1_owner.w) / 0.45, 0.0, 1.0), cap.p1_owner.w >= 0.0);
        if (rip_w <= 0.005) {
          continue;
        }
        let p0 = cap.p0_r.xyz;
        let p1 = cap.p1_owner.xyz;
        let cr = cap.p0_r.w;
        if (min(p0.y, p1.y) - cr <= surf_y && max(p0.y, p1.y) + cr >= surf_y) {
          let dy = p1.y - p0.y;
          let t_hit = select(0.5, clamp((surf_y - p0.y) / dy, 0.0, 1.0), abs(dy) > 0.001);
          let hit_xz = mix(p0.xz, p1.xz, t_hit);
          let d_xz = length(in.world_pos.xz - hit_xz);
          let env = smoothstep(0.46, cr * 0.55, d_xz) * smoothstep(cr * 0.25, cr * 0.85, d_xz);
          let ring = smoothstep(0.38, 0.78, sin((d_xz - cr * 0.5) * 34.0 - time_s * 4.2));
          let collar = smoothstep(cr * 1.25, cr * 0.72, d_xz);
          cap_ripple = max(cap_ripple, (ring * env * 0.42 + collar * 0.30) * rip_w);
        }
      }
      color = color * 0.30 + depth_col * 0.68 + vec3<f32>(0.36, 0.96, 1.0) * (caustics * 0.62 + fres * 0.26) + vec3<f32>(0.76, 0.99, 1.0) * (rim_ring * 0.52 + cap_ripple * 0.42);
      alpha = clamp(0.64 + fres * 0.20 + rim_ring * 0.22 + cap_ripple * 0.12, 0.0, 0.96);
    } else {
      let caustics = water_caustics(in.world_pos.xz, time_s);
      let edge_d = max(abs(in.local_pos.x), abs(in.local_pos.z));
      let depth_col = mix(vec3<f32>(0.10, 0.45, 0.92), vec3<f32>(0.04, 0.14, 0.52), clamp(1.0 - edge_d * 1.4, 0.0, 1.0));
      let rim_ring = smoothstep(0.42, 0.495, edge_d);
      let fres = pow(1.0 - ndotv, 4.0);
      var cap_ripple = 0.0;
      let cap_count = min(u32(frame.fx_flags.w), 64u);
      for (var ci = 0u; ci < cap_count; ci = ci + 1u) {
        let cap = capsules[ci];
        let rip_w = select(0.0, clamp(fract(cap.p1_owner.w) / 0.45, 0.0, 1.0), cap.p1_owner.w >= 0.0);
        if (rip_w <= 0.005) {
          continue;
        }
        if (cap.p0_r.y < 0.5) {
          let d_xz = length(in.world_pos.xz - cap.p0_r.xz);
          let ring = sin(d_xz * 32.0 - time_s * 4.2) * 0.5 + 0.5;
          cap_ripple = max(cap_ripple, ring * smoothstep(0.42, 0.10, d_xz) * 0.42 * rip_w);
        }
      }
      color = color * 0.45 + depth_col * (0.55 + caustics * 0.85) + vec3<f32>(0.45, 0.78, 1.0) * (rim_ring * 0.45 + cap_ripple * 0.32 + fres * 0.4);
      alpha = clamp(0.68 + fres * 0.22 + rim_ring * 0.2, 0.0, 0.96);
    }
  } else if (!bypass && inst.extra_flags.w > 0.5) {
    let wu = clamp(in.uv.x, 0.0, 1.0);
    let wv = clamp(in.uv.y, 0.0, 1.0);
    let fres = pow(1.0 - ndotv, 2.2);
    // Mother-of-pearl thin-film irid driven smoothly by view angle, organic diagonal warp, and slow time drift
    let film_phase = fres * 1.45 + wu * 0.85 + sin(wv * 3.14159) * 0.25 + time_s * 0.14;
    let opal = 0.5 + 0.5 * cos(6.28318 * film_phase + vec3<f32>(0.0, 1.85, 3.65));
    let pastel_opal = mix(vec3<f32>(0.92, 0.78, 0.98), opal, 0.55);
    // Honor custom_emissive vein filigree texture; fallback to subtle organic radial fan if untextured
    let tex_vein = clamp(max(custom_emissive.r, max(custom_emissive.g, custom_emissive.b)), 0.0, 1.0);
    let fallback_vein = pow(clamp(1.0 - abs(sin((wv - 0.5) * 10.5 - wu * 1.8)), 0.0, 1.0), 10.0) * smoothstep(0.02, 0.30, wu);
    let vein = select(fallback_vein, tex_vein, inst.skin_meta.z > 0.5);
    // Outward-flowing bioluminescent wave along wing veins
    let pulse = smoothstep(0.20, 1.0, sin(wu * 5.5 - time_s * 2.1 + wv * 1.4) * 0.5 + 0.5);
    // Subtle drifting starlight fairy-dust micro-sparkles across outer wing
    let sp_uv = vec2<f32>(wu * 34.0, wv * 34.0);
    let sp_cell = floor(sp_uv);
    let sp_f = fract(sp_uv) - vec2<f32>(0.5);
    let sp_h = hash21(sp_cell);
    let sp_twinkle = pow(max(0.0, sin(time_s * 3.2 + sp_h * 37.0)), 6.0);
    let sp_dot = smoothstep(0.24, 0.03, length(sp_f)) * step(0.76, sp_h);
    let sparkle = sp_dot * sp_twinkle * smoothstep(0.22, 0.65, wu) * (0.45 + 0.85 * fres);
    let edge_rim = smoothstep(0.76, 0.99, wu) * 0.55;
    let flux_norm = clamp(exotic_flux, 0.0, 1.35);

    if (stylized_toon) {
      let rose_pearl = mix(albedo, vec3<f32>(1.0, 0.72, 0.92), 0.38);
      let orchid_irid = mix(pastel_opal, mix(frame.accent_rgb.rgb, vec3<f32>(0.36, 0.94, 1.0), fres), 0.45);
      let mem_col = mix(rose_pearl, orchid_irid, clamp(0.28 + wu * 0.36 + fres * 0.55, 0.0, 1.0));
      let vein_glow = vein * (0.28 + 0.52 * pulse) * (0.35 + 0.45 * flux_norm);
      let rim_glow = (fres * 0.42 + edge_rim * 0.32) * orchid_irid;
      color = color * 0.46 + mem_col * (0.26 + vein * 0.25) + orchid_irid * vein_glow + rim_glow + vec3<f32>(1.0, 0.95, 1.0) * sparkle * 0.95;
      alpha = clamp(0.32 + vein * 0.44 + fres * 0.32 + edge_rim * 0.22 + sparkle * 0.25, 0.0, 0.92);
    } else {
      let mem_col = mix(albedo, pastel_opal, clamp(0.30 + wu * 0.32 + fres * 0.55, 0.0, 1.0));
      let vein_glow = vein * (0.24 + 0.48 * pulse) * (0.30 + 0.42 * flux_norm);
      color = color * 0.62 + mem_col * (0.22 + fres * 0.28) + pastel_opal * (vein_glow + fres * 0.22 + edge_rim * 0.18) + vec3<f32>(1.0, 0.95, 1.0) * sparkle * 0.85;
      alpha = clamp(0.30 + vein * 0.42 + fres * 0.32 + edge_rim * 0.20 + sparkle * 0.22, 0.0, 0.90);
    }
  } else if (stylized_toon && inst.extra_flags.x > 0.01) {
    let tf_fres = pow(1.0 - ndotv, 1.8);
    let shift = clamp(tf_fres * 1.15 + 0.12 * sin(time_s * 1.1 + in.world_pos.y * 2.2), 0.0, 1.0);
    let violet_cyan = mix(vec3<f32>(0.56, 0.26, 0.96), vec3<f32>(0.16, 0.90, 0.98), shift);
    let incident = clamp(dial_ambient * 1.8 + light_sum * 0.50, vec3<f32>(0.08), vec3<f32>(1.35));
    color += violet_cyan * incident * inst.extra_flags.x * (0.20 + 0.38 * tf_fres);
  } else if (!bypass && inst.extra_flags.x > 0.02) {
    let film = 0.5 + 0.5 * cos(6.28318 * (ndotv * 1.4 + time_s * 0.2) + vec3<f32>(0.0, 2.1, 4.2));
    color += film * inst.extra_flags.x * 0.18 * (1.0 - ndotv);
  }

  if (stylized_toon && inst.extra_flags.z <= 0.5 && fluid_r <= 0.5) {
    let pool_surf_y = frame.toon_water_params.y;
    if (in.world_pos.y < pool_surf_y
        && in.world_pos.x >= frame.pool_bounds_xz.x && in.world_pos.x <= frame.pool_bounds_xz.z
        && in.world_pos.z >= frame.pool_bounds_xz.y && in.world_pos.z <= frame.pool_bounds_xz.w) {
      let depth_sub = clamp((pool_surf_y - in.world_pos.y) * 2.4, 0.0, 1.0);
      let margin = min(
        min(in.world_pos.x - frame.pool_bounds_xz.x, frame.pool_bounds_xz.z - in.world_pos.x),
        min(in.world_pos.z - frame.pool_bounds_xz.y, frame.pool_bounds_xz.w - in.world_pos.z),
      );
      let edge_fade = smoothstep(0.0, 0.22, margin);
      let sub_c = stylized_water_caustics(in.world_pos.xz * 1.1 + N.xz * 0.14, time_s);
      let up_w = clamp(N.y * 0.45 + 0.65, 0.2, 1.0);
      color = mix(color, color * vec3<f32>(0.76, 0.94, 1.04), depth_sub * 0.42 * edge_fade);
      color += vec3<f32>(0.16, 0.82, 0.98) * sub_c * depth_sub * edge_fade * up_w * frame.toon_water_params.w * 0.36;
    }
  }

  if (!bypass) {
    color += blackbody_rgb(temp_k);
    if (inst.extra_flags.w <= 0.5 && inst.skin_meta.z < 0.5) {
      color += frame.accent_rgb.rgb * exotic_flux * 0.14;
    }
    if (exotic_flux > 0.01) {
      color += custom_emissive * exotic_flux;
    }

    let fog_d = length(frame.camera_pos.xyz - in.world_pos);
    let fog_f = 1.0 - exp(-fog_d * frame.fog_params.w * exp(-max(in.world_pos.y, 0.0) * 0.25));
    color = mix(color, frame.fog_params.rgb, clamp(fog_f, 0.0, 0.72));
  }

  return vec4<f32>(max(color, vec3<f32>(0.0)), alpha);
}

@fragment
fn fs_main(in: VsOut) -> @location(0) vec4<f32> {
  let out = fs_shade(in);
  let inst = instances[in.inst_idx];
  let is_gizmo = inst.surface_ratios.z > 0.5 && inst.pbr_state.w > 1.5;
  let clip_ceil = frame.fx_flags.z > 1.5 && in.world_pos.y > frame.fx_flags.z;
  let clip_wall =
    in.world_pos.y > 0.05 &&
    (in.world_pos.x < frame.cutaway_xz.x ||
      in.world_pos.x > frame.cutaway_xz.y ||
      in.world_pos.z < frame.cutaway_xz.z ||
      in.world_pos.z > frame.cutaway_xz.w);
  if (!is_gizmo && (clip_ceil || clip_wall)) {
    discard;
  }
  return out;
}

@fragment
fn fs_cutout(in: VsOut) -> @location(0) vec4<f32> {
  let out = fs_shade(in);
  let inst = instances[in.inst_idx];
  let is_gizmo = inst.surface_ratios.z > 0.5 && inst.pbr_state.w > 1.5;
  let clip_ceil = frame.fx_flags.z > 1.5 && in.world_pos.y > frame.fx_flags.z;
  let clip_wall =
    in.world_pos.y > 0.05 &&
    (in.world_pos.x < frame.cutaway_xz.x ||
      in.world_pos.x > frame.cutaway_xz.y ||
      in.world_pos.z < frame.cutaway_xz.z ||
      in.world_pos.z > frame.cutaway_xz.w);
  if (out.a < 0.5 || (!is_gizmo && (clip_ceil || clip_wall))) {
    discard;
  }
  return vec4<f32>(out.rgb, 1.0);
}
`;

export const SHADOW_DEPTH_WGSL = /* wgsl */ `
struct ShadowUniforms {
  light_vp: mat4x4<f32>,
  light_pos_radius: vec4<f32>,
  shadow_params: vec4<f32>,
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
`;

export const POST_TONEMAP_WGSL = /* wgsl */ `
struct PostUniforms {
  params: vec4<f32>, // x = exposure, y = bloom_intensity, z = bloom_threshold, w = output_is_srgb
  grade: vec4<f32>,  // x = contrast, y = vignette_strength, z = 0, w = 0
};

@group(0) @binding(0) var<uniform> post: PostUniforms;
@group(0) @binding(1) var hdr_tex: texture_2d<f32>;
@group(0) @binding(2) var hdr_sampler: sampler;

struct VsOut {
  @builtin(position) pos: vec4<f32>,
  @location(0) uv: vec2<f32>,
};

@vertex
fn vs_main(@builtin(vertex_index) vid: u32) -> VsOut {
  var positions = array<vec2<f32>, 3>(
    vec2<f32>(-1.0, -1.0),
    vec2<f32>( 3.0, -1.0),
    vec2<f32>(-1.0,  3.0),
  );
  let p = positions[vid];
  var out: VsOut;
  out.pos = vec4<f32>(p, 0.0, 1.0);
  out.uv = vec2<f32>(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5);
  return out;
}

fn soft_bloom(uv: vec2<f32>, thresh: f32) -> vec3<f32> {
  let dims = vec2<f32>(textureDimensions(hdr_tex));
  let t1 = 2.0 / max(dims, vec2<f32>(1.0));
  let t2 = 5.0 / max(dims, vec2<f32>(1.0));
  let offsets = array<vec2<f32>, 9>(
    vec2<f32>(0.0, 0.0),
    vec2<f32>(-t1.x, -t1.y), vec2<f32>(t1.x, -t1.y),
    vec2<f32>(-t1.x,  t1.y), vec2<f32>(t1.x,  t1.y),
    vec2<f32>(-t2.x,  0.0),  vec2<f32>(t2.x,  0.0),
    vec2<f32>(0.0,  -t2.y),  vec2<f32>(0.0,   t2.y),
  );
  let weights = array<f32, 9>(0.20, 0.12, 0.12, 0.12, 0.12, 0.08, 0.08, 0.08, 0.08);
  var acc = vec3<f32>(0.0);
  for (var i = 0u; i < 9u; i = i + 1u) {
    let s = textureSampleLevel(hdr_tex, hdr_sampler, uv + offsets[i], 0.0).rgb;
    let luma = dot(s, vec3<f32>(0.2126, 0.7152, 0.0722));
    let rq = clamp(luma - thresh + 0.25, 0.0, 0.5);
    let soft = (rq * rq) / 1.0;
    let weight = max(luma - thresh, soft) / max(luma, 0.0001);
    acc += s * weight * weights[i];
  }
  return acc;
}

fn agx_default_contrast_approx(x: vec3<f32>) -> vec3<f32> {
  let x2 = x * x;
  let x4 = x2 * x2;
  return 15.5 * x4 * x2
       - 40.14 * x4 * x
       + 31.96 * x4
       - 6.868 * x2 * x
       + 0.4298 * x2
       + 0.1191 * x
       - 0.00232;
}

fn agx_tonemap(val: vec3<f32>) -> vec3<f32> {
  let agx_mat = mat3x3<f32>(
    vec3<f32>(0.84247906, 0.04232824, 0.04237565),
    vec3<f32>(0.07843360, 0.87846864, 0.07843360),
    vec3<f32>(0.07922375, 0.07916613, 0.87914297),
  );
  let agx_out_mat = mat3x3<f32>(
    vec3<f32>( 1.19687900, -0.05289685, -0.05297163),
    vec3<f32>(-0.09802088,  1.15190313, -0.09804345),
    vec3<f32>(-0.09902974, -0.09896118,  1.15107367),
  );
  let min_ev = -12.47393;
  let max_ev = 4.026069;
  var v = agx_mat * max(val, vec3<f32>(1e-6));
  v = clamp(log2(v), vec3<f32>(min_ev), vec3<f32>(max_ev));
  v = (v - min_ev) / (max_ev - min_ev);
  v = agx_default_contrast_approx(v);
  v = agx_out_mat * v;
  return clamp(v, vec3<f32>(0.0), vec3<f32>(1.0));
}

fn aces_filmic_tonemap(x: vec3<f32>) -> vec3<f32> {
  let a = 2.51;
  let b = 0.03;
  let c = 2.43;
  let d = 0.59;
  let e = 0.14;
  return clamp((x * (a * x + b)) / (x * (c * x + d) + e), vec3<f32>(0.0), vec3<f32>(1.0));
}

@fragment
fn fs_main(in: VsOut) -> @location(0) vec4<f32> {
  let hdr = textureSampleLevel(hdr_tex, hdr_sampler, in.uv, 0.0).rgb;
  let bloom = soft_bloom(in.uv, post.params.z) * post.params.y;
  let exposed = (hdr + bloom) * post.params.x;

  var mapped = agx_tonemap(exposed);
  let map_luma = dot(mapped, vec3<f32>(0.2126, 0.7152, 0.0722));
  mapped = clamp(mix(vec3<f32>(map_luma), mapped, 1.08), vec3<f32>(0.0), vec3<f32>(1.0));
  let contrast = max(post.grade.x, 0.5);
  mapped = clamp((mapped - 0.5) * contrast + 0.5, vec3<f32>(0.0), vec3<f32>(1.0));

  let vig_dist = length(in.uv - vec2<f32>(0.5, 0.5));
  let vig = 1.0 - smoothstep(0.45, 0.92, vig_dist) * post.grade.y;
  mapped *= vig;

  // agx_tonemap already outputs display-encoded sRGB:
  // - On hardware sRGB swapchains (post.params.w > 0.5), convert back to linear so hardware encodes cleanly.
  // - On linear/unorm swapchains (post.params.w <= 0.5), output sRGB directly with zero double-gamma.
  if (post.params.w > 0.5) {
    return vec4<f32>(pow(max(mapped, vec3<f32>(0.0)), vec3<f32>(2.2)), 1.0);
  }
  return vec4<f32>(mapped, 1.0);
}
`;
