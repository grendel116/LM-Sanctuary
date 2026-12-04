struct FrameUniforms {
  view_proj: mat4x4<f32>,
  camera_pos: vec4<f32>,   // xyz, w = time_s
  ambient_rgb: vec4<f32>,  // xyz, w = exposure
  accent_rgb: vec4<f32>,   // xyz, w = ab_bypass (0.0 or 1.0)
  fx_flags: vec4<f32>,     // x = detail_str, y = wetness_on, z = heat_haze_on, w = bloom_int
  brazier_lights: array<vec4<f32>, 4>, // xyz pos, w = intensity
};

struct InstanceData {
  model_col0: vec4<f32>,
  model_col1: vec4<f32>,
  model_col2: vec4<f32>,
  model_col3: vec4<f32>,
  albedo_metallic: vec4<f32>,     // rgb, metallic
  pbr_state: vec4<f32>,           // roughness, subsurface, temp_k, exotic_flux
  surface_ratios: vec4<f32>,      // oxidation, wetness, oil_coat, char_ratio
  extra_flags: vec4<f32>,         // thin_film, glint_density, is_water (0/1), is_wing (0/1)
};

@group(0) @binding(0) var<uniform> frame: FrameUniforms;
@group(0) @binding(1) var<storage, read> instances: array<InstanceData>;

struct VsOut {
  @builtin(position) clip_pos: vec4<f32>,
  @location(0) world_pos: vec3<f32>,
  @location(1) world_norm: vec3<f32>,
  @location(2) @interpolate(flat) inst_idx: u32,
};

fn hash31(p: vec3<f32>) -> f32 {
  var q = fract(p * 0.1031);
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

@vertex
fn vs_main(
  @location(0) pos: vec3<f32>,
  @location(1) norm: vec3<f32>,
  @builtin(instance_index) idx: u32,
) -> VsOut {
  let inst = instances[idx];
  let model = mat4x4<f32>(inst.model_col0, inst.model_col1, inst.model_col2, inst.model_col3);

  var local_pos = pos;
  if (inst.extra_flags.z > 0.5) {
    // Animated water pool surface ripple
    let wave = sin(pos.x * 9.0 + frame.camera_pos.w * 2.2) * cos(pos.z * 9.0 - frame.camera_pos.w * 1.8);
    local_pos.y += wave * 0.014;
  } else if (inst.extra_flags.w > 0.5) {
    // Sebile wing flutter
    let flutter = sin(frame.camera_pos.w * 5.5 + abs(pos.x) * 4.0) * 0.09 * abs(pos.x);
    local_pos.z += flutter;
  }

  let wp = (model * vec4<f32>(local_pos, 1.0)).xyz;
  let wn = normalize((model * vec4<f32>(norm, 0.0)).xyz);

  var out: VsOut;
  out.clip_pos = frame.view_proj * vec4<f32>(wp, 1.0);
  out.world_pos = wp;
  out.world_norm = wn;
  out.inst_idx = idx;
  return out;
}

@fragment
fn fs_main(in: VsOut) -> @location(0) vec4<f32> {
  let inst = instances[in.inst_idx];
  let bypass = frame.accent_rgb.w > 0.5;
  let time_s = frame.camera_pos.w;

  var albedo = inst.albedo_metallic.rgb;
  var metallic = inst.albedo_metallic.a;
  var roughness = max(inst.pbr_state.x, 0.04);
  let subsurface = inst.pbr_state.y;
  let temp_k = inst.pbr_state.z;
  let exotic_flux = inst.pbr_state.w;

  let oxidation = inst.surface_ratios.x;
  let wetness = inst.surface_ratios.y;
  let char_ratio = inst.surface_ratios.w;
  let thin_film = inst.extra_flags.x;
  let glint_density = inst.extra_flags.y;
  let is_water = inst.extra_flags.z > 0.5;

  let n_val = triplanar_noise(in.world_pos * 1.8, in.world_norm);

  if (!bypass) {
    // DetailMaps micro-variation
    let detail_str = frame.fx_flags.x * 0.16;
    albedo *= 1.0 + (n_val - 0.5) * detail_str;

    // Oxidation / rust
    if (oxidation > 0.01) {
      let mask = smoothstep(1.0 - oxidation, 1.0 - oxidation + 0.25, n_val);
      albedo = mix(albedo, vec3<f32>(0.45, 0.19, 0.09), mask);
      metallic = mix(metallic, 0.0, mask);
      roughness = mix(roughness, 0.9, mask);
    }

    // Charring
    if (char_ratio > 0.01) {
      albedo = mix(albedo, vec3<f32>(0.06, 0.06, 0.07), char_ratio);
      roughness = mix(roughness, 0.92, char_ratio);
    }

    // WetnessEffects porosity darkening + specular gloss
    if (wetness > 0.01 && frame.fx_flags.y > 0.5) {
      albedo *= mix(1.0, 0.58, wetness);
      roughness = mix(roughness, 0.05, wetness);
    }
  }

  let V = normalize(frame.camera_pos.xyz - in.world_pos);
  let N = normalize(in.world_norm);
  let ndotv = max(dot(N, V), 0.001);

  // Chromatic thin-film iridescence (e.g. Sebile's chromatic bikini & Ex wings)
  if (!bypass && thin_film > 0.05) {
    let phase = (1.0 - ndotv) * 6.28318 + time_s * 0.8;
    let irid = 0.5 + 0.5 * vec3<f32>(sin(phase), sin(phase + 2.094), sin(phase + 4.188));
    albedo = mix(albedo, irid, thin_film * 0.65);
  }

  // Water pool caustics + Fresnel reflection
  if (is_water) {
    let c1 = sin(in.world_pos.x * 5.2 + time_s * 1.9) * sin(in.world_pos.z * 5.4 - time_s * 1.4);
    let caustic = max(c1, 0.0) * 0.28;
    let fresnel = pow(1.0 - ndotv, 4.0);
    albedo = mix(vec3<f32>(0.07, 0.14, 0.22) + frame.accent_rgb.rgb * caustic, frame.accent_rgb.rgb * 0.55, fresnel);
    roughness = 0.05;
  }

  // Direct lighting from 4 clustered Sanctuary braziers + overhead amethyst key
  var color = albedo * frame.ambient_rgb.rgb * 1.35;
  let f0 = mix(vec3<f32>(0.04), albedo, metallic);

  for (var i = 0u; i < 4u; i = i + 1u) {
    let lp = frame.brazier_lights[i].xyz;
    let lint = frame.brazier_lights[i].w;
    let to_l = lp - in.world_pos;
    let dist = max(length(to_l), 0.25);
    let L = to_l / dist;
    let atten = lint / (1.0 + 0.14 * dist + 0.07 * dist * dist);
    let ndotl = max(dot(N, L), 0.0);
    let H = normalize(L + V);
    let spec_pow = mix(128.0, 6.0, roughness);
    let spec = pow(max(dot(N, H), 0.0), spec_pow) * (1.0 - roughness * 0.7);
    let light_col = vec3<f32>(1.0, 0.58, 0.26) * atten;
    color += (albedo * (1.0 - metallic * 0.75) * ndotl + f0 * spec) * light_col;

    if (!bypass && subsurface > 0.05) {
      let wrap = max(dot(-N, L) * 0.5 + 0.5, 0.0);
      color += albedo * subsurface * wrap * light_col * 0.35;
    }
  }

  // Subtle overhead Sanctuary amethyst fill
  let sky_L = normalize(vec3<f32>(0.15, 0.95, 0.2));
  let sky_ndotl = max(dot(N, sky_L), 0.0);
  color += albedo * frame.accent_rgb.rgb * (0.28 * sky_ndotl);

  // Stochastic microfacet glint
  if (!bypass && glint_density > 0.1) {
    let g_cell = floor(in.world_pos * 48.0);
    let rnd = hash31(g_cell);
    if (rnd > 0.965) {
      color += vec3<f32>(1.0, 0.95, 1.0) * glint_density * 0.45;
    }
  }

  // Blackbody thermal emission (braziers) + Ex wing pulse
  color += blackbody_rgb(temp_k);
  if (exotic_flux > 0.05) {
    let pulse = 0.75 + 0.25 * sin(time_s * 3.1);
    color += frame.accent_rgb.rgb * (exotic_flux * pulse * 0.55);
  }

  // Simple exponential height fog + RenoDX/ACES-like tonemap
  if (!bypass) {
    let cam_dist = length(frame.camera_pos.xyz - in.world_pos);
    let fog_f = 1.0 - exp(-cam_dist * 0.018);
    color = mix(color, frame.ambient_rgb.rgb * 0.9, clamp(fog_f, 0.0, 0.55));
  }

  color *= frame.ambient_rgb.w;
  // ACES filmic approximation
  let a = 2.51;
  let b = 0.03;
  let c = 2.43;
  let d = 0.59;
  let e = 0.14;
  let mapped = clamp((color * (a * color + b)) / (color * (c * color + d) + e), vec3<f32>(0.0), vec3<f32>(1.0));
  return vec4<f32>(pow(mapped, vec3<f32>(1.0 / 2.2)), select(1.0, 0.86, is_water));
}
