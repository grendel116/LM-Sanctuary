use crate::game_state::GameSession;
use crate::hud_font::{
    build_font_atlas_rgba8, build_hud_vertices, HudVertex, ATLAS_H, ATLAS_W, MAX_HUD_VERTS,
};
use oasis_core::glb_mesh::GlbVertex;
use oasis_core::skeleton::{mat4_mul, MAX_BONES};
use std::collections::BTreeMap;
use std::sync::Arc;
use wgpu::util::DeviceExt;
use winit::window::Window;

const SHADOW_ATLAS_SIZE: u32 = 2048;
const SHADOW_TILE_SIZE: u32 = 512;
const MAX_SHADOW_TILES: usize = 16;
const MAX_LIGHTS: usize = 256;
const MAX_CAPSULES: usize = 64;
const INSTANCE_FLOATS: usize = 40; // 160 bytes
const LIGHT_FLOATS: usize = 32; // 128 bytes
const CAPSULE_FLOATS: usize = 8; // 32 bytes
const SHADOW_UNIFORM_BYTES: u64 = 96;

fn to_bytes<T: Sized>(slice: &[T]) -> &[u8] {
    unsafe {
        std::slice::from_raw_parts(slice.as_ptr() as *const u8, std::mem::size_of_val(slice))
    }
}

struct GpuMeshBuf {
    vbuf: wgpu::Buffer,
    ibuf: wgpu::Buffer,
    index_count: u32,
}

#[cfg(test)]
pub fn mat4_reverse_z_perspective_pub(fov_y_rad: f32, aspect: f32, near: f32, far: f32) -> [f32; 16] {
    mat4_reverse_z_perspective(fov_y_rad, aspect, near, far)
}

#[cfg(test)]
pub fn mat4_look_at_pub(eye: [f32; 3], target: [f32; 3], up: [f32; 3]) -> [f32; 16] {
    mat4_look_at(eye, target, up)
}

fn mat4_reverse_z_perspective(fov_y_rad: f32, aspect: f32, near: f32, far: f32) -> [f32; 16] {
    let f = 1.0 / (fov_y_rad * 0.5).tan();
    let fn_ = 1.0 / (far - near);
    [
        f / aspect.max(0.01), 0.0, 0.0, 0.0,
        0.0, f, 0.0, 0.0,
        0.0, 0.0, near * fn_, -1.0,
        0.0, 0.0, far * near * fn_, 0.0,
    ]
}

fn mat4_std_perspective(fov_y_rad: f32, aspect: f32, near: f32, far: f32) -> [f32; 16] {
    let f = 1.0 / (fov_y_rad * 0.5).tan();
    let nf = 1.0 / (near - far);
    [
        f / aspect.max(0.01), 0.0, 0.0, 0.0,
        0.0, f, 0.0, 0.0,
        0.0, 0.0, far * nf, -1.0,
        0.0, 0.0, far * near * nf, 0.0,
    ]
}

fn mat4_look_at(eye: [f32; 3], target: [f32; 3], up: [f32; 3]) -> [f32; 16] {
    let zx = eye[0] - target[0];
    let zy = eye[1] - target[1];
    let zz = eye[2] - target[2];
    let len = (zx * zx + zy * zy + zz * zz).sqrt().max(1e-5);
    let fz = [zx / len, zy / len, zz / len];

    let rx = up[1] * fz[2] - up[2] * fz[1];
    let ry = up[2] * fz[0] - up[0] * fz[2];
    let rz = up[0] * fz[1] - up[1] * fz[0];
    let rlen = (rx * rx + ry * ry + rz * rz).sqrt().max(1e-5);
    let sx = [rx / rlen, ry / rlen, rz / rlen];

    let ux = [
        fz[1] * sx[2] - fz[2] * sx[1],
        fz[2] * sx[0] - fz[0] * sx[2],
        fz[0] * sx[1] - fz[1] * sx[0],
    ];

    [
        sx[0], ux[0], fz[0], 0.0,
        sx[1], ux[1], fz[1], 0.0,
        sx[2], ux[2], fz[2], 0.0,
        -(sx[0] * eye[0] + sx[1] * eye[1] + sx[2] * eye[2]),
        -(ux[0] * eye[0] + ux[1] * eye[1] + ux[2] * eye[2]),
        -(fz[0] * eye[0] + fz[1] * eye[1] + fz[2] * eye[2]),
        1.0,
    ]
}

fn mat4_model_quat(pos: [f32; 3], q: [f32; 4], scale: [f32; 3]) -> [f32; 16] {
    oasis_core::skeleton::mat4_from_trs(pos, q, scale)
}

fn mat4_model(pos: [f32; 3], yaw_deg: f32, scale: [f32; 3]) -> [f32; 16] {
    let (s, c) = yaw_deg.to_radians().sin_cos();
    let [sx, sy, sz] = scale;
    [
        c * sx, 0.0, -s * sx, 0.0,
        0.0, sy, 0.0, 0.0,
        s * sz, 0.0, c * sz, 0.0,
        pos[0], pos[1], pos[2], 1.0,
    ]
}

fn create_rgba_texture_view(
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    label: &str,
    width: u32,
    height: u32,
    rgba: &[u8],
) -> wgpu::TextureView {
    let tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some(label),
        size: wgpu::Extent3d {
            width: width.max(1),
            height: height.max(1),
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    queue.write_texture(
        wgpu::TexelCopyTextureInfo {
            texture: &tex,
            mip_level: 0,
            origin: wgpu::Origin3d::ZERO,
            aspect: wgpu::TextureAspect::All,
        },
        rgba,
        wgpu::TexelCopyBufferLayout {
            offset: 0,
            bytes_per_row: Some(width.max(1) * 4),
            rows_per_image: Some(height.max(1)),
        },
        wgpu::Extent3d {
            width: width.max(1),
            height: height.max(1),
            depth_or_array_layers: 1,
        },
    );
    tex.create_view(&wgpu::TextureViewDescriptor::default())
}

fn create_hdr_and_depth(
    device: &wgpu::Device,
    width: u32,
    height: u32,
) -> (wgpu::TextureView, wgpu::TextureView) {
    let size = wgpu::Extent3d {
        width: width.max(1),
        height: height.max(1),
        depth_or_array_layers: 1,
    };
    let depth_tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("reverse_z_depth"),
        size,
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Depth32Float,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let hdr_tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("oasis_hdr_color"),
        size,
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba16Float,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
        view_formats: &[],
    });
    (
        depth_tex.create_view(&wgpu::TextureViewDescriptor::default()),
        hdr_tex.create_view(&wgpu::TextureViewDescriptor::default()),
    )
}

pub struct GameRenderer {
    surface: wgpu::Surface<'static>,
    device: wgpu::Device,
    queue: wgpu::Queue,
    config: wgpu::SurfaceConfiguration,
    depth_view: wgpu::TextureView,
    hdr_view: wgpu::TextureView,
    shadow_atlas_view: wgpu::TextureView,
    scene_pipeline: wgpu::RenderPipeline,
    transparent_pipeline: wgpu::RenderPipeline,
    shadow_pipeline: wgpu::RenderPipeline,
    post_pipeline: wgpu::RenderPipeline,
    hud_pipeline: wgpu::RenderPipeline,
    uniform_buf: wgpu::Buffer,
    instance_buf: wgpu::Buffer,
    light_buf: wgpu::Buffer,
    palette_buf: wgpu::Buffer,
    capsule_buf: wgpu::Buffer,
    shadow_uniform_buf: wgpu::Buffer,
    post_uniform_buf: wgpu::Buffer,
    hud_uniform_buf: wgpu::Buffer,
    hud_vbuf: wgpu::Buffer,
    scene_bg: wgpu::BindGroup,
    shadow_bg: wgpu::BindGroup,
    post_bgl: wgpu::BindGroupLayout,
    post_bg: wgpu::BindGroup,
    hud_bg: wgpu::BindGroup,
    hdr_sampler: wgpu::Sampler,
    default_skin_bg: wgpu::BindGroup,
    actor_skin_bgs: BTreeMap<String, wgpu::BindGroup>,
    static_meshes: BTreeMap<String, GpuMeshBuf>,
    unit_box: GpuMeshBuf,
}

impl GameRenderer {
    pub fn new(window: Arc<Window>, session: &GameSession) -> Result<Self, String> {
        let size = window.inner_size();
        let instance = wgpu::Instance::default();
        let surface = instance
            .create_surface(window)
            .map_err(|e| format!("Failed to create wgpu surface: {e}"))?;
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            compatible_surface: Some(&surface),
            force_fallback_adapter: false,
        }))
        .ok_or("No compatible DX12/Vulkan GPU adapter found")?;

        let (device, queue) = pollster::block_on(adapter.request_device(
            &wgpu::DeviceDescriptor {
                label: Some("oasis_game_device"),
                required_features: wgpu::Features::empty(),
                required_limits: wgpu::Limits::default(),
                memory_hints: wgpu::MemoryHints::Performance,
            },
            None,
        ))
        .map_err(|e| format!("Failed to create wgpu device: {e}"))?;

        let caps = surface.get_capabilities(&adapter);
        let format = caps
            .formats
            .iter()
            .copied()
            .find(|f| !f.is_srgb())
            .unwrap_or(caps.formats[0]);

        let config = wgpu::SurfaceConfiguration {
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
            format,
            width: size.width.max(1),
            height: size.height.max(1),
            present_mode: wgpu::PresentMode::AutoVsync,
            alpha_mode: caps.alpha_modes[0],
            view_formats: vec![],
            desired_maximum_frame_latency: 2,
        };
        surface.configure(&device, &config);

        let (depth_view, hdr_view) = create_hdr_and_depth(&device, config.width, config.height);

        let shadow_atlas_tex = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("oasis_shadow_atlas"),
            size: wgpu::Extent3d {
                width: SHADOW_ATLAS_SIZE,
                height: SHADOW_ATLAS_SIZE,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Depth32Float,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let shadow_atlas_view =
            shadow_atlas_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let shadow_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("shadow_cmp_sampler"),
            compare: Some(wgpu::CompareFunction::LessEqual),
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            ..Default::default()
        });

        let scene_shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("elemental_pbr"),
            source: wgpu::ShaderSource::Wgsl(session.assets.shader_wgsl.as_str().into()),
        });
        let shadow_shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("shadow_depth"),
            source: wgpu::ShaderSource::Wgsl(session.assets.shadow_wgsl.as_str().into()),
        });
        let post_shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("post_tonemap"),
            source: wgpu::ShaderSource::Wgsl(session.assets.post_wgsl.as_str().into()),
        });
        let hud_shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("hud_overlay"),
            source: wgpu::ShaderSource::Wgsl(session.assets.hud_wgsl.as_str().into()),
        });

        let uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("frame_uniforms"),
            size: 160,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let instance_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("instance_storage"),
            size: (256 * INSTANCE_FLOATS * 4) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let light_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("light_storage"),
            size: (MAX_LIGHTS * LIGHT_FLOATS * 4) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let palette_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("joint_palette_storage"),
            size: (16 * MAX_BONES * 16 * 4) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let capsule_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("capsule_storage"),
            size: (MAX_CAPSULES * CAPSULE_FLOATS * 4) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let shadow_uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("shadow_uniforms"),
            size: (MAX_SHADOW_TILES * 256) as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let post_uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("post_uniforms"),
            size: 32,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        let scene_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("oasis_scene_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::VERTEX_FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::VERTEX_FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::VERTEX,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 5,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 6,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Comparison),
                    count: None,
                },
            ],
        });

        let skin_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("oasis_skin_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });

        let scene_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("oasis_scene_bg"),
            layout: &scene_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: uniform_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: instance_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: light_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 3,
                    resource: palette_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 4,
                    resource: capsule_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 5,
                    resource: wgpu::BindingResource::TextureView(&shadow_atlas_view),
                },
                wgpu::BindGroupEntry {
                    binding: 6,
                    resource: wgpu::BindingResource::Sampler(&shadow_sampler),
                },
            ],
        });

        let tex_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("skin_tex_sampler"),
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            address_mode_u: wgpu::AddressMode::Repeat,
            address_mode_v: wgpu::AddressMode::Repeat,
            ..Default::default()
        });
        let neutral_albedo =
            create_rgba_texture_view(&device, &queue, "neutral_albedo", 1, 1, &[255, 255, 255, 255]);
        let neutral_norm =
            create_rgba_texture_view(&device, &queue, "neutral_norm", 1, 1, &[128, 128, 255, 255]);
        let neutral_sss =
            create_rgba_texture_view(&device, &queue, "neutral_sss", 1, 1, &[128, 128, 255, 255]);
        let neutral_emissive =
            create_rgba_texture_view(&device, &queue, "neutral_emissive", 1, 1, &[0, 0, 0, 255]);

        let default_skin_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("default_skin_bg"),
            layout: &skin_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::TextureView(&neutral_albedo),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(&neutral_norm),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::TextureView(&neutral_sss),
                },
                wgpu::BindGroupEntry {
                    binding: 3,
                    resource: wgpu::BindingResource::TextureView(&neutral_emissive),
                },
                wgpu::BindGroupEntry {
                    binding: 4,
                    resource: wgpu::BindingResource::Sampler(&tex_sampler),
                },
            ],
        });

        let mut uploaded_views: BTreeMap<String, wgpu::TextureView> = BTreeMap::new();
        for (vpath, img) in &session.assets.textures {
            uploaded_views.insert(
                vpath.clone(),
                create_rgba_texture_view(&device, &queue, vpath, img.width, img.height, &img.rgba),
            );
        }

        let mut actor_skin_bgs = BTreeMap::new();
        for ent in &session.world.entities {
            let has_maps = ent.kind == "Actor"
                || ent.diffuse_map.is_some()
                || ent.normal_map.is_some()
                || ent.pbr_map.is_some()
                || ent.emissive_map.is_some();
            if has_maps {
                let a_view = ent
                    .skin_albedo_path
                    .as_ref()
                    .or(ent.diffuse_map.as_ref())
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(&neutral_albedo);
                let n_view = ent
                    .skin_normal_path
                    .as_ref()
                    .or(ent.normal_map.as_ref())
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(&neutral_norm);
                let s_view = ent
                    .skin_sss_path
                    .as_ref()
                    .or(ent.pbr_map.as_ref())
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(&neutral_sss);
                let e_view = ent
                    .emissive_map
                    .as_ref()
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(&neutral_emissive);
                let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some(&ent.ref_id),
                    layout: &skin_bgl,
                    entries: &[
                        wgpu::BindGroupEntry {
                            binding: 0,
                            resource: wgpu::BindingResource::TextureView(a_view),
                        },
                        wgpu::BindGroupEntry {
                            binding: 1,
                            resource: wgpu::BindingResource::TextureView(n_view),
                        },
                        wgpu::BindGroupEntry {
                            binding: 2,
                            resource: wgpu::BindingResource::TextureView(s_view),
                        },
                        wgpu::BindGroupEntry {
                            binding: 3,
                            resource: wgpu::BindingResource::TextureView(e_view),
                        },
                        wgpu::BindGroupEntry {
                            binding: 4,
                            resource: wgpu::BindingResource::Sampler(&tex_sampler),
                        },
                    ],
                });
                actor_skin_bgs.insert(ent.ref_id.clone(), bg);
            }
            if ent.kind == "Actor" {
                for (part_name, part) in &ent.actor_parts {
                    if part.diffuse_map.is_none()
                        && part.normal_map.is_none()
                        && part.pbr_map.is_none()
                        && part.emissive_map.is_none()
                    {
                        continue;
                    }
                    let a_view = part
                        .diffuse_map
                        .as_ref()
                        .and_then(|p| uploaded_views.get(p))
                        .unwrap_or(&neutral_albedo);
                    let n_view = part
                        .normal_map
                        .as_ref()
                        .and_then(|p| uploaded_views.get(p))
                        .unwrap_or(&neutral_norm);
                    let s_view = part
                        .pbr_map
                        .as_ref()
                        .and_then(|p| uploaded_views.get(p))
                        .unwrap_or(&neutral_sss);
                    let e_view = part
                        .emissive_map
                        .as_ref()
                        .and_then(|p| uploaded_views.get(p))
                        .unwrap_or(&neutral_emissive);
                    let key = format!("{}::{}", ent.ref_id, part_name);
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some(&key),
                        layout: &skin_bgl,
                        entries: &[
                            wgpu::BindGroupEntry {
                                binding: 0,
                                resource: wgpu::BindingResource::TextureView(a_view),
                            },
                            wgpu::BindGroupEntry {
                                binding: 1,
                                resource: wgpu::BindingResource::TextureView(n_view),
                            },
                            wgpu::BindGroupEntry {
                                binding: 2,
                                resource: wgpu::BindingResource::TextureView(s_view),
                            },
                            wgpu::BindGroupEntry {
                                binding: 3,
                                resource: wgpu::BindingResource::TextureView(e_view),
                            },
                            wgpu::BindGroupEntry {
                                binding: 4,
                                resource: wgpu::BindingResource::Sampler(&tex_sampler),
                            },
                        ],
                    });
                    actor_skin_bgs.insert(key, bg);
                }
            }
        }

        let vertex_layout = wgpu::VertexBufferLayout {
            array_stride: std::mem::size_of::<GlbVertex>() as wgpu::BufferAddress,
            step_mode: wgpu::VertexStepMode::Vertex,
            attributes: &[
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x3,
                    offset: 0,
                    shader_location: 0,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x3,
                    offset: 12,
                    shader_location: 1,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x4,
                    offset: 24,
                    shader_location: 2,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x2,
                    offset: 40,
                    shader_location: 3,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Uint16x4,
                    offset: 48,
                    shader_location: 4,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x4,
                    offset: 56,
                    shader_location: 5,
                },
            ],
        };

        let scene_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("oasis_scene_pl"),
            bind_group_layouts: &[&scene_bgl, &skin_bgl],
            push_constant_ranges: &[],
        });
        let scene_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_hdr_reverse_z_pipeline"),
            layout: Some(&scene_pl),
            vertex: wgpu::VertexState {
                module: &scene_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: std::slice::from_ref(&vertex_layout),
            },
            fragment: Some(wgpu::FragmentState {
                module: &scene_shader,
                entry_point: Some("fs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::Rgba16Float,
                    blend: Some(wgpu::BlendState::ALPHA_BLENDING),
                    write_mask: wgpu::ColorWrites::ALL,
                })],
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: Some(wgpu::Face::Back),
                ..Default::default()
            },
            depth_stencil: Some(wgpu::DepthStencilState {
                format: wgpu::TextureFormat::Depth32Float,
                depth_write_enabled: true,
                depth_compare: wgpu::CompareFunction::GreaterEqual,
                stencil: wgpu::StencilState::default(),
                bias: wgpu::DepthBiasState::default(),
            }),
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        let transparent_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_transparent_reverse_z_pipeline"),
            layout: Some(&scene_pl),
            vertex: wgpu::VertexState {
                module: &scene_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: std::slice::from_ref(&vertex_layout),
            },
            fragment: Some(wgpu::FragmentState {
                module: &scene_shader,
                entry_point: Some("fs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::Rgba16Float,
                    blend: Some(wgpu::BlendState::ALPHA_BLENDING),
                    write_mask: wgpu::ColorWrites::ALL,
                })],
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: None,
                ..Default::default()
            },
            depth_stencil: Some(wgpu::DepthStencilState {
                format: wgpu::TextureFormat::Depth32Float,
                depth_write_enabled: false,
                depth_compare: wgpu::CompareFunction::GreaterEqual,
                stencil: wgpu::StencilState::default(),
                bias: wgpu::DepthBiasState::default(),
            }),
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        // Shadow Atlas pipeline
        let shadow_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("oasis_shadow_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::VERTEX,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: true,
                        min_binding_size: wgpu::BufferSize::new(SHADOW_UNIFORM_BYTES),
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::VERTEX,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::VERTEX,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
            ],
        });
        let shadow_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("oasis_shadow_bg"),
            layout: &shadow_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                        buffer: &shadow_uniform_buf,
                        offset: 0,
                        size: wgpu::BufferSize::new(SHADOW_UNIFORM_BYTES),
                    }),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: instance_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: palette_buf.as_entire_binding(),
                },
            ],
        });
        let shadow_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("oasis_shadow_pl"),
            bind_group_layouts: &[&shadow_bgl],
            push_constant_ranges: &[],
        });
        let shadow_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_shadow_pipeline"),
            layout: Some(&shadow_pl),
            vertex: wgpu::VertexState {
                module: &shadow_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: &[vertex_layout],
            },
            fragment: None,
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: Some(wgpu::Face::Front),
                ..Default::default()
            },
            depth_stencil: Some(wgpu::DepthStencilState {
                format: wgpu::TextureFormat::Depth32Float,
                depth_write_enabled: true,
                depth_compare: wgpu::CompareFunction::LessEqual,
                stencil: wgpu::StencilState::default(),
                bias: wgpu::DepthBiasState {
                    constant: 2,
                    slope_scale: 1.5,
                    clamp: 0.0,
                },
            }),
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        // Post Tonemap pipeline
        let hdr_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("hdr_sampler"),
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            ..Default::default()
        });
        let post_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("oasis_post_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let post_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("oasis_post_bg"),
            layout: &post_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: post_uniform_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(&hdr_view),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::Sampler(&hdr_sampler),
                },
            ],
        });
        let post_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("oasis_post_pl"),
            bind_group_layouts: &[&post_bgl],
            push_constant_ranges: &[],
        });
        let post_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_post_pipeline"),
            layout: Some(&post_pl),
            vertex: wgpu::VertexState {
                module: &post_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: &[],
            },
            fragment: Some(wgpu::FragmentState {
                module: &post_shader,
                entry_point: Some("fs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                targets: &[Some(wgpu::ColorTargetState {
                    format,
                    blend: None,
                    write_mask: wgpu::ColorWrites::ALL,
                })],
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        // HUD Overlay pipeline (Pass 4)
        let hud_atlas_rgba = build_font_atlas_rgba8();
        let hud_atlas_view = create_rgba_texture_view(
            &device,
            &queue,
            "hud_font_atlas",
            ATLAS_W,
            ATLAS_H,
            &hud_atlas_rgba,
        );
        let hud_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("hud_font_sampler"),
            mag_filter: wgpu::FilterMode::Nearest,
            min_filter: wgpu::FilterMode::Linear,
            ..Default::default()
        });
        let hud_uniform_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("hud_uniforms"),
            size: 16,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let hud_vbuf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("hud_vertices"),
            size: (MAX_HUD_VERTS * std::mem::size_of::<HudVertex>()) as u64,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let hud_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("oasis_hud_bgl"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let hud_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("oasis_hud_bg"),
            layout: &hud_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: hud_uniform_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(&hud_atlas_view),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::Sampler(&hud_sampler),
                },
            ],
        });
        let hud_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("oasis_hud_pl"),
            bind_group_layouts: &[&hud_bgl],
            push_constant_ranges: &[],
        });
        let hud_vbuf_layout = wgpu::VertexBufferLayout {
            array_stride: std::mem::size_of::<HudVertex>() as wgpu::BufferAddress,
            step_mode: wgpu::VertexStepMode::Vertex,
            attributes: &[
                wgpu::VertexAttribute {
                    offset: 0,
                    shader_location: 0,
                    format: wgpu::VertexFormat::Float32x2,
                },
                wgpu::VertexAttribute {
                    offset: 8,
                    shader_location: 1,
                    format: wgpu::VertexFormat::Float32x2,
                },
                wgpu::VertexAttribute {
                    offset: 16,
                    shader_location: 2,
                    format: wgpu::VertexFormat::Float32x4,
                },
                wgpu::VertexAttribute {
                    offset: 32,
                    shader_location: 3,
                    format: wgpu::VertexFormat::Float32,
                },
                wgpu::VertexAttribute {
                    offset: 36,
                    shader_location: 4,
                    format: wgpu::VertexFormat::Float32,
                },
            ],
        };
        let hud_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_hud_pipeline"),
            layout: Some(&hud_pl),
            vertex: wgpu::VertexState {
                module: &hud_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: &[hud_vbuf_layout],
            },
            fragment: Some(wgpu::FragmentState {
                module: &hud_shader,
                entry_point: Some("fs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                targets: &[Some(wgpu::ColorTargetState {
                    format,
                    blend: Some(wgpu::BlendState::ALPHA_BLENDING),
                    write_mask: wgpu::ColorWrites::ALL,
                })],
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState::default(),
            multiview: None,
            cache: None,
        });

        let mut static_meshes = BTreeMap::new();
        for (vpath, mesh) in &session.assets.meshes {
            let vbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some(vpath),
                contents: to_bytes(&mesh.vertices),
                usage: wgpu::BufferUsages::VERTEX,
            });
            let ibuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some(vpath),
                contents: to_bytes(&mesh.indices),
                usage: wgpu::BufferUsages::INDEX,
            });
            static_meshes.insert(
                vpath.clone(),
                GpuMeshBuf {
                    vbuf,
                    ibuf,
                    index_count: mesh.indices.len() as u32,
                },
            );
        }

        // Pre-bake morphed actor body meshes for each placed actor's physique preset & weight
        for ent in &session.world.entities {
            if ent.kind == "Actor" {
                for (slot, vpath) in &ent.body_meshes {
                    if let Some(mesh) = session.assets.meshes.get(vpath) {
                        let key = format!("{}::{}", ent.ref_id, vpath);
                        let preset_weights = session.assets.morph_weights_for(
                            ent.body_preset.as_deref(),
                            ent.body_meshes.get("body").map(String::as_str),
                            slot,
                        );
                        let morphed = preset_weights
                            .map(|weights| mesh.evaluate_morph_weights(weights))
                            .unwrap_or_else(|| {
                                mesh.evaluate_morphed_vertices(
                                    ent.body_preset.as_deref(),
                                    ent.body_weight,
                                )
                            });
                        let vbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some(&key),
                            contents: to_bytes(&morphed),
                            usage: wgpu::BufferUsages::VERTEX,
                        });
                        let ibuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some(&key),
                            contents: to_bytes(&mesh.indices),
                            usage: wgpu::BufferUsages::INDEX,
                        });
                        static_meshes.insert(
                            key,
                            GpuMeshBuf {
                                vbuf,
                                ibuf,
                                index_count: mesh.indices.len() as u32,
                            },
                        );
                    }
                }
            }
        }

        // Unit box for water pool surface
        let box_verts = [
            GlbVertex { pos: [-0.5, 0.5, -0.5], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [ 0.5, 0.5, -0.5], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [ 0.5, 0.5,  0.5], norm: [0.0, 1.0, 0.0], ..Default::default() },
            GlbVertex { pos: [-0.5, 0.5,  0.5], norm: [0.0, 1.0, 0.0], ..Default::default() },
        ];
        let box_indices: [u32; 6] = [0, 3, 2, 0, 2, 1];
        let unit_box = GpuMeshBuf {
            vbuf: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("water_quad"),
                contents: to_bytes(&box_verts),
                usage: wgpu::BufferUsages::VERTEX,
            }),
            ibuf: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("water_quad_idx"),
                contents: to_bytes(&box_indices),
                usage: wgpu::BufferUsages::INDEX,
            }),
            index_count: box_indices.len() as u32,
        };

        Ok(Self {
            surface,
            device,
            queue,
            config,
            depth_view,
            hdr_view,
            shadow_atlas_view,
            scene_pipeline,
            transparent_pipeline,
            shadow_pipeline,
            post_pipeline,
            hud_pipeline,
            uniform_buf,
            instance_buf,
            light_buf,
            palette_buf,
            capsule_buf,
            shadow_uniform_buf,
            post_uniform_buf,
            hud_uniform_buf,
            hud_vbuf,
            scene_bg,
            shadow_bg,
            post_bgl,
            post_bg,
            hud_bg,
            hdr_sampler,
            default_skin_bg,
            actor_skin_bgs,
            static_meshes,
            unit_box,
        })
    }

    pub fn resize(&mut self, width: u32, height: u32) {
        if width == 0 || height == 0 {
            return;
        }
        self.config.width = width;
        self.config.height = height;
        self.surface.configure(&self.device, &self.config);
        let (depth_view, hdr_view) = create_hdr_and_depth(&self.device, width, height);
        self.depth_view = depth_view;
        self.hdr_view = hdr_view;
        self.post_bg = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("oasis_post_bg"),
            layout: &self.post_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: self.post_uniform_buf.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(&self.hdr_view),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::Sampler(&self.hdr_sampler),
                },
            ],
        });
    }

    pub fn render(&mut self, session: &mut GameSession) -> Result<(), wgpu::SurfaceError> {
        let output = self.surface.get_current_texture()?;
        let swap_view = output
            .texture
            .create_view(&wgpu::TextureViewDescriptor::default());

        let cam_head_pos = session.camera_head_pos();

        let (eye, target) = session.camera.compute_eye_and_target(
            cam_head_pos,
            session.world.cell.bounds_m[0] * 0.5,
        );
        let proj = mat4_reverse_z_perspective(
            session.camera.fov_deg.to_radians(),
            self.config.width as f32 / self.config.height.max(1) as f32,
            0.04,
            120.0,
        );
        let view_m = mat4_look_at(eye, target, [0.0, 1.0, 0.0]);
        let vp = mat4_mul(&proj, &view_m);

        // Build real placed + LightPlacer lights (zero fake lights)
        struct ShadowCasterTile {
            tile: usize,
            lvp: [f32; 16],
            light_pos: [f32; 3],
            radius_m: f32,
            mode: f32,
            source_ref_id: Option<String>,
        }
        let mut light_floats: Vec<f32> = Vec::new();
        let mut shadow_casters: Vec<ShadowCasterTile> = Vec::new();
        let light_count = session.world.lights.len().min(MAX_LIGHTS);
        for l in session.world.lights.iter().take(MAX_LIGHTS) {
            let dir = l.direction;
            let is_spot = l.outer_cos > -0.999;
            let tiles_needed = if is_spot { 1 } else { 2 };
            let is_shadow = l.casts_shadows && shadow_casters.len() + tiles_needed <= MAX_SHADOW_TILES;
            let (first_tile_f, lvp) = if is_shadow {
                let first_tile = shadow_casters.len();
                let src_ref = if l.source_ref_id.is_empty() {
                    None
                } else {
                    Some(l.source_ref_id.clone())
                };
                if is_spot {
                    let ltarget = [
                        l.position[0] + dir[0] * 3.0,
                        l.position[1] + dir[1] * 3.0,
                        l.position[2] + dir[2] * 3.0,
                    ];
                    let up = if (ltarget[1] - l.position[1]).abs() > 2.8 && (ltarget[0] - l.position[0]).abs() < 0.1 {
                        [0.0, 0.0, 1.0]
                    } else {
                        [0.0, 1.0, 0.0]
                    };
                    let lview = mat4_look_at(l.position, ltarget, up);
                    let fov_rad = (l.outer_cos.clamp(-1.0, 1.0).acos() * 2.0).clamp(0.5, 2.2);
                    let lproj = mat4_std_perspective(fov_rad, 1.0, 0.2, l.radius_m.max(2.0));
                    let lvp = mat4_mul(&lproj, &lview);
                    shadow_casters.push(ShadowCasterTile {
                        tile: first_tile,
                        lvp,
                        light_pos: l.position,
                        radius_m: l.radius_m,
                        mode: 0.0,
                        source_ref_id: src_ref,
                    });
                    (first_tile as f32, lvp)
                } else {
                    let ident = [
                        1.0, 0.0, 0.0, 0.0,
                        0.0, 1.0, 0.0, 0.0,
                        0.0, 0.0, 1.0, 0.0,
                        0.0, 0.0, 0.0, 1.0,
                    ];
                    shadow_casters.push(ShadowCasterTile {
                        tile: first_tile,
                        lvp: ident,
                        light_pos: l.position,
                        radius_m: l.radius_m,
                        mode: 1.0,
                        source_ref_id: src_ref.clone(),
                    });
                    shadow_casters.push(ShadowCasterTile {
                        tile: first_tile + 1,
                        lvp: ident,
                        light_pos: l.position,
                        radius_m: l.radius_m,
                        mode: 2.0,
                        source_ref_id: src_ref,
                    });
                    (first_tile as f32, ident)
                }
            } else {
                (-1.0, [0.0; 16])
            };

            let eff_intensity = l.lumen_fade * l.evaluate_flicker(session.time_s);
            light_floats.extend_from_slice(&[l.position[0], l.position[1], l.position[2], l.radius_m]);
            light_floats.extend_from_slice(&[l.color_linear[0], l.color_linear[1], l.color_linear[2], eff_intensity]);
            light_floats.extend_from_slice(&[dir[0], dir[1], dir[2], l.inner_cos]);
            light_floats.extend_from_slice(&[
                if is_spot { 1.0 } else { 0.0 },
                l.outer_cos,
                first_tile_f,
                l.source_radius_m,
            ]);
            light_floats.extend_from_slice(&lvp);
        }
        if !light_floats.is_empty() {
            self.queue.write_buffer(&self.light_buf, 0, to_bytes(&light_floats));
        }

        // Build actor joint palettes & bone capsules + draw list
        struct DrawItem {
            mesh_key: Option<String>,
            inst_idx: u32,
            skin_ref_id: Option<String>,
            ref_id: Option<String>,
            is_transparent: bool,
            shadow_only: bool,
        }
        let mut inst_floats: Vec<f32> = Vec::new();
        let mut palette_floats: Vec<f32> = Vec::new();
        let mut capsule_floats: Vec<f32> = Vec::new();
        let mut draws: Vec<DrawItem> = Vec::new();
        let mut actor_slot: usize = 0;

        if let Some(wp) = &session.world.cell.water_pool {
            let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
            let m = mat4_model([wp.center[0], 0.01, wp.center[2]], 0.0, [wp.size[0], 0.1, wp.size[2]]);
            inst_floats.extend_from_slice(&m);
            inst_floats.extend_from_slice(&[0.14, 0.28, 0.42, 0.0]);
            inst_floats.extend_from_slice(&[0.05, 0.1, wp.temp_k, 0.25]);
            inst_floats.extend_from_slice(&[0.0, 1.0, 0.0, 0.0]);
            inst_floats.extend_from_slice(&[0.2, 0.3, 1.0, 0.0]);
            inst_floats.extend_from_slice(&[0.0, -1.0, 0.0, 0.04]);
            inst_floats.extend_from_slice(&[0.0, 0.0, 0.0, 1.0]);
            draws.push(DrawItem {
                mesh_key: None,
                inst_idx: idx,
                skin_ref_id: None,
                ref_id: None,
                is_transparent: true,
                shadow_only: false,
            });
        }

        for ent in &session.world.entities {
            if ent.kind == "Actor" {
                let is_player = ent.ref_id == "visitor_01";
                let palette = session
                    .actor_palettes
                    .get(&ent.ref_id)
                    .copied()
                    .unwrap_or_else(|| {
                        session.evaluate_actor_palette(
                            &ent.base_editor_id,
                            &ent.posture,
                            if is_player { session.player_moving } else { ent.move_target.is_some() },
                            if is_player { session.player_sprinting } else { false },
                            if is_player { session.input.sneaking } else { false },
                            ent.material.wetness_ratio > 0.3,
                        )
                    });
                let palette_offset = (actor_slot * MAX_BONES) as f32;
                actor_slot += 1;
                for m in &palette {
                    palette_floats.extend_from_slice(m);
                }

                // Approximate torso + head capsule in world space for soft capsule shadows
                if capsule_floats.len() / CAPSULE_FLOATS + 2 <= MAX_CAPSULES {
                    if let Some(ai) = session.xpbd.actors.iter().position(|a| a.ref_id == ent.ref_id) {
                        for cap in session.xpbd.actor_shadow_capsules(ai, palette_offset) {
                            capsule_floats.extend_from_slice(&cap);
                        }
                    } else {
                        capsule_floats.extend_from_slice(&[
                            ent.position[0], ent.position[1] + 0.35, ent.position[2], 0.22,
                            ent.position[0], ent.position[1] + 1.35, ent.position[2], palette_offset,
                        ]);
                        capsule_floats.extend_from_slice(&[
                            ent.position[0], ent.position[1] + 1.40, ent.position[2], 0.14,
                            ent.position[0], ent.position[1] + 1.65, ent.position[2], palette_offset,
                        ]);
                    }
                }

                let hide_player_head = is_player && session.camera.is_first_person_view();
                let is_sebile =
                    ent.program_id.as_deref() == Some("sebile") || ent.ref_id == "sebile_01";
                let model =
                    mat4_model(ent.position, ent.rotation_deg[1], [ent.scale, ent.scale, ent.scale]);

                for (part_name, vpath) in &ent.body_meshes {
                    let key = format!("{}::{}", ent.ref_id, vpath);
                    if !self.static_meshes.contains_key(&key) {
                        continue;
                    }
                    let is_head_part = matches!(
                        part_name.as_str(),
                        "head" | "eyes" | "lashes" | "brows" | "mouth" | "hair" | "facial_hair" | "ears"
                    );
                    let part_spec = ent.actor_parts.get(part_name);
                    let part_skin_key = format!("{}::{}", ent.ref_id, part_name);
                    let has_part_maps = self.actor_skin_bgs.contains_key(&part_skin_key);
                    let (albedo, metallic, rough, subsurf, flux, thin_film, is_wing, mat_class, use_tex) =
                        match part_name.as_str() {
                            "eyes" => (
                                part_spec.and_then(|p| p.pigment_rgb).unwrap_or([1.0, 1.0, 1.0]),
                                0.0,
                                part_spec.and_then(|p| p.finish_roughness).unwrap_or(0.05),
                                0.05,
                                if part_spec.and_then(|p| p.emissive_map.as_ref()).is_some() { 0.45 } else { 0.0 },
                                0.0,
                                0.0,
                                0.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                            ),
                            "lashes" => (
                                part_spec.and_then(|p| p.pigment_rgb).unwrap_or(if is_sebile { [0.020, 0.014, 0.035] } else { [0.015, 0.010, 0.008] }),
                                0.0,
                                part_spec.and_then(|p| p.finish_roughness).unwrap_or(0.40),
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                            ),
                            "hair" | "facial_hair" | "brows" => (
                                part_spec.and_then(|p| p.pigment_rgb).unwrap_or(if is_sebile { [0.74, 0.80, 0.94] } else { [0.055, 0.025, 0.012] }),
                                0.0,
                                part_spec.and_then(|p| p.finish_roughness).unwrap_or(0.36),
                                0.22,
                                0.0,
                                0.0,
                                0.0,
                                2.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                            ),
                            "mouth" => (
                                part_spec.and_then(|p| p.pigment_rgb).unwrap_or(if is_sebile { [0.54, 0.16, 0.22] } else { [0.38, 0.16, 0.14] }),
                                0.0,
                                part_spec.and_then(|p| p.finish_roughness).unwrap_or(0.32),
                                0.45,
                                0.0,
                                0.0,
                                0.0,
                                1.0,
                                0.0,
                            ),
                            "wings" => (
                                part_spec.and_then(|p| p.pigment_rgb).unwrap_or([0.72, 0.42, 0.98]),
                                0.20,
                                part_spec.and_then(|p| p.finish_roughness).unwrap_or(0.14),
                                0.3,
                                ent.material.exotic_flux,
                                0.95,
                                1.0,
                                0.0,
                                0.0,
                            ),
                            _ => (
                                part_spec.and_then(|p| p.pigment_rgb).unwrap_or(if is_sebile { [0.98, 0.88, 0.86] } else { [0.94, 0.82, 0.76] }),
                                0.0,
                                part_spec.and_then(|p| p.finish_roughness).unwrap_or(0.42),
                                0.65,
                                0.0,
                                0.0,
                                0.0,
                                1.0,
                                if has_part_maps || ent.skin_albedo_path.is_some() { 1.0 } else { 0.0 },
                            ),
                        };

                    let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                    inst_floats.extend_from_slice(&model);
                    inst_floats.extend_from_slice(&[albedo[0], albedo[1], albedo[2], metallic]);
                    inst_floats.extend_from_slice(&[rough, subsurf, ent.material.temperature_k, flux]);
                    inst_floats.extend_from_slice(&[
                        ent.material.oxidation_ratio,
                        ent.material.wetness_ratio,
                        ent.material.oil_coat_ratio,
                        ent.material.char_ratio,
                    ]);
                    inst_floats.extend_from_slice(&[thin_film, 0.4, 0.0, is_wing]);
                    inst_floats.extend_from_slice(&[mat_class, palette_offset, use_tex, 0.24]);
                    inst_floats.extend_from_slice(&[
                        ent.material.organic_ratio,
                        ent.material.mineral_ratio,
                        ent.material.fiber_ratio,
                        ent.material.fluid_ratio,
                    ]);
                    draws.push(DrawItem {
                        mesh_key: Some(key),
                        inst_idx: idx,
                        skin_ref_id: Some(if has_part_maps { part_skin_key } else { ent.ref_id.clone() }),
                        ref_id: Some(ent.ref_id.clone()),
                        is_transparent: part_name == "wings",
                        shadow_only: hide_player_head && is_head_part,
                    });
                }
                if is_player && session.player_wearing_wrap {
                    let wrap_path = "meshes/armor/silk_sanctuary_wrap.glb";
                    if self.static_meshes.contains_key(wrap_path) {
                        let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                        inst_floats.extend_from_slice(&model);
                        inst_floats.extend_from_slice(&[0.68, 0.56, 0.88, 0.0]);
                        inst_floats.extend_from_slice(&[0.32, 0.15, ent.material.temperature_k, 0.04]);
                        inst_floats.extend_from_slice(&[0.0, ent.material.wetness_ratio, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.55, 0.3, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.0, palette_offset, 0.0, 0.24]);
                        inst_floats.extend_from_slice(&[0.0, 0.0, 1.0, 0.0]);
                        draws.push(DrawItem {
                            mesh_key: Some(wrap_path.to_string()),
                            inst_idx: idx,
                            skin_ref_id: None,
                            ref_id: Some("worn_silk_wrap".to_string()),
                            is_transparent: false,
                            shadow_only: false,
                        });
                    }
                }
                if is_player {
                    for ed in &session.actor_equipped_draws {
                        let wpath = ed.mesh_path.as_str();
                        if self.static_meshes.contains_key(wpath) {
                            let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                            inst_floats.extend_from_slice(&ed.world_mat);
                            inst_floats.extend_from_slice(&[0.44, 0.46, 0.52, 0.85]);
                            inst_floats.extend_from_slice(&[0.32, 0.0, 294.15, 0.12]);
                            inst_floats.extend_from_slice(&[0.0, 0.0, 0.0, 0.0]);
                            inst_floats.extend_from_slice(&[0.0, 0.25, 0.0, 0.0]);
                            inst_floats.extend_from_slice(&[0.0, -1.0, 0.0, 0.04]);
                            inst_floats.extend_from_slice(&[0.0, 0.75, 0.0, 0.0]);
                            draws.push(DrawItem {
                                mesh_key: Some(wpath.to_string()),
                                inst_idx: idx,
                                skin_ref_id: None,
                                ref_id: Some(format!("equipped_{}", ed.ref_id)),
                                is_transparent: false,
                                shadow_only: false,
                            });
                        }
                    }
                    let orb_mesh_key = if self.static_meshes.contains_key("meshes/monsters/ember_wisp.glb") {
                        Some("meshes/monsters/ember_wisp.glb".to_string())
                    } else {
                        None
                    };
                    for (oi, orb) in session.actor_spell_orbs.iter().enumerate() {
                        let phase = session.time_s * 3.4 + (oi as f32) * 1.57;
                        let s = 0.14 + 0.018 * phase.sin();
                        let rq = oasis_core::skeleton::quat_from_euler_xyz_deg([
                            25.0 * phase.cos(),
                            session.time_s * 140.0,
                            20.0 * phase.sin(),
                        ]);
                        let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                        let m = mat4_model_quat(orb.pos, rq, [s, s, s]);
                        inst_floats.extend_from_slice(&m);
                        inst_floats.extend_from_slice(&[0.42, 0.88, 1.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.14, 0.35, 620.0, 3.1]);
                        inst_floats.extend_from_slice(&[0.0, 0.0, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.65, 0.3, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.0, -1.0, 0.0, 0.04]);
                        inst_floats.extend_from_slice(&[0.0, 0.0, 0.0, 1.0]);
                        draws.push(DrawItem {
                            mesh_key: orb_mesh_key.clone(),
                            inst_idx: idx,
                            skin_ref_id: None,
                            ref_id: Some(format!("equipped_spell_{:?}", orb.hand)),
                            is_transparent: true,
                            shadow_only: false,
                        });
                    }
                }
                continue;
            }

            if session.hands.is_weapon_drawn(&ent.ref_id) {
                continue;
            }
            if session.picked_up_items.contains(&ent.ref_id)
                || (ent.ref_id == "silk_wrap_01" && session.player_wearing_wrap)
            {
                continue;
            }

            if let Some(mpath) = &ent.mesh_path {
                if self.static_meshes.contains_key(mpath) {
                    let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                    let m = mat4_model_quat(ent.position, ent.rotation_quat, [ent.scale, ent.scale, ent.scale]);
                    let mat = &ent.material;
                    let has_custom_maps = ent.diffuse_map.is_some()
                        || ent.normal_map.is_some()
                        || ent.pbr_map.is_some()
                        || ent.emissive_map.is_some();
                    inst_floats.extend_from_slice(&m);
                    inst_floats.extend_from_slice(&[
                        mat.base_albedo_rgb[0],
                        mat.base_albedo_rgb[1],
                        mat.base_albedo_rgb[2],
                        mat.metallic,
                    ]);
                    inst_floats.extend_from_slice(&[
                        mat.roughness,
                        mat.subsurface,
                        mat.temperature_k,
                        mat.exotic_flux,
                    ]);
                    inst_floats.extend_from_slice(&[
                        mat.oxidation_ratio,
                        mat.wetness_ratio,
                        mat.oil_coat_ratio,
                        mat.char_ratio,
                    ]);
                    inst_floats.extend_from_slice(&[
                        mat.thin_film_iridescence,
                        mat.glint_density,
                        0.0,
                        0.0,
                    ]);
                    inst_floats.extend_from_slice(&[
                        0.0,
                        -1.0,
                        if has_custom_maps { 1.0 } else { 0.0 },
                        0.04,
                    ]);
                    inst_floats.extend_from_slice(&[
                        mat.organic_ratio,
                        mat.mineral_ratio,
                        mat.fiber_ratio,
                        mat.fluid_ratio,
                    ]);
                    draws.push(DrawItem {
                        mesh_key: Some(mpath.clone()),
                        inst_idx: idx,
                        skin_ref_id: if has_custom_maps {
                            Some(ent.ref_id.clone())
                        } else {
                            None
                        },
                        ref_id: Some(ent.ref_id.clone()),
                        is_transparent: false,
                        shadow_only: false,
                    });
                }
            }
        }

        // PopBurst VFX: glowing starburst + radial sparkle motes at hold/drop point
        for burst in &session.pop_bursts {
            let t = (burst.age_s / burst.duration_s.max(0.01)).clamp(0.0, 1.0);
            let ease = 1.0 - (1.0 - t).powi(3);
            let fade = (1.0 - t).powi(2);
            let mut push_pop_box = |pos: [f32; 3], rot_deg: [f32; 3], s: f32, flux: f32| {
                let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                let rot_q = oasis_core::skeleton::quat_from_euler_xyz_deg(rot_deg);
                let m = mat4_model_quat(pos, rot_q, [s, s, s]);
                inst_floats.extend_from_slice(&m);
                inst_floats.extend_from_slice(&[
                    burst.color_rgb[0],
                    burst.color_rgb[1],
                    burst.color_rgb[2],
                    0.0,
                ]);
                inst_floats.extend_from_slice(&[0.2, 0.0, 620.0, flux]);
                inst_floats.extend_from_slice(&[0.0; 16]);
                draws.push(DrawItem {
                    mesh_key: None,
                    inst_idx: idx,
                    skin_ref_id: None,
                    ref_id: None,
                    is_transparent: true,
                    shadow_only: false,
                });
            };
            let core_s = burst.scale
                * (0.095 * (1.0 - (t * 2.2 - 0.35).abs().min(1.0)).max(0.0));
            if core_s > 0.002 {
                push_pop_box(
                    burst.pos,
                    [45.0, 45.0 + t * 180.0, 45.0],
                    core_s,
                    2.6 * fade,
                );
            }
            for i in 0..8 {
                let a = (i as f32 / 8.0) * std::f32::consts::TAU;
                let elev = if i % 2 == 0 { 0.38 } else { -0.22 };
                let r = burst.scale * (0.03 + 0.22 * ease);
                let mp = [
                    burst.pos[0] + a.cos() * r,
                    burst.pos[1] + elev * r + 0.08 * t,
                    burst.pos[2] + a.sin() * r,
                ];
                let ms = burst.scale * 0.028 * (1.0 - t * 0.85);
                if ms > 0.002 {
                    push_pop_box(
                        mp,
                        [45.0 + t * 240.0, a.to_degrees(), 45.0],
                        ms,
                        2.2 * fade,
                    );
                }
            }
        }

        // Nocked & flying arrows (wooden shaft + steel arrowhead + pale fletching)
        let mut push_arrow = |pos: [f32; 3], dir: [f32; 3]| {
            let yaw_deg = dir[0].atan2(dir[2]).to_degrees();
            let pitch_deg = -dir[1].clamp(-0.99, 0.99).asin().to_degrees();
            let q = oasis_core::skeleton::quat_from_euler_xyz_deg([pitch_deg, yaw_deg, 0.0]);
            let mut push_part = |p: [f32; 3], s: [f32; 3], rgb: [f32; 3], met: f32, flux: f32| {
                let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                let m = mat4_model_quat(p, q, s);
                inst_floats.extend_from_slice(&m);
                inst_floats.extend_from_slice(&[rgb[0], rgb[1], rgb[2], met]);
                inst_floats.extend_from_slice(&[0.35, 0.0, 293.0, flux]);
                inst_floats.extend_from_slice(&[0.0; 16]);
                draws.push(DrawItem {
                    mesh_key: None,
                    inst_idx: idx,
                    skin_ref_id: None,
                    ref_id: None,
                    is_transparent: false,
                    shadow_only: false,
                });
            };
            push_part(pos, [0.012, 0.012, 0.68], [0.55, 0.36, 0.18], 0.0, 0.0);
            push_part(
                [pos[0] + dir[0] * 0.35, pos[1] + dir[1] * 0.35, pos[2] + dir[2] * 0.35],
                [0.024, 0.010, 0.07],
                [0.78, 0.80, 0.85],
                0.85,
                0.0,
            );
            push_part(
                [pos[0] - dir[0] * 0.30, pos[1] - dir[1] * 0.30, pos[2] - dir[2] * 0.30],
                [0.036, 0.008, 0.09],
                [0.95, 0.90, 0.72],
                0.0,
                0.35,
            );
        };
        if let Some((npos, ndir)) = session.nocked_arrow {
            push_arrow(npos, ndir);
        }
        for arr in &session.flying_arrows {
            push_arrow(arr.pos, arr.dir);
        }

        // Channeled [E] Siphon beam motes drawn into the Visitor's heartspace
        if let Some(beam) = &session.siphon_beam {
            let heart_world = session.last_player_heart_world;
            for i in 0..12 {
                let phase = (session.time_s * 2.4 + (i as f32) / 12.0).fract();
                let spiral_r = (1.0 - phase) * 0.085;
                let ang = phase * std::f32::consts::TAU * 2.0 + (i as f32) * 0.52;
                let p = [
                    beam.source_world[0] + (heart_world[0] - beam.source_world[0]) * phase + ang.cos() * spiral_r,
                    beam.source_world[1] + (heart_world[1] - beam.source_world[1]) * phase + (phase * std::f32::consts::PI).sin() * 0.10,
                    beam.source_world[2] + (heart_world[2] - beam.source_world[2]) * phase + ang.sin() * spiral_r,
                ];
                let s = 0.044 * (1.0 - phase * 0.35);
                let rot_q = oasis_core::skeleton::quat_from_euler_xyz_deg([
                    phase * 360.0,
                    session.time_s * 180.0 + (i as f32) * 30.0,
                    25.0,
                ]);
                let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                let m = mat4_model_quat(p, rot_q, [s, s, s]);
                inst_floats.extend_from_slice(&m);
                inst_floats.extend_from_slice(&[0.36, 0.90, 1.0, 0.0]);
                inst_floats.extend_from_slice(&[0.18, 0.0, 620.0, 2.8]);
                inst_floats.extend_from_slice(&[0.0; 16]);
                draws.push(DrawItem {
                    mesh_key: None,
                    inst_idx: idx,
                    skin_ref_id: None,
                    ref_id: None,
                    is_transparent: true,
                    shadow_only: false,
                });
            }
            // Heartspace absorption glow pulse
            let hs = 0.065 + 0.015 * (session.time_s * 6.0).sin();
            let hq = oasis_core::skeleton::quat_from_euler_xyz_deg([45.0, session.time_s * 120.0, 45.0]);
            let h_idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
            let hm = mat4_model_quat(heart_world, hq, [hs, hs, hs]);
            inst_floats.extend_from_slice(&hm);
            inst_floats.extend_from_slice(&[0.72, 0.48, 1.0, 0.0]);
            inst_floats.extend_from_slice(&[0.15, 0.0, 620.0, 3.2]);
            inst_floats.extend_from_slice(&[0.0; 16]);
            draws.push(DrawItem {
                mesh_key: None,
                inst_idx: h_idx,
                skin_ref_id: None,
                ref_id: None,
                is_transparent: true,
                shadow_only: false,
            });
        }

        let capsule_count = (capsule_floats.len() / CAPSULE_FLOATS) as f32;
        if !inst_floats.is_empty() {
            self.queue.write_buffer(&self.instance_buf, 0, to_bytes(&inst_floats));
        }
        if !palette_floats.is_empty() {
            self.queue.write_buffer(&self.palette_buf, 0, to_bytes(&palette_floats));
        }
        if !capsule_floats.is_empty() {
            self.queue.write_buffer(&self.capsule_buf, 0, to_bytes(&capsule_floats));
        }

        let grade = &session.world.cell.location_grade;
        let read_vec3 = |key: &str, def: [f32; 3]| -> [f32; 3] {
            grade
                .as_ref()
                .and_then(|g| g.get(key))
                .and_then(|v| v.as_array())
                .filter(|a| a.len() >= 3)
                .map(|a| [
                    a[0].as_f64().unwrap_or(def[0] as f64) as f32,
                    a[1].as_f64().unwrap_or(def[1] as f64) as f32,
                    a[2].as_f64().unwrap_or(def[2] as f64) as f32,
                ])
                .unwrap_or(def)
        };
        let read_f32 = |key: &str, def: f32| -> f32 {
            grade
                .as_ref()
                .and_then(|g| g.get(key))
                .and_then(|v| v.as_f64())
                .map(|x| x as f32)
                .unwrap_or(def)
        };

        let top_lux = read_vec3("interior_top_lux", [0.022, 0.026, 0.044]);
        let bot_lux = read_vec3("interior_bottom_lux", [0.010, 0.014, 0.024]);
        let accent = read_vec3("accent_rgb", [0.66, 0.33, 0.97]);
        let exposure = read_f32("exposure", 1.0);
        let bloom_intensity = read_f32("bloom_intensity", 0.42);
        let bloom_threshold = read_f32("bloom_threshold", 0.95);
        let fog_density = read_f32("fog_density", 0.014);
        let contrast = read_f32("contrast", 1.06);

        let mut u_buf = [0.0f32; 40];
        u_buf[0..16].copy_from_slice(&vp);
        u_buf[16..20].copy_from_slice(&[eye[0], eye[1], eye[2], session.time_s]);
        u_buf[20..24].copy_from_slice(&[top_lux[0], top_lux[1], top_lux[2], exposure]);
        u_buf[24..28].copy_from_slice(&[bot_lux[0], bot_lux[1], bot_lux[2], light_count as f32]);
        u_buf[28..32].copy_from_slice(&[accent[0], accent[1], accent[2], 0.0]);
        u_buf[32..36].copy_from_slice(&[0.65, 1.0, 1.0, capsule_count]);
        u_buf[36..40].copy_from_slice(&[0.012, 0.015, 0.032, fog_density]);
        self.queue.write_buffer(&self.uniform_buf, 0, to_bytes(&u_buf));

        let post_u = [
            exposure,
            bloom_intensity,
            bloom_threshold,
            if self.config.format.is_srgb() { 1.0 } else { 0.0 },
            contrast,
            0.22,
            0.0,
            0.0,
        ];
        self.queue.write_buffer(&self.post_uniform_buf, 0, to_bytes(&post_u));

        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("oasis_frame_enc"),
            });

        // 1. Shadow Atlas pass
        for (i, caster) in shadow_casters.iter().enumerate() {
            let dyn_offset = (caster.tile * 256) as u32;
            let mut su_floats = [0.0f32; 24];
            su_floats[0..16].copy_from_slice(&caster.lvp);
            su_floats[16..20].copy_from_slice(&[
                caster.light_pos[0],
                caster.light_pos[1],
                caster.light_pos[2],
                caster.radius_m,
            ]);
            su_floats[20..24].copy_from_slice(&[caster.mode, 0.0, 0.0, 0.0]);
            self.queue
                .write_buffer(&self.shadow_uniform_buf, dyn_offset as u64, to_bytes(&su_floats));
            let tx = ((caster.tile % 4) as u32 * SHADOW_TILE_SIZE) as f32;
            let ty = ((caster.tile / 4) as u32 * SHADOW_TILE_SIZE) as f32;
            let mut spass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("oasis_shadow_tile"),
                color_attachments: &[],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.shadow_atlas_view,
                    depth_ops: Some(wgpu::Operations {
                        load: if i == 0 {
                            wgpu::LoadOp::Clear(1.0)
                        } else {
                            wgpu::LoadOp::Load
                        },
                        store: wgpu::StoreOp::Store,
                    }),
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            spass.set_viewport(tx, ty, SHADOW_TILE_SIZE as f32, SHADOW_TILE_SIZE as f32, 0.0, 1.0);
            spass.set_scissor_rect(
                tx as u32,
                ty as u32,
                SHADOW_TILE_SIZE,
                SHADOW_TILE_SIZE,
            );
            spass.set_pipeline(&self.shadow_pipeline);
            spass.set_bind_group(0, &self.shadow_bg, &[dyn_offset]);
            for d in &draws {
                if d.is_transparent {
                    continue;
                }
                if caster.source_ref_id.is_some() && d.ref_id == caster.source_ref_id {
                    continue;
                }
                if let Some(k) = &d.mesh_key {
                    if let Some(gm) = self.static_meshes.get(k) {
                        spass.set_vertex_buffer(0, gm.vbuf.slice(..));
                        spass.set_index_buffer(gm.ibuf.slice(..), wgpu::IndexFormat::Uint32);
                        spass.draw_indexed(0..gm.index_count, 0, d.inst_idx..(d.inst_idx + 1));
                    }
                }
            }
        }

        // 2. HDR Reverse-Z Scene pass (opaque then transparent)
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("oasis_hdr_reverse_z_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &self.hdr_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color {
                            r: 0.008,
                            g: 0.006,
                            b: 0.015,
                            a: 1.0,
                        }),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.depth_view,
                    depth_ops: Some(wgpu::Operations {
                        load: wgpu::LoadOp::Clear(0.0),
                        store: wgpu::StoreOp::Store,
                    }),
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            pass.set_bind_group(0, &self.scene_bg, &[]);
            for transparent_pass in [false, true] {
                pass.set_pipeline(if transparent_pass {
                    &self.transparent_pipeline
                } else {
                    &self.scene_pipeline
                });
                for d in &draws {
                    if d.is_transparent != transparent_pass || d.shadow_only {
                        continue;
                    }
                    let skin_bg = d
                        .skin_ref_id
                        .as_ref()
                        .and_then(|id| self.actor_skin_bgs.get(id))
                        .unwrap_or(&self.default_skin_bg);
                    pass.set_bind_group(1, skin_bg, &[]);
                    if let Some(k) = &d.mesh_key {
                        if let Some(gm) = self.static_meshes.get(k) {
                            pass.set_vertex_buffer(0, gm.vbuf.slice(..));
                            pass.set_index_buffer(gm.ibuf.slice(..), wgpu::IndexFormat::Uint32);
                            pass.draw_indexed(0..gm.index_count, 0, d.inst_idx..(d.inst_idx + 1));
                        }
                    } else {
                        pass.set_vertex_buffer(0, self.unit_box.vbuf.slice(..));
                        pass.set_index_buffer(self.unit_box.ibuf.slice(..), wgpu::IndexFormat::Uint32);
                        pass.draw_indexed(0..self.unit_box.index_count, 0, d.inst_idx..(d.inst_idx + 1));
                    }
                }
            }
        }

        // 3. Post Tonemap + Bloom pass
        {
            let mut ppass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("oasis_post_tonemap_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &swap_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            ppass.set_pipeline(&self.post_pipeline);
            ppass.set_bind_group(0, &self.post_bg, &[]);
            ppass.draw(0..3, 0..1);
        }

        // 4. GPU 3D World-Space Selection Widget & Reticle pass
        let mut hud_verts = build_hud_vertices(
            &session.selection,
            &session.assets.selection_cfg,
            &session.camera,
            Some(&session.behavior),
            &session.world.entities,
            session.xpbd.grab_tether.as_ref().map(|t| t.target_world),
            session.status_flash.as_ref().map(|(s, _)| s.as_str()),
            &vp,
            self.config.width,
            self.config.height,
        );
        crate::tween_ui::append_sandbox_hud(
            &mut hud_verts,
            session,
            &vp,
            self.config.width,
            self.config.height,
        );
        if !hud_verts.is_empty() {
            let hud_u = [
                if self.config.format.is_srgb() { 1.0 } else { 0.0 },
                self.config.width as f32,
                self.config.height as f32,
                0.0,
            ];
            self.queue.write_buffer(&self.hud_uniform_buf, 0, to_bytes(&hud_u));
            self.queue.write_buffer(&self.hud_vbuf, 0, to_bytes(&hud_verts));
            let mut hpass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("oasis_hud_overlay_pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &swap_view,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Load,
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            hpass.set_pipeline(&self.hud_pipeline);
            hpass.set_bind_group(0, &self.hud_bg, &[]);
            hpass.set_vertex_buffer(0, self.hud_vbuf.slice(..));
            hpass.draw(0..(hud_verts.len() as u32), 0..1);
        }

        self.queue.submit(std::iter::once(encoder.finish()));
        output.present();
        Ok(())
    }
}
