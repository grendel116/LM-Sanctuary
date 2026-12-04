struct HudUniforms {
    is_srgb: f32,
    screen_w: f32,
    screen_h: f32,
    _pad: f32,
};

@group(0) @binding(0) var<uniform> u: HudUniforms;
@group(0) @binding(1) var font_tex: texture_2d<f32>;
@group(0) @binding(2) var font_samp: sampler;

struct VsIn {
    @location(0) pos_ndc: vec2<f32>,
    @location(1) uv: vec2<f32>,
    @location(2) color: vec4<f32>,
    @location(3) kind: f32,
    @location(4) param: f32,
};

struct VsOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) color: vec4<f32>,
    @location(2) kind: f32,
    @location(3) param: f32,
};

@vertex
fn vs_main(v: VsIn) -> VsOut {
    var out: VsOut;
    out.clip = vec4<f32>(v.pos_ndc, 0.0, 1.0);
    out.uv = v.uv;
    out.color = v.color;
    out.kind = v.kind;
    out.param = v.param;
    return out;
}

fn srgb_to_output(col: vec3<f32>) -> vec3<f32> {
    if (u.is_srgb > 0.5) {
        return pow(max(col, vec3<f32>(0.0)), vec3<f32>(2.2));
    }
    return col;
}

@fragment
fn fs_main(in: VsOut) -> @location(0) vec4<f32> {
    let duv = vec2<f32>(abs(dpdx(in.uv.x)), abs(dpdy(in.uv.y)));

    if (in.kind < 0.5) {
        // 0: Glyph atlas quad
        let tex_a = textureSample(font_tex, font_samp, in.uv).a;
        let a = tex_a * in.color.a;
        if (a < 0.02) {
            discard;
        }
        return vec4<f32>(srgb_to_output(in.color.rgb), a);
    }

    if (in.kind < 1.5) {
        // 1: Rounded SDF pill card (param = width / height)
        let aspect = max(in.param, 1.0);
        let p = (in.uv - vec2<f32>(0.5, 0.5)) * vec2<f32>(aspect, 1.0);
        let half_b = vec2<f32>(aspect * 0.5 - 0.16, 0.5 - 0.16);
        let q = abs(p) - half_b;
        let d = length(max(q, vec2<f32>(0.0))) + min(max(q.x, q.y), 0.0) - 0.16;
        let fill_a = 1.0 - smoothstep(-0.04, 0.04, d);
        if (fill_a < 0.01) {
            discard;
        }
        let rim = smoothstep(-0.08, -0.02, d) * (1.0 - smoothstep(-0.02, 0.03, d));
        let rgb = mix(in.color.rgb, vec3<f32>(0.68, 0.42, 0.98), rim * 0.55);
        return vec4<f32>(srgb_to_output(rgb), in.color.a * fill_a);
    }

    if (in.kind < 2.5) {
        // 2: Radial hold-to-lift progress ring (param = 0..1)
        let p = (in.uv - vec2<f32>(0.5, 0.5)) * 2.0;
        let r = length(p);
        let ring = smoothstep(0.56, 0.64, r) * (1.0 - smoothstep(0.84, 0.92, r));
        if (ring < 0.01) {
            discard;
        }
        // Clockwise from top (12 o'clock)
        let ang = atan2(p.x, -p.y);
        let frac = select(ang, ang + 6.28318530, ang < 0.0) / 6.28318530;
        let filled = step(frac, clamp(in.param, 0.0, 1.0));
        let col = mix(vec3<f32>(0.22, 0.18, 0.30), in.color.rgb, filled);
        let a = ring * mix(0.45, in.color.a, filled);
        return vec4<f32>(srgb_to_output(col), a);
    }

    if (in.kind < 3.5) {
        // 3: Rotated diamond target pip
        let p = (in.uv - vec2<f32>(0.5, 0.5)) * 2.0;
        let d = abs(p.x) + abs(p.y);
        let outer = 1.0 - smoothstep(0.78, 0.94, d);
        if (outer < 0.01) {
            discard;
        }
        let core = 1.0 - smoothstep(0.32, 0.48, d);
        let col = mix(vec3<f32>(0.08, 0.05, 0.14), in.color.rgb, core);
        return vec4<f32>(srgb_to_output(col), in.color.a * outer);
    }

    // 4: Pixel-crisp UI card / flat backdrop (param <= 0.05 = flat quad, > 0.05 = pixel corner radius)
    if (in.param <= 0.05) {
        return vec4<f32>(srgb_to_output(in.color.rgb), in.color.a);
    }
    let size_px = vec2<f32>(1.0 / max(duv.x, 1e-5), 1.0 / max(duv.y, 1e-5));
    let r = min(in.param, min(size_px.x, size_px.y) * 0.5);
    let p = abs((in.uv - vec2<f32>(0.5, 0.5)) * size_px) - (size_px * 0.5 - vec2<f32>(r, r));
    let d = length(max(p, vec2<f32>(0.0))) + min(max(p.x, p.y), 0.0) - r;
    let fill_a = 1.0 - smoothstep(-0.65, 0.65, d);
    if (fill_a < 0.01) {
        discard;
    }
    let border = smoothstep(-1.7, -0.7, d) * (1.0 - smoothstep(-0.7, 0.3, d));
    let rgb = mix(in.color.rgb, min(in.color.rgb + vec3<f32>(0.15, 0.15, 0.18), vec3<f32>(1.0)), border * 0.85);
    return vec4<f32>(srgb_to_output(rgb), in.color.a * fill_a);
}
