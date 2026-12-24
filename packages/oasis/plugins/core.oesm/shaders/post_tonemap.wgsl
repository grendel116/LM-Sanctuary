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

// Hue-preserving AgX-style filmic curve (prevents orange/cyan hue shifts)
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
