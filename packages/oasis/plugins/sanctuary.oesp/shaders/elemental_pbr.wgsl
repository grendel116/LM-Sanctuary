// Oasis Sanctuary Chiaroscuro & Deep Sapphire Water Override (staging.oesl)
// Preserves deep velvety indigo shadows, crisp specular stone reflections, and deep saturated
// sapphire-cerulean pool water with shimmering golden candle/brazier reflections.

struct FrameUniforms {
  view_proj: mat4x4<f32>,
  camera_pos: vec4<f32>,     // xyz, w = time_s
  ambient_top: vec4<f32>,    // rgb, w = exposure
  ambient_bottom: vec4<f32>, // rgb, w = light_count
  accent_rgb: vec4<f32>,     // rgb, w = ab_bypass
  fx_flags: vec4<f32>,       // x = detail_str, y = wetness_on, z = heat_haze_on, w = capsule_count
  fog_params: vec4<f32>,     // rgb = fog_color, w = fog_density
};

struct InstanceData {
  model_col0: vec4<f32>,
  model_col1: vec4<f32>,
  model_col2: vec4<f32>,
  model_col3: vec4<f32>,
  albedo_metallic: vec4<f32>,  // rgb, metallic
  pbr_state: vec4<f32>,        // roughness, subsurface, temp_k, exotic_flux
  surface_ratios: vec4<f32>,   // oxidation, wetness, oil_coat, char_ratio
  extra_flags: vec4<f32>,      // thin_film, glint_density, is_water, is_wing
  skin_meta: vec4<f32>,        // reserved, palette_offset, has_maps, roughness_floor
  elem_ratios: vec4<f32>,      // x = organic_ratio, y = mineral_ratio, z = fiber_ratio, w = fluid_ratio
};

struct GpuLight {
  pos_radius: vec4<f32>,       // xyz, w = radius_m
  color_intensity: vec4<f32>,  // rgb, w = intensity
  dir_inner: vec4<f32>,        // xyz, w = cos_inner
  flags_outer: vec4<f32>,      // x = kind (0=Omni,1=Spot), y = cos_outer, z = shadow_tile (-1=none), w = source_radius_m
  shadow_vp: mat4x4<f32>,
};

struct GpuCapsule {
  p0_r: vec4<f32>,             // xyz, w = radius
  p1_owner: vec4<f32>,         // xyz, w = owner_palette_offset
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

  var local_pos = (skin * vec4<f32>(pos, 1.0)).xyz;
  let local_norm = normalize((skin * vec4<f32>(norm, 0.0)).xyz);
  let local_tan = normalize((skin * vec4<f32>(tangent.xyz, 0.0)).xyz);

  if (inst.extra_flags.z > 0.5) {
    let t = frame.camera_pos.w;
    let w1 = sin(local_pos.x * 18.0 + t * 2.1) * cos(local_pos.z * 16.0 - t * 1.7);
    let w2 = sin((local_pos.x + local_pos.z) * 26.0 - t * 2.9);
    local_pos.y += (w1 * 0.008 + w2 * 0.004);
  } else if (inst.extra_flags.w > 0.5) {
    let flutter = sin(frame.camera_pos.w * 5.2 + abs(local_pos.x) * 4.5) * 0.075 * abs(local_pos.x);
    local_pos.z += flutter;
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

fn point_shadow_projection(L: vec3<f32>) -> vec4<f32> {
  let a = abs(L);
  var face = 0u;
  var face_pos = vec2<f32>(L.z, L.y);
  var depth = a.x;
  if (a.x >= a.y && a.x >= a.z) {
    if (L.x < 0.0) {
      face = 1u;
      face_pos.x = -L.z;
    }
  } else if (a.y >= a.z) {
    depth = a.y;
    face = select(3u, 2u, L.y >= 0.0);
    face_pos = vec2<f32>(L.x, select(-L.z, L.z, L.y >= 0.0));
  } else {
    depth = a.z;
    face = select(5u, 4u, L.z >= 0.0);
    face_pos = vec2<f32>(select(L.x, -L.x, L.z >= 0.0), L.y);
  }
  return vec4<f32>(face_pos, depth, f32(face));
}

fn sample_shadow_atlas(world_pos: vec3<f32>, world_norm: vec3<f32>, light: GpuLight) -> f32 {
  if (light.flags_outer.z < 0.0) {
    return 1.0;
  }
  let base_tile = u32(light.flags_outer.z);
  let rot = hash31(floor(world_pos * 120.0)) * 6.28318;
  let spread = (1.5 + light.flags_outer.w * 4.5) / 4096.0;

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
    let tx = f32(base_tile % 8u) * 0.125;
    let ty = f32(base_tile / 8u) * 0.125;
    let atlas_uv = vec2<f32>(tx + uv_tile.x * 0.125, ty + uv_tile.y * 0.125);
    let pad = 2.0 / 4096.0;
    return sample_shadow_pcf9(atlas_uv, ndc.z, spread, vec2<f32>(tx + pad, ty + pad), vec2<f32>(tx + 0.125 - pad, ty + 0.125 - pad), rot);
  }

  let L = (world_pos + world_norm * 0.042) - light.pos_radius.xyz;
  let projected = point_shadow_projection(L);
  let depth = projected.z;
  if (depth <= 0.1) {
    return 1.0;
  }
  let tile = base_tile + u32(projected.w);
  let uv_tile = vec2<f32>(projected.x / depth * 0.5 + 0.5, 0.5 - projected.y / depth * 0.5);
  let far = max(light.pos_radius.w, 2.0);
  let cmp_z = far / (far - 0.1) * (1.0 - 0.1 / max(depth - 0.03, 0.1));
  let tx = f32(tile % 8u) * 0.125;
  let ty = f32(tile / 8u) * 0.125;
  let atlas_uv = vec2<f32>(tx + uv_tile.x * 0.125, ty + uv_tile.y * 0.125);
  let pad = 2.0 / 4096.0;
  let soft_spread = (1.5 + min(10.0, light.flags_outer.w * 256.0 / length(L))) / 4096.0;
  return sample_shadow_pcf9(atlas_uv, cmp_z, soft_spread, vec2<f32>(tx + pad, ty + pad), vec2<f32>(tx + 0.125 - pad, ty + 0.125 - pad), rot);
}

fn capsule_shadow_factor(world_pos: vec3<f32>, l_dir: vec3<f32>, light_dist: f32, owner_palette: f32) -> f32 {
  let count = min(u32(frame.fx_flags.w), 64u);
  var vis = 1.0;
  for (var i = 0u; i < count; i = i + 1u) {
    let cap = capsules[i];
    if (owner_palette >= 0.0 && abs(cap.p1_owner.w - owner_palette) < 0.5) {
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
  let p1 = xz * 2.4 + vec2<f32>(t * 0.30, -t * 0.22);
  let p2 = xz * 3.1 + vec2<f32>(-t * 0.25, t * 0.32);
  let c1 = abs(sin(p1.x + sin(p1.y * 1.3)) + cos(p1.y + cos(p1.x * 1.2)));
  let c2 = abs(sin(p2.x - cos(p2.y * 1.1)) + cos(p2.y + sin(p2.x * 1.4)));
  let net = pow(clamp(1.0 - min(c1, c2) * 0.48, 0.0, 1.0), 4.2);
  return net;
}

fn fs_shade(in: VsOut) -> vec4<f32> {
  let inst = instances[in.inst_idx];
  let bypass = frame.accent_rgb.w > 0.5;
  let time_s = frame.camera_pos.w;

  let organic_r = inst.elem_ratios.x;
  let mineral_r = inst.elem_ratios.y;
  let fiber_r = inst.elem_ratios.z;
  let fluid_r = inst.elem_ratios.w;

  var albedo = inst.albedo_metallic.rgb;
  var metallic = inst.albedo_metallic.a;
  var roughness = max(inst.pbr_state.x, inst.skin_meta.w);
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

  if (!bypass && inst.skin_meta.z > 0.5) {
    let tex_diff = textureSample(diffuse_tex, tex_sampler, in.uv);
    let diff_lin = pow(max(tex_diff.rgb, vec3<f32>(0.0)), vec3<f32>(2.2));
    let tex_norm = textureSample(normal_tex, tex_sampler, in.uv).xyz * 2.0 - 1.0;
    let tex_pbr = textureSample(pbr_tex, tex_sampler, in.uv);
    let tex_emit = pow(max(textureSample(emissive_tex, tex_sampler, in.uv).rgb, vec3<f32>(0.0)), vec3<f32>(2.2));

    let tex_blend = select(1.0, 0.88, inst.skin_meta.x > 0.5);
    albedo = mix(albedo, albedo * diff_lin, tex_blend);
    tex_alpha = tex_diff.a;
    let T = normalize(in.world_tangent.xyz);
    let B = normalize(cross(N, T)) * in.world_tangent.w;
    let norm_scale = select(0.55, 0.16, inst.skin_meta.x > 0.5);
    N = normalize(T * (tex_norm.x * norm_scale) + B * (tex_norm.y * norm_scale) + N * max(tex_norm.z, 0.2));
    subsurface = clamp(subsurface * (0.65 + tex_pbr.r * 0.55), 0.0, 1.0);
    // Let baked roughness map directly author glossy tiles & honed stone specular reflections
    let rough_blend = select(0.85, 0.45, inst.skin_meta.x > 0.5);
    roughness = max(mix(roughness, tex_pbr.g, rough_blend), inst.skin_meta.w);
    // Crisp baked crevice AO grounding pilasters, Gothic arches, moldings, and alcoves
    let ao_floor = select(0.32, 0.78, inst.skin_meta.x > 0.5);
    ao = mix(ao_floor, 1.0, tex_pbr.b);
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

    // Fine honed stone tile joints & glossy wet margin near pool deck
    if (mineral_r > 0.55 && fiber_r < 0.08 && abs(N.y) > 0.85 && in.world_pos.y < 0.18) {
      let tile_uv = in.world_pos.xz * 0.85;
      let f = fract(tile_uv);
      let cell_id = floor(tile_uv);
      let edge = min(min(f.x, 1.0 - f.x), min(f.y, 1.0 - f.y));
      let mortar = smoothstep(0.0, 0.032, edge);
      let bevel_x = smoothstep(0.06, 0.0, f.x) - smoothstep(0.94, 1.0, f.x);
      let bevel_z = smoothstep(0.06, 0.0, f.y) - smoothstep(0.94, 1.0, f.y);
      N = normalize(N + vec3<f32>(bevel_x * 0.10, 0.0, bevel_z * 0.10));
      let tile_var = 0.92 + hash21(cell_id) * 0.14;
      albedo *= tile_var * mix(0.45, 1.0, mortar);
      roughness = mix(0.75, min(roughness, 0.42), mortar);

      let pool_d = max(abs(in.world_pos.x), abs(in.world_pos.z));
      if (pool_d < 3.6 && in.world_pos.y < 0.35) {
        let rim_wet = smoothstep(3.6, 2.9, pool_d);
        albedo *= mix(1.0, 0.62, rim_wet);
        roughness = mix(roughness, 0.14, rim_wet);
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
      let r1 = sin(w_uv.x * 8.5 + time_s * 1.9) * cos(w_uv.y * 8.0 - time_s * 1.6);
      let r2 = sin((w_uv.x - w_uv.y) * 13.5 - time_s * 2.4);
      N = normalize(vec3<f32>(r1 * 0.065 + r2 * 0.035, 1.0, r1 * 0.065 - r2 * 0.035));
      roughness = 0.04;
    }
  }

  let is_water = (fluid_r > 0.5 || inst.extra_flags.z > 0.5);
  let is_ice = !bypass && (mineral_r > 0.4 && fiber_r < 0.08 && temp_k < 273.15);
  let f0 = mix(vec3<f32>(0.04), albedo, metallic);
  let light_count = min(u32(frame.ambient_bottom.w), 256u);
  var glint_base = 0.0;
  if (!bypass && inst.extra_flags.y > 0.05) {
    glint_base = pow(hash31(floor(in.world_pos * 64.0)), 18.0) * inst.extra_flags.y * 0.35;
  }
  var direct = vec3<f32>(0.0);
  var water_spec = vec3<f32>(0.0);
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

    let rough_eff = clamp(roughness + light.flags_outer.w / (2.0 * max(raw_d, 0.25)), 0.035, 1.0);
    let a = rough_eff * rough_eff;
    let a2 = a * a;
    let k = (rough_eff + 1.0) * (rough_eff + 1.0) / 8.0;

    let f = fresnel_schlick(vdoth, f0);
    let k_d = (vec3<f32>(1.0) - f) * (1.0 - metallic);
    var spec = (ggx_d(ndoth, a2) * smith_g(ndotv, ndotl, k) * f) / max(4.0 * ndotv * ndotl, 0.001);
    if (glint_base > 0.0) {
      spec += vec3<f32>(glint_base * pow(ndoth, 8.0));
    }

    if (is_water) {
      // Crisp shimmering candle & brazier specular reflections across dark water ripples
      let water_a = 0.065;
      let w_spec = ggx_d(ndoth, water_a * water_a) * fresnel_schlick(vdoth, vec3<f32>(0.05)) * 0.28;
      water_spec += w_spec * ndotl * radiance;
    }

    if (!bypass && inst.skin_meta.x > 1.5) {
      let t_hair = normalize(in.world_tangent.xyz);
      let t1 = normalize(t_hair + N * -0.09);
      let t2 = normalize(t_hair + N * 0.14);
      let th1 = dot(t1, H);
      let th2 = dot(t2, H);
      let sin1 = sqrt(max(1.0 - th1 * th1, 0.0));
      let sin2 = sqrt(max(1.0 - th2 * th2, 0.0));
      let exp1 = mix(46.0, 140.0, wetness);
      let lobe1 = pow(sin1, exp1) * 0.55;
      let lobe2 = pow(sin2, 22.0) * 0.35 * mix(albedo * 1.35, vec3<f32>(1.0), 0.25);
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

  let hemi = N.y * 0.5 + 0.5;
  let dial_ambient = mix(frame.ambient_bottom.rgb, frame.ambient_top.rgb, hemi) * ao;
  var color = albedo * dial_ambient + direct * mix(0.60, 1.0, ao);

  if (!bypass && organic_r > 0.1) {
    let rim = pow(1.0 - ndotv, 3.5) * 0.18 * organic_r;
    color += light_sum * rim * 0.22;
  }

  if (!bypass && is_water) {
    // Deep saturated cerulean/sapphire pool water (never blown out to milky white)
    // with turquoise underwater caustics and golden light reflections
    let caustics = water_caustics(in.world_pos.xz, time_s);
    let edge_d = max(abs(in.local_pos.x), abs(in.local_pos.z));
    let deep_sapphire = vec3<f32>(0.008, 0.055, 0.19);
    let mid_cerulean = vec3<f32>(0.015, 0.20, 0.48);
    let caustic_cyan = vec3<f32>(0.04, 0.42, 0.78);
    let depth_col = mix(mid_cerulean, deep_sapphire, clamp(1.0 - edge_d * 1.35, 0.0, 1.0));
    let rim_ring = smoothstep(0.45, 0.498, edge_d);
    let fres = pow(1.0 - ndotv, 4.2);
    var cap_ripple = 0.0;
    let cap_count = min(u32(frame.fx_flags.w), 64u);
    for (var ci = 0u; ci < cap_count; ci = ci + 1u) {
      let cap = capsules[ci];
      if (cap.p0_r.y < 0.5) {
        let d_xz = length(in.world_pos.xz - cap.p0_r.xz);
        let ring = sin(d_xz * 26.0 - time_s * 5.0) * 0.5 + 0.5;
        cap_ripple = max(cap_ripple, ring * smoothstep(0.75, 0.15, d_xz));
      }
    }
    color = depth_col
          + caustic_cyan * (caustics * 0.55)
          + vec3<f32>(0.08, 0.35, 0.62) * (rim_ring * 0.18 + cap_ripple * 0.32 + fres * 0.22)
          + water_spec;
    alpha = clamp(0.78 + fres * 0.16 + rim_ring * 0.12, 0.0, 0.96);
  } else if (!bypass && inst.extra_flags.w > 0.5) {
    let u_wing = clamp(abs(in.local_pos.x) * 1.45, 0.0, 1.0);
    let v_wing = clamp((in.local_pos.y - 0.85) * 1.6, 0.0, 1.0);
    let vein = pow(abs(sin(u_wing * 14.0 + sin(v_wing * 9.0) * 1.5)), 8.0) * 0.55
             + pow(abs(sin(v_wing * 18.0 - u_wing * 6.0)), 10.0) * 0.45;
    let fres = pow(1.0 - ndotv, 2.6);
    let film = 0.5 + 0.5 * cos(6.28318 * (ndotv * 1.6 + u_wing * 0.7) + vec3<f32>(0.0, 2.1, 4.2));
    let mem_col = mix(albedo, mix(vec3<f32>(0.76, 0.52, 0.98), film, 0.32), clamp(vein + fres * 0.45, 0.0, 1.0));
    let glow = clamp(exotic_flux, 0.0, 1.35) * (0.12 + 0.22 * vein + 0.14 * fres);
    color = color * 0.78 + mem_col * (0.14 + glow + fres * 0.18);
    alpha = clamp(0.32 + vein * 0.36 + fres * 0.24, 0.0, 0.88);
  } else if (!bypass && inst.extra_flags.x > 0.02) {
    let film = 0.5 + 0.5 * cos(6.28318 * (ndotv * 1.4 + time_s * 0.2) + vec3<f32>(0.0, 2.1, 4.2));
    let incident = clamp(dial_ambient + light_sum * 0.45, vec3<f32>(0.02), vec3<f32>(1.2));
    color += film * incident * inst.extra_flags.x * 0.18 * (1.0 - ndotv);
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
  return fs_shade(in);
}

@fragment
fn fs_cutout(in: VsOut) -> @location(0) vec4<f32> {
  let out = fs_shade(in);
  if (out.a < 0.05) {
    discard;
  }
  return out;
}
