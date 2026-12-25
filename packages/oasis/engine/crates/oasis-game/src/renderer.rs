use crate::game_state::GameSession;
use crate::hud_font::{
    build_font_atlas_rgba8, build_hud_vertices, HudVertex, ATLAS_H, ATLAS_W, MAX_HUD_VERTS,
};
use oasis_core::glb_mesh::GlbVertex;
use oasis_core::particles::MAX_PARTICLE_CAPACITY;
use oasis_core::skeleton::{mat4_mul, MAX_BONES};
use std::collections::BTreeMap;
use std::sync::Arc;
use wgpu::util::DeviceExt;
use winit::window::Window;

const SHADOW_ATLAS_SIZE: u32 = 4096;
const SHADOW_TILE_SIZE: u32 = 512;
const SHADOW_ATLAS_COLUMNS: u32 = SHADOW_ATLAS_SIZE / SHADOW_TILE_SIZE;
const MAX_SHADOW_TILES: usize = (SHADOW_ATLAS_COLUMNS * SHADOW_ATLAS_COLUMNS) as usize;
const MAX_LIGHTS: usize = 256;
const POINT_SHADOW_FACE_DIRS: [[f32; 3]; 6] = [
    [1.0, 0.0, 0.0],
    [-1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
    [0.0, -1.0, 0.0],
    [0.0, 0.0, 1.0],
    [0.0, 0.0, -1.0],
];
const MAX_CAPSULES: usize = 64;
const MAX_INSTANCES: usize = 2048;
const PARTICLE_INSTANCE_FLOATS: usize = 9;
const INSTANCE_FLOATS: usize = 40; // 160 bytes
const LIGHT_FLOATS: usize = 32; // 128 bytes
const CAPSULE_FLOATS: usize = 8; // 32 bytes
const SHADOW_UNIFORM_BYTES: u64 = 64;

fn to_bytes<T: Sized>(slice: &[T]) -> &[u8] {
    unsafe {
        std::slice::from_raw_parts(slice.as_ptr() as *const u8, std::mem::size_of_val(slice))
    }
}

fn morph_cache_key(ref_id: &str, vpath: &str, body_morphs: &BTreeMap<String, f32>) -> String {
    let mut key = format!("{ref_id}::{vpath}::m");
    let mut any = false;
    for (name, w) in body_morphs {
        let q = (w.clamp(0.0, 1.0) * 1000.0).round() as i32;
        if q > 0 {
            use std::fmt::Write;
            let _ = write!(&mut key, "|{name}={q}");
            any = true;
        }
    }
    if !any {
        key.push('0');
    }
    key
}

struct GpuMeshBuf {
    vbuf: wgpu::Buffer,
    ibuf: wgpu::Buffer,
    index_count: u32,
}

struct DynamicClothBuf {
    mesh: GpuMeshBuf,
    last_used_frame: u64,
}

#[inline]
pub(crate) fn needs_cloth_buffer_realloc(
    cached_index_count: u32,
    cached_vbuf_size: u64,
    next_index_count: u32,
    next_vbytes_len: u64,
) -> bool {
    cached_index_count != next_index_count || cached_vbuf_size != next_vbytes_len
}

/// Convert horizontal FOV (degrees) and viewport aspect ratio (`width / height`) to vertical FOV (radians).
pub(crate) fn horizontal_fov_to_vertical_rad(fov_x_deg: f32, aspect: f32) -> f32 {
    let half_x = fov_x_deg.clamp(20.0, 140.0).to_radians() * 0.5;
    2.0 * (half_x.tan() / aspect.max(0.25)).atan()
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

fn point_shadow_matrices(position: [f32; 3], radius: f32) -> [[f32; 16]; 6] {
    let faces = [
        ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]),
        ([-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]),
        ([0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
        ([0.0, -1.0, 0.0], [0.0, 0.0, -1.0]),
        ([0.0, 0.0, 1.0], [0.0, 1.0, 0.0]),
        ([0.0, 0.0, -1.0], [0.0, 1.0, 0.0]),
    ];
    let projection = mat4_std_perspective(std::f32::consts::FRAC_PI_2, 1.0, 0.1, radius.max(2.0));
    faces.map(|(direction, up)| {
        let target = std::array::from_fn(|i| position[i] + direction[i]);
        mat4_mul(&projection, &mat4_look_at(position, target, up))
    })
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

fn create_rgba_texture_and_view(
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    label: &str,
    width: u32,
    height: u32,
    rgba: &[u8],
) -> (wgpu::Texture, wgpu::TextureView) {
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
    let view = tex.create_view(&wgpu::TextureViewDescriptor::default());
    (tex, view)
}

fn create_hdr_and_depth(
    device: &wgpu::Device,
    width: u32,
    height: u32,
) -> (wgpu::Texture, wgpu::TextureView, wgpu::Texture, wgpu::TextureView) {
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
    let depth_view = depth_tex.create_view(&wgpu::TextureViewDescriptor::default());
    let hdr_view = hdr_tex.create_view(&wgpu::TextureViewDescriptor::default());
    (depth_tex, depth_view, hdr_tex, hdr_view)
}

pub struct GameRenderer {
    window: Arc<Window>,
    surface: wgpu::Surface<'static>,
    device: wgpu::Device,
    queue: wgpu::Queue,
    config: wgpu::SurfaceConfiguration,
    depth_tex: wgpu::Texture,
    depth_view: wgpu::TextureView,
    hdr_tex: wgpu::Texture,
    hdr_view: wgpu::TextureView,
    _shadow_atlas_tex: wgpu::Texture,
    shadow_atlas_view: wgpu::TextureView,
    scene_pipeline: wgpu::RenderPipeline,
    cutout_pipeline: wgpu::RenderPipeline,
    transparent_pipeline: wgpu::RenderPipeline,
    shadow_pipeline: wgpu::RenderPipeline,
    post_pipeline: wgpu::RenderPipeline,
    particle_pipeline: wgpu::RenderPipeline,
    hud_pipeline: wgpu::RenderPipeline,
    uniform_buf: wgpu::Buffer,
    instance_buf: wgpu::Buffer,
    light_buf: wgpu::Buffer,
    palette_buf: wgpu::Buffer,
    capsule_buf: wgpu::Buffer,
    shadow_uniform_buf: wgpu::Buffer,
    post_uniform_buf: wgpu::Buffer,
    particle_frame_buf: wgpu::Buffer,
    particle_instance_buf: wgpu::Buffer,
    particle_quad_buf: wgpu::Buffer,
    hud_uniform_buf: wgpu::Buffer,
    hud_vbuf: wgpu::Buffer,
    scene_bg: wgpu::BindGroup,
    shadow_bg: wgpu::BindGroup,
    post_bgl: wgpu::BindGroupLayout,
    post_bg: wgpu::BindGroup,
    particle_bg: wgpu::BindGroup,
    hud_bg: wgpu::BindGroup,
    hdr_sampler: wgpu::Sampler,
    skin_bgl: wgpu::BindGroupLayout,
    tex_sampler: wgpu::Sampler,
    _neutral_textures: Vec<wgpu::Texture>,
    neutral_albedo: wgpu::TextureView,
    neutral_norm: wgpu::TextureView,
    neutral_sss: wgpu::TextureView,
    neutral_emissive: wgpu::TextureView,
    default_skin_bg: wgpu::BindGroup,
    uploaded_textures: Vec<wgpu::Texture>,
    actor_skin_bgs: BTreeMap<String, wgpu::BindGroup>,
    static_meshes: BTreeMap<String, GpuMeshBuf>,
    dynamic_cloth_meshes: BTreeMap<String, DynamicClothBuf>,
    unit_box: GpuMeshBuf,
    last_assets_generation: u64,
    frame_index: u64,
    frame_light_floats: Vec<f32>,
    frame_inst_floats: Vec<f32>,
    frame_palette_floats: Vec<f32>,
    frame_capsule_floats: Vec<f32>,
    frame_shadow_staging: Vec<u8>,
    frame_particle_instances: Vec<[f32; PARTICLE_INSTANCE_FLOATS]>,
    frame_hud_verts: Vec<HudVertex>,
    frame_cloth_key_buf: String,
    prev_submission: Option<wgpu::SubmissionIndex>,
    pub dynamic_cloth_alloc_count: u64,
}

fn build_skin_resources(
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    skin_bgl: &wgpu::BindGroupLayout,
    tex_sampler: &wgpu::Sampler,
    neutral_albedo: &wgpu::TextureView,
    neutral_norm: &wgpu::TextureView,
    neutral_sss: &wgpu::TextureView,
    neutral_emissive: &wgpu::TextureView,
    session: &mut GameSession,
) -> (Vec<wgpu::Texture>, BTreeMap<String, wgpu::BindGroup>) {
    let mut referenced_textures: std::collections::BTreeSet<&str> = std::collections::BTreeSet::new();
    for ent in &session.world.entities {
        for p in [
            ent.skin_albedo_path.as_deref(),
            ent.skin_normal_path.as_deref(),
            ent.skin_sss_path.as_deref(),
            ent.diffuse_map.as_deref(),
            ent.normal_map.as_deref(),
            ent.pbr_map.as_deref(),
            ent.emissive_map.as_deref(),
        ]
        .into_iter()
        .flatten()
        {
            referenced_textures.insert(p);
        }
        for part in ent.actor_parts.values() {
            for p in [
                part.diffuse_map.as_deref(),
                part.normal_map.as_deref(),
                part.pbr_map.as_deref(),
                part.emissive_map.as_deref(),
            ]
            .into_iter()
            .flatten()
            {
                referenced_textures.insert(p);
            }
        }
        for slot in ent.equipped_apparel.values() {
            if let Some(p) = slot.diffuse_map.as_deref() {
                referenced_textures.insert(p);
            }
        }
    }
    let mut uploaded_textures = Vec::new();
    let mut uploaded_views: BTreeMap<String, wgpu::TextureView> = BTreeMap::new();
    for (vpath, img) in &session.assets.textures {
        if !referenced_textures.is_empty() && !referenced_textures.contains(vpath.as_str()) {
            continue;
        }
        let (tex, view) = create_rgba_texture_and_view(
            device,
            queue,
            vpath,
            img.width,
            img.height,
            &img.rgba,
        );
        uploaded_textures.push(tex);
        uploaded_views.insert(vpath.clone(), view);
    }
    // Reclaim decoded CPU RGBA8 RAM once active textures are staged to VRAM.
    session.assets.textures.clear();

    let mut actor_skin_bgs = BTreeMap::new();
    for (vpath, tview) in &uploaded_views {
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some(vpath),
            layout: skin_bgl,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::TextureView(tview),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(neutral_norm),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::TextureView(neutral_sss),
                },
                wgpu::BindGroupEntry {
                    binding: 3,
                    resource: wgpu::BindingResource::TextureView(neutral_emissive),
                },
                wgpu::BindGroupEntry {
                    binding: 4,
                    resource: wgpu::BindingResource::Sampler(tex_sampler),
                },
            ],
        });
        actor_skin_bgs.insert(vpath.clone(), bg);
    }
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
                .unwrap_or(neutral_albedo);
            let n_view = ent
                .skin_normal_path
                .as_ref()
                .or(ent.normal_map.as_ref())
                .and_then(|p| uploaded_views.get(p))
                .unwrap_or(neutral_norm);
            let s_view = ent
                .skin_sss_path
                .as_ref()
                .or(ent.pbr_map.as_ref())
                .and_then(|p| uploaded_views.get(p))
                .unwrap_or(neutral_sss);
            let e_view = ent
                .emissive_map
                .as_ref()
                .and_then(|p| uploaded_views.get(p))
                .unwrap_or(neutral_emissive);
            let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(&ent.ref_id),
                layout: skin_bgl,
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
                        resource: wgpu::BindingResource::Sampler(tex_sampler),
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
                    .unwrap_or(neutral_albedo);
                let n_view = part
                    .normal_map
                    .as_ref()
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(neutral_norm);
                let s_view = part
                    .pbr_map
                    .as_ref()
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(neutral_sss);
                let e_view = part
                    .emissive_map
                    .as_ref()
                    .and_then(|p| uploaded_views.get(p))
                    .unwrap_or(neutral_emissive);
                let key = format!("{}::{}", ent.ref_id, part_name);
                let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some(&key),
                    layout: skin_bgl,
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
                            resource: wgpu::BindingResource::Sampler(tex_sampler),
                        },
                    ],
                });
                actor_skin_bgs.insert(key, bg);
            }
        }
    }
    (uploaded_textures, actor_skin_bgs)
}

fn build_static_mesh_cache(
    device: &wgpu::Device,
    session: &GameSession,
) -> BTreeMap<String, GpuMeshBuf> {
    let mut referenced_meshes: std::collections::BTreeSet<&str> = std::collections::BTreeSet::new();
    for ent in &session.world.entities {
        if let Some(mp) = ent.mesh_path.as_deref() {
            referenced_meshes.insert(mp);
        }
        for mp in ent.body_meshes.values() {
            referenced_meshes.insert(mp.as_str());
        }
        for slot in ent.equipped_apparel.values() {
            referenced_meshes.insert(slot.mesh_path.as_str());
        }
    }
    for flora in &session.world.floating_flora {
        referenced_meshes.insert(flora.mesh_path.as_str());
    }
    for weap in &session.inventory_weapons {
        referenced_meshes.insert(weap.mesh_path.as_str());
    }
    let mut static_meshes = BTreeMap::new();
    for (vpath, mesh) in &session.assets.meshes {
        if !referenced_meshes.is_empty() && !referenced_meshes.contains(vpath.as_str()) {
            continue;
        }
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

    for ent in &session.world.entities {
        if ent.kind == "Actor" {
            let apparel_morphed = ent.equipped_apparel.values().filter_map(|slot| {
                (!ent.body_morphs.is_empty()
                    && session
                        .assets
                        .meshes
                        .get(&slot.mesh_path)
                        .is_some_and(|m| !m.morph_targets.is_empty()))
                .then_some(slot.mesh_path.as_str())
            });
            for vpath in ent
                .body_meshes
                .values()
                .map(String::as_str)
                .chain(apparel_morphed)
            {
                if let Some(mesh) = session.assets.meshes.get(vpath) {
                    let key = morph_cache_key(&ent.ref_id, vpath, &ent.body_morphs);
                    if static_meshes.contains_key(&key) {
                        continue;
                    }
                    let morphed = mesh.evaluate_morph_weights(&ent.body_morphs);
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

    let orb_mesh = oasis_core::mesh_gen::gen_force_pulse_orb_glb();
    let orb_vbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("__spell_force_pulse_orb"),
        contents: to_bytes(&orb_mesh.vertices),
        usage: wgpu::BufferUsages::VERTEX,
    });
    let orb_ibuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("__spell_force_pulse_orb_idx"),
        contents: to_bytes(&orb_mesh.indices),
        usage: wgpu::BufferUsages::INDEX,
    });
    static_meshes.insert(
        "__spell_force_pulse_orb".to_string(),
        GpuMeshBuf {
            vbuf: orb_vbuf,
            ibuf: orb_ibuf,
            index_count: orb_mesh.indices.len() as u32,
        },
    );
    static_meshes
}

impl GameRenderer {
    pub fn new(window: Arc<Window>, session: &mut GameSession) -> Result<Self, String> {
        let size = window.inner_size();
        let instance = wgpu::Instance::default();
        let surface = instance
            .create_surface(Arc::clone(&window))
            .map_err(|e| format!("Failed to create wgpu surface: {e}"))?;
        let adapter = instance
            .enumerate_adapters(wgpu::Backends::VULKAN | wgpu::Backends::PRIMARY)
            .into_iter()
            .filter(|a| a.is_surface_supported(&surface))
            .max_by_key(|a| {
                let info = a.get_info();
                let dt_rank = match info.device_type {
                    wgpu::DeviceType::DiscreteGpu => 4u8,
                    wgpu::DeviceType::IntegratedGpu => 3,
                    wgpu::DeviceType::VirtualGpu => 2,
                    wgpu::DeviceType::Other => 1,
                    wgpu::DeviceType::Cpu => 0,
                };
                let be_rank = match info.backend {
                    wgpu::Backend::Vulkan | wgpu::Backend::Dx12 | wgpu::Backend::Metal => 2u8,
                    _ => 1,
                };
                (dt_rank, be_rank)
            })
            .or_else(|| {
                pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
                    power_preference: wgpu::PowerPreference::HighPerformance,
                    compatible_surface: Some(&surface),
                    force_fallback_adapter: false,
                }))
            })
            .ok_or("No compatible DX12/Vulkan GPU adapter found")?;
        let adapter_info = adapter.get_info();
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
        let uncapped = std::env::var("OASIS_UNCAPPED_FPS").ok().as_deref() == Some("1");
        let present_mode = if uncapped && caps.present_modes.contains(&wgpu::PresentMode::Mailbox) {
            wgpu::PresentMode::Mailbox
        } else {
            wgpu::PresentMode::Fifo
        };
        let format = caps
            .formats
            .iter()
            .copied()
            .find(|f| !f.is_srgb())
            .unwrap_or(caps.formats[0]);

        eprintln!(
            "[oasis-gpu] Selected adapter: {} ({:?}, {:?}, driver: {} {}, present={:?}, supported={:?})",
            adapter_info.name,
            adapter_info.device_type,
            adapter_info.backend,
            adapter_info.driver,
            adapter_info.driver_info,
            present_mode,
            caps.present_modes
        );

        let config = wgpu::SurfaceConfiguration {
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
            format,
            width: size.width.max(1),
            height: size.height.max(1),
            present_mode,
            alpha_mode: caps.alpha_modes[0],
            view_formats: vec![],
            desired_maximum_frame_latency: 2,
        };
        surface.configure(&device, &config);

        let (depth_tex, depth_view, hdr_tex, hdr_view) =
            create_hdr_and_depth(&device, config.width, config.height);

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
            size: 192,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let instance_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("instance_storage"),
            size: (MAX_INSTANCES * INSTANCE_FLOATS * 4) as u64,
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
            size: (32 * MAX_BONES * 16 * 4) as u64,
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
        let (na_tex, neutral_albedo) =
            create_rgba_texture_and_view(&device, &queue, "neutral_albedo", 1, 1, &[255, 255, 255, 255]);
        let (nn_tex, neutral_norm) =
            create_rgba_texture_and_view(&device, &queue, "neutral_norm", 1, 1, &[128, 128, 255, 255]);
        let (ns_tex, neutral_sss) =
            create_rgba_texture_and_view(&device, &queue, "neutral_sss", 1, 1, &[128, 128, 255, 0]);
        let (ne_tex, neutral_emissive) =
            create_rgba_texture_and_view(&device, &queue, "neutral_emissive", 1, 1, &[0, 0, 0, 255]);
        let mut _neutral_textures = vec![na_tex, nn_tex, ns_tex, ne_tex];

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

        let (uploaded_textures, actor_skin_bgs) = build_skin_resources(
            &device,
            &queue,
            &skin_bgl,
            &tex_sampler,
            &neutral_albedo,
            &neutral_norm,
            &neutral_sss,
            &neutral_emissive,
            session,
        );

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
                    blend: None,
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

        let cutout_entry = if session.assets.shader_wgsl.contains("fn fs_cutout") {
            "fs_cutout"
        } else {
            "fs_main"
        };
        let cutout_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_cutout_reverse_z_pipeline"),
            layout: Some(&scene_pl),
            vertex: wgpu::VertexState {
                module: &scene_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: std::slice::from_ref(&vertex_layout),
            },
            fragment: Some(wgpu::FragmentState {
                module: &scene_shader,
                entry_point: Some(cutout_entry),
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

        let particle_shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("oasis_particle_billboards"),
            source: wgpu::ShaderSource::Wgsl(
                r#"
struct ParticleFrame {
    view_proj: mat4x4<f32>,
    camera_right: vec4<f32>,
    camera_up: vec4<f32>,
};

struct VertexOut {
    @builtin(position) clip_pos: vec4<f32>,
    @location(0) color: vec4<f32>,
    @location(1) emissive: f32,
    @location(2) corner: vec2<f32>,
};

@group(0) @binding(0) var<uniform> frame: ParticleFrame;

@vertex
fn vs_main(
    @location(0) corner: vec2<f32>,
    @location(1) center_size: vec4<f32>,
    @location(2) color: vec4<f32>,
    @location(3) emissive: f32,
) -> VertexOut {
    let world_pos = center_size.xyz
        + frame.camera_right.xyz * corner.x * center_size.w
        + frame.camera_up.xyz * corner.y * center_size.w;
    var out: VertexOut;
    out.clip_pos = frame.view_proj * vec4<f32>(world_pos, 1.0);
    out.color = color;
    out.emissive = emissive;
    out.corner = corner;
    return out;
}

@fragment
fn fs_main(input: VertexOut) -> @location(0) vec4<f32> {
    let radial_alpha = 1.0 - smoothstep(0.05, 1.0, dot(input.corner, input.corner));
    return vec4<f32>(
        input.color.rgb * (1.0 + input.emissive),
        input.color.a * radial_alpha
    );
}
"#
                .into(),
            ),
        });
        let particle_frame_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("particle_frame_uniform"),
            size: 96,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let particle_instance_buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("particle_instances"),
            size: (MAX_PARTICLE_CAPACITY * PARTICLE_INSTANCE_FLOATS * 4) as u64,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let particle_quad_buf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("particle_billboard_quad"),
            contents: to_bytes(&[
                [-1.0f32, -1.0],
                [1.0, -1.0],
                [1.0, 1.0],
                [-1.0, -1.0],
                [1.0, 1.0],
                [-1.0, 1.0],
            ]),
            usage: wgpu::BufferUsages::VERTEX,
        });
        let particle_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("oasis_particle_bgl"),
            entries: &[wgpu::BindGroupLayoutEntry {
                binding: 0,
                visibility: wgpu::ShaderStages::VERTEX,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Uniform,
                    has_dynamic_offset: false,
                    min_binding_size: wgpu::BufferSize::new(96),
                },
                count: None,
            }],
        });
        let particle_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("oasis_particle_bg"),
            layout: &particle_bgl,
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: particle_frame_buf.as_entire_binding(),
            }],
        });
        let particle_pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("oasis_particle_pl"),
            bind_group_layouts: &[&particle_bgl],
            push_constant_ranges: &[],
        });
        let particle_quad_layout = wgpu::VertexBufferLayout {
            array_stride: 8,
            step_mode: wgpu::VertexStepMode::Vertex,
            attributes: &[wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Float32x2,
                offset: 0,
                shader_location: 0,
            }],
        };
        let particle_instance_layout = wgpu::VertexBufferLayout {
            array_stride: (PARTICLE_INSTANCE_FLOATS * 4) as wgpu::BufferAddress,
            step_mode: wgpu::VertexStepMode::Instance,
            attributes: &[
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x4,
                    offset: 0,
                    shader_location: 1,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x4,
                    offset: 16,
                    shader_location: 2,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32,
                    offset: 32,
                    shader_location: 3,
                },
            ],
        };
        let particle_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("oasis_particle_billboard_pipeline"),
            layout: Some(&particle_pl),
            vertex: wgpu::VertexState {
                module: &particle_shader,
                entry_point: Some("vs_main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                buffers: &[particle_quad_layout, particle_instance_layout],
            },
            fragment: Some(wgpu::FragmentState {
                module: &particle_shader,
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
        let (hud_atlas_tex, hud_atlas_view) = create_rgba_texture_and_view(
            &device,
            &queue,
            "hud_font_atlas",
            ATLAS_W,
            ATLAS_H,
            &hud_atlas_rgba,
        );
        _neutral_textures.push(hud_atlas_tex);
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

        let static_meshes = build_static_mesh_cache(&device, session);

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
            window,
            surface,
            device,
            queue,
            config,
            depth_tex,
            depth_view,
            hdr_tex,
            hdr_view,
            _shadow_atlas_tex: shadow_atlas_tex,
            shadow_atlas_view,
            scene_pipeline,
            cutout_pipeline,
            transparent_pipeline,
            shadow_pipeline,
            post_pipeline,
            particle_pipeline,
            hud_pipeline,
            uniform_buf,
            instance_buf,
            light_buf,
            palette_buf,
            capsule_buf,
            shadow_uniform_buf,
            post_uniform_buf,
            particle_frame_buf,
            particle_instance_buf,
            particle_quad_buf,
            hud_uniform_buf,
            hud_vbuf,
            scene_bg,
            shadow_bg,
            post_bgl,
            post_bg,
            particle_bg,
            hud_bg,
            hdr_sampler,
            skin_bgl,
            tex_sampler,
            _neutral_textures,
            neutral_albedo,
            neutral_norm,
            neutral_sss,
            neutral_emissive,
            default_skin_bg,
            uploaded_textures,
            actor_skin_bgs,
            static_meshes,
            dynamic_cloth_meshes: BTreeMap::new(),
            unit_box,
            last_assets_generation: session.assets_generation,
            frame_index: 0,
            frame_light_floats: Vec::with_capacity(MAX_LIGHTS * 32),
            frame_inst_floats: Vec::with_capacity(2048 * INSTANCE_FLOATS),
            frame_palette_floats: Vec::with_capacity(32 * MAX_BONES * 16),
            frame_capsule_floats: Vec::with_capacity(MAX_CAPSULES * CAPSULE_FLOATS),
            frame_shadow_staging: Vec::with_capacity(MAX_SHADOW_TILES * 256),
            frame_particle_instances: Vec::with_capacity(256),
            frame_hud_verts: Vec::with_capacity(2048),
            frame_cloth_key_buf: String::with_capacity(64),
            prev_submission: None,
            dynamic_cloth_alloc_count: 0,
        })
    }

    fn evict_static_meshes_with_prefix(&mut self, prefix: &str) {
        let keys: Vec<String> = self
            .static_meshes
            .keys()
            .filter(|k| k.starts_with(prefix))
            .cloned()
            .collect();
        for key in keys {
            if let Some(gm) = self.static_meshes.remove(&key) {
                gm.vbuf.destroy();
                gm.ibuf.destroy();
            }
        }
    }

    pub fn resize(&mut self, width: u32, height: u32) {
        if width == 0 || height == 0 {
            return;
        }
        self.config.width = width;
        self.config.height = height;
        self.surface.configure(&self.device, &self.config);
        self.depth_tex.destroy();
        self.hdr_tex.destroy();
        let (depth_tex, depth_view, hdr_tex, hdr_view) =
            create_hdr_and_depth(&self.device, width, height);
        self.depth_tex = depth_tex;
        self.depth_view = depth_view;
        self.hdr_tex = hdr_tex;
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
        // Wait for the previous frame's GPU submission fence before issuing new queue.write_buffer
        // uploads so wgpu 24 recycles PendingWrites Vulkan staging chunks (prevents cloth_sim RSS growth).
        if let Some(prev_sub) = self.prev_submission.take() {
            let _ = self.device.poll(wgpu::Maintain::WaitForSubmissionIndex(prev_sub));
        }
        if session.assets_generation != self.last_assets_generation {
            for (_, gm) in std::mem::take(&mut self.static_meshes) {
                gm.vbuf.destroy();
                gm.ibuf.destroy();
            }
            for (_, gm) in std::mem::take(&mut self.dynamic_cloth_meshes) {
                gm.mesh.vbuf.destroy();
                gm.mesh.ibuf.destroy();
            }
            if !session.assets.textures.is_empty() {
                for tex in std::mem::take(&mut self.uploaded_textures) {
                    tex.destroy();
                }
                let (uploaded_textures, actor_skin_bgs) = build_skin_resources(
                    &self.device,
                    &self.queue,
                    &self.skin_bgl,
                    &self.tex_sampler,
                    &self.neutral_albedo,
                    &self.neutral_norm,
                    &self.neutral_sss,
                    &self.neutral_emissive,
                    session,
                );
                self.uploaded_textures = uploaded_textures;
                self.actor_skin_bgs = actor_skin_bgs;
            }
            self.static_meshes = build_static_mesh_cache(&self.device, session);
            self.last_assets_generation = session.assets_generation;
        }
        self.frame_index = self.frame_index.wrapping_add(1);
        let cur_frame = self.frame_index;
        let output = self.surface.get_current_texture()?;
        let swap_view = output
            .texture
            .create_view(&wgpu::TextureViewDescriptor::default());

        let cam_head_pos = session.camera_head_pos();

        let (eye, target) = session.camera.compute_eye_and_target_with_obstacles(
            cam_head_pos,
            session.world.cell.bounds_m,
            &session.xpbd.static_obstacles,
        );
        let aspect = self.config.width as f32 / self.config.height.max(1) as f32;
        let proj = mat4_reverse_z_perspective(
            horizontal_fov_to_vertical_rad(session.camera.fov_deg, aspect),
            aspect,
            0.04,
            120.0,
        );
        let view_m = mat4_look_at(eye, target, [0.0, 1.0, 0.0]);
        let vp = mat4_mul(&proj, &view_m);
        // Phase 2: automatic roof culling. Upper planes hide when the player
        // stands under a roof or the orbit camera looks through a roof slab.
        let player_pos = session
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == session.world.player_ref_id)
            .map(|e| e.position)
            .unwrap_or([0.0, 1.57, -3.70]);
        let player_plane = crate::roof_visibility::plane_of_y_floor(player_pos[1]);
        let player_under_roof = crate::roof_visibility::is_under_roof(
            player_pos[0],
            player_pos[2],
            &session.world.entities,
        );
        let camera_los_hits_roof = crate::roof_visibility::camera_segment_hits_roof(
            eye,
            player_pos,
            &session.world.entities,
        );
        let cam_dir = [target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]];
        let cam_pitch_deg = -cam_dir[1].clamp(-0.99, 0.99).asin().to_degrees();
        let top_visible_plane = crate::roof_visibility::compute_top_visible_plane(
            player_plane,
            cam_pitch_deg,
            session.roofs_hidden,
            player_under_roof,
            camera_los_hits_roof,
        );
        let camera_right = [view_m[0], view_m[4], view_m[8], 0.0];
        let camera_up = [view_m[1], view_m[5], view_m[9], 0.0];
        let mut particle_frame = [0.0f32; 24];
        particle_frame[..16].copy_from_slice(&vp);
        particle_frame[16..20].copy_from_slice(&camera_right);
        particle_frame[20..24].copy_from_slice(&camera_up);
        self.queue
            .write_buffer(&self.particle_frame_buf, 0, to_bytes(&particle_frame));
        let particle_instances = session.world.particles.render_instances();
        let mut particle_instance_data = std::mem::take(&mut self.frame_particle_instances);
        particle_instance_data.clear();
        particle_instance_data.extend(particle_instances.iter().map(|particle| {
            [
                particle.position[0],
                particle.position[1],
                particle.position[2],
                particle.size_m,
                particle.color_rgba[0],
                particle.color_rgba[1],
                particle.color_rgba[2],
                particle.color_rgba[3],
                particle.emissive,
            ]
        }));
        if !particle_instance_data.is_empty() {
            self.queue.write_buffer(
                &self.particle_instance_buf,
                0,
                to_bytes(&particle_instance_data),
            );
        }

        // Build real placed + LightPlacer lights (zero fake lights)
        struct ShadowCasterTile {
            tile: usize,
            lvp: [f32; 16],
            source_ref_id: Option<String>,
            light_pos: [f32; 3],
            light_radius: f32,
            face_dir: [f32; 3],
        }
        let mut light_floats = std::mem::take(&mut self.frame_light_floats);
        light_floats.clear();
        let mut shadow_casters: Vec<ShadowCasterTile> = Vec::new();
        let light_count = session
            .world
            .lights
            .iter()
            .filter(|light| light.enabled)
            .take(MAX_LIGHTS)
            .count();
        for l in session
            .world
            .lights
            .iter()
            .filter(|light| light.enabled)
            .take(MAX_LIGHTS)
        {
            let dir = l.direction;
            let is_spot = l.outer_cos > -0.999;
            let tiles_needed = if is_spot { 1 } else { 6 };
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
                    let dlen = (dir[0] * dir[0] + dir[1] * dir[1] + dir[2] * dir[2]).sqrt().max(1e-5);
                    shadow_casters.push(ShadowCasterTile {
                        tile: first_tile,
                        lvp,
                        source_ref_id: src_ref,
                        light_pos: l.position,
                        light_radius: l.radius_m,
                        face_dir: [dir[0] / dlen, dir[1] / dlen, dir[2] / dlen],
                    });
                    (first_tile as f32, lvp)
                } else {
                    for (face, lvp) in point_shadow_matrices(l.position, l.radius_m).into_iter().enumerate() {
                        shadow_casters.push(ShadowCasterTile {
                            tile: first_tile + face,
                            lvp,
                            source_ref_id: src_ref.clone(),
                            light_pos: l.position,
                            light_radius: l.radius_m,
                            face_dir: POINT_SHADOW_FACE_DIRS[face],
                        });
                    }
                    (first_tile as f32, [0.0; 16])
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
        self.frame_light_floats = light_floats;

        // Build actor joint palettes & bone capsules + draw list
        #[derive(Clone, Copy, PartialEq, Eq)]
        enum DrawPass {
            Opaque,
            Cutout,
            Transparent,
        }
        struct DrawItem {
            mesh_key: Option<String>,
            inst_idx: u32,
            skin_ref_id: Option<String>,
            ref_id: Option<String>,
            pass_kind: DrawPass,
            shadow_only: bool,
            world_pos: [f32; 3],
            bound_radius: f32,
        }
        let mut inst_floats = std::mem::take(&mut self.frame_inst_floats);
        inst_floats.clear();
        let mut palette_floats = std::mem::take(&mut self.frame_palette_floats);
        palette_floats.clear();
        let mut capsule_floats = std::mem::take(&mut self.frame_capsule_floats);
        capsule_floats.clear();
        let mut draws: Vec<DrawItem> = Vec::new();
        let mut palette_cursor: usize = 0;
        let max_palette_mats: usize = 32 * MAX_BONES;

        if let Some(wp) = &session.world.cell.water_pool {
            let wp_surface_y = wp.center[1] + wp.size[1] * 0.5;
            let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
            let m = mat4_model([wp.center[0], wp_surface_y + 0.01, wp.center[2]], 0.0, [wp.size[0], 0.1, wp.size[2]]);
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
                pass_kind: DrawPass::Transparent,
                shadow_only: false,
                world_pos: wp.center,
                bound_radius: wp.size[0].max(wp.size[2]) * 0.5,
            });
        }

        let flora_temp_k = session
            .world
            .cell
            .water_pool
            .as_ref()
            .map(|wp| wp.temp_k)
            .unwrap_or(session.world.cell.ambient_temp_k);
        for flora in &session.world.floating_flora {
            if !self.static_meshes.contains_key(&flora.mesh_path) {
                if let Some(mesh) = session.assets.meshes.get(&flora.mesh_path) {
                    let vbuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some(&flora.mesh_path),
                        contents: to_bytes(&mesh.vertices),
                        usage: wgpu::BufferUsages::VERTEX,
                    });
                    let ibuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some(&flora.mesh_path),
                        contents: to_bytes(&mesh.indices),
                        usage: wgpu::BufferUsages::INDEX,
                    });
                    self.static_meshes.insert(
                        flora.mesh_path.clone(),
                        GpuMeshBuf {
                            vbuf,
                            ibuf,
                            index_count: mesh.indices.len() as u32,
                        },
                    );
                } else {
                    continue;
                }
            }
            let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
            let m = mat4_model(
                flora.position,
                flora.yaw_deg,
                [flora.scale, flora.scale, flora.scale],
            );
            inst_floats.extend_from_slice(&m);
            inst_floats.extend_from_slice(&[
                flora.pigment_rgb[0],
                flora.pigment_rgb[1],
                flora.pigment_rgb[2],
                0.0,
            ]);
            inst_floats.extend_from_slice(&[0.38, 0.45, flora_temp_k, 0.08]);
            inst_floats.extend_from_slice(&[0.0, 0.35, 0.0, 0.0]);
            inst_floats.extend_from_slice(&[0.08, 0.0, 0.0, 0.0]);
            inst_floats.extend_from_slice(&[0.0, -1.0, 0.0, 0.08]);
            inst_floats.extend_from_slice(&[0.85, 0.0, 0.15, 0.0]);
            draws.push(DrawItem {
                mesh_key: Some(flora.mesh_path.clone()),
                inst_idx: idx,
                skin_ref_id: None,
                ref_id: Some(flora.id.clone()),
                pass_kind: DrawPass::Opaque,
                shadow_only: false,
                world_pos: flora.position,
                bound_radius: 0.35 * flora.scale,
            });
        }

        for ent in &session.world.entities {
            // Phase 2: cull pieces on planes above the top visible plane.
            if ent.plane > top_visible_plane {
                continue;
            }
            if ent.kind == "Actor" {
                let is_player = ent.ref_id == session.world.player_ref_id;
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
                let palette_offset = if palette_cursor + MAX_BONES <= max_palette_mats {
                    let off = palette_cursor as f32;
                    for m in &palette {
                        palette_floats.extend_from_slice(m);
                    }
                    palette_cursor += MAX_BONES;
                    off
                } else {
                    -1.0
                };

                // Approximate torso + head + lower-leg capsules in world space for soft shadows & water limb-ripples
                let ripple_w = session
                    .actor_water_ripple
                    .get(&ent.ref_id)
                    .copied()
                    .unwrap_or(0.0)
                    .clamp(0.0, 1.0);
                let owner_and_ripple = if palette_offset >= 0.0 {
                    palette_offset + ripple_w * 0.45
                } else {
                    -1.0
                };
                if capsule_floats.len() / CAPSULE_FLOATS + 2 <= MAX_CAPSULES {
                    if let Some(ai) = session.xpbd.actors.iter().position(|a| a.ref_id == ent.ref_id) {
                        for cap in session.xpbd.actor_shadow_capsules(ai, owner_and_ripple) {
                            capsule_floats.extend_from_slice(&cap);
                        }
                        if capsule_floats.len() / CAPSULE_FLOATS + 2 <= MAX_CAPSULES {
                            let bi = &session.xpbd.actors[ai].body_indices;
                            if let (Some(&tl), Some(&fl), Some(&tr), Some(&fr)) =
                                (bi.get(10), bi.get(12), bi.get(13), bi.get(15))
                            {
                                let p_tl = session.xpbd.bodies[tl].pos;
                                let p_fl = session.xpbd.bodies[fl].pos;
                                let p_tr = session.xpbd.bodies[tr].pos;
                                let p_fr = session.xpbd.bodies[fr].pos;
                                capsule_floats.extend_from_slice(&[
                                    p_fl[0], p_fl[1], p_fl[2], 0.068,
                                    p_tl[0], p_tl[1], p_tl[2], owner_and_ripple,
                                ]);
                                capsule_floats.extend_from_slice(&[
                                    p_fr[0], p_fr[1], p_fr[2], 0.068,
                                    p_tr[0], p_tr[1], p_tr[2], owner_and_ripple,
                                ]);
                            }
                        }
                    } else {
                        capsule_floats.extend_from_slice(&[
                            ent.position[0], ent.position[1] + 0.35, ent.position[2], 0.22,
                            ent.position[0], ent.position[1] + 1.35, ent.position[2], owner_and_ripple,
                        ]);
                        capsule_floats.extend_from_slice(&[
                            ent.position[0], ent.position[1] + 1.40, ent.position[2], 0.14,
                            ent.position[0], ent.position[1] + 1.65, ent.position[2], owner_and_ripple,
                        ]);
                    }
                }

                let hide_player_head = is_player && session.camera.is_first_person_view();
                let vis_s = crate::game_state::actor_visual_scale(ent);
                let model =
                    mat4_model(ent.position, ent.rotation_deg[1], [vis_s, vis_s, vis_s]);

                let wing_amp = (ent.target_exotic_boost / 2.6).clamp(0.0, 1.0);
                let wing_glow_wave = 0.5 + 0.5 * (session.time_s * std::f32::consts::TAU * 1.6).sin();
                let wing_pulse = wing_amp * (0.35 + 0.65 * wing_glow_wave);
                let _wing_model = model;
                let hidden_slots = oasis_sim::hidden_body_mesh_slots(&ent.equipped_apparel);

                let actor_phys_opt = session
                    .xpbd
                    .actors
                    .iter()
                    .find(|a| a.ref_id == ent.ref_id);
                let cloth_actor_surfaces = actor_phys_opt.map(|a| &a.cloth_surfaces);

                for (part_name, vpath) in &ent.body_meshes {
                    if hidden_slots.contains(part_name.as_str()) {
                        continue;
                    }
                    let body_cloth_key = format!("body::{part_name}");
                    let mut used_dynamic_body_cloth = false;
                    let key = if let Some(surface) = cloth_actor_surfaces.and_then(|m| m.get(body_cloth_key.as_str())) {
                        use std::fmt::Write;
                        self.frame_cloth_key_buf.clear();
                        let _ = write!(&mut self.frame_cloth_key_buf, "cloth::{}::body::{part_name}", ent.ref_id);
                        let vbytes = to_bytes(&surface.cpu_vertices);
                        let idx_len = surface.indices.len() as u32;
                        let vlen = vbytes.len() as u64;
                        let hit = if let Some(gm) = self.dynamic_cloth_meshes.get_mut(&self.frame_cloth_key_buf) {
                            if !needs_cloth_buffer_realloc(gm.mesh.index_count, gm.mesh.vbuf.size(), idx_len, vlen) {
                                self.queue.write_buffer(&gm.mesh.vbuf, 0, vbytes);
                                gm.last_used_frame = cur_frame;
                                true
                            } else {
                                false
                            }
                        } else {
                            false
                        };
                        if !hit {
                            if let Some(old_gm) = self.dynamic_cloth_meshes.remove(&self.frame_cloth_key_buf) {
                                old_gm.mesh.vbuf.destroy();
                                old_gm.mesh.ibuf.destroy();
                            }
                            let vbuf = self.device.create_buffer_init(
                                &wgpu::util::BufferInitDescriptor {
                                    label: Some(&self.frame_cloth_key_buf),
                                    contents: vbytes,
                                    usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
                                },
                            );
                            let ibuf = self.device.create_buffer_init(
                                &wgpu::util::BufferInitDescriptor {
                                    label: Some(&self.frame_cloth_key_buf),
                                    contents: to_bytes(&surface.indices),
                                    usage: wgpu::BufferUsages::INDEX,
                                },
                            );
                            self.dynamic_cloth_meshes.insert(
                                self.frame_cloth_key_buf.clone(),
                                DynamicClothBuf {
                                    mesh: GpuMeshBuf {
                                        vbuf,
                                        ibuf,
                                        index_count: idx_len,
                                    },
                                    last_used_frame: cur_frame,
                                },
                            );
                            self.dynamic_cloth_alloc_count = self.dynamic_cloth_alloc_count.wrapping_add(1);
                        }
                        used_dynamic_body_cloth = true;
                        self.frame_cloth_key_buf.clone()
                    } else {
                        let static_key = morph_cache_key(&ent.ref_id, vpath, &ent.body_morphs);
                        if !self.static_meshes.contains_key(&static_key) {
                            if let Some(mesh) = session.assets.meshes.get(vpath) {
                                let prefix = format!("{}::{}::m", ent.ref_id, vpath);
                                self.evict_static_meshes_with_prefix(&prefix);
                                let morphed = mesh.evaluate_morph_weights(&ent.body_morphs);
                                let vbuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                                    label: Some(&static_key),
                                    contents: to_bytes(&morphed),
                                    usage: wgpu::BufferUsages::VERTEX,
                                });
                                let ibuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                                    label: Some(&static_key),
                                    contents: to_bytes(&mesh.indices),
                                    usage: wgpu::BufferUsages::INDEX,
                                });
                                self.static_meshes.insert(
                                    static_key.clone(),
                                    GpuMeshBuf {
                                        vbuf,
                                        ibuf,
                                        index_count: mesh.indices.len() as u32,
                                    },
                                );
                            } else {
                                continue;
                            }
                        }
                        static_key
                    };
                    let is_head_part = matches!(
                        part_name.as_str(),
                        "head"
                            | "head_mount"
                            | "eyes"
                            | "lashes"
                            | "brows"
                            | "eyebrows"
                            | "mouth"
                            | "hair"
                            | "facial_hair"
                            | "ears"
                            | "cap"
                            | "hat"
                    );
                    let part_spec = ent.actor_parts.get(part_name).or_else(|| {
                        if part_name == "brows" {
                            ent.actor_parts.get("eyebrows")
                        } else if part_name == "eyebrows" {
                            ent.actor_parts.get("brows")
                        } else if part_name == "back" {
                            ent.actor_parts.get("wings")
                        } else if part_name == "wings" {
                            ent.actor_parts.get("back")
                        } else if matches!(part_name.as_str(), "pelvis" | "pelvis_attachment" | "genital") {
                            ent.actor_parts
                                .get("pelvis")
                                .or_else(|| ent.actor_parts.get("pelvis_attachment"))
                                .or_else(|| ent.actor_parts.get("genital"))
                        } else if is_head_part
                            && !matches!(
                                part_name.as_str(),
                                "eyes"
                                    | "lashes"
                                    | "brows"
                                    | "eyebrows"
                                    | "mouth"
                                    | "hair"
                                    | "facial_hair"
                                    | "head_mount"
                                    | "cap"
                                    | "hat"
                            )
                        {
                            ent.actor_parts.get("body")
                        } else {
                            None
                        }
                    });
                    let att_mesh_opt = session.assets.meshes.get(vpath);
                    let yaml_skin_override = ent
                        .body_mesh_skin_overrides
                        .get(part_name)
                        .copied()
                        .or_else(|| part_spec.and_then(|s| s.use_skin_pigment));
                    let gltf_skin_flag = att_mesh_opt.and_then(|m| m.use_skin_pigment);
                    let is_core_skin_slot =
                        matches!(part_name.as_str(), "body" | "head" | "ears")
                            || part_name.starts_with("seam_");
                    let uses_skin = yaml_skin_override
                        .or(gltf_skin_flag)
                        .unwrap_or(is_core_skin_slot);
                    let eff_spec = if uses_skin {
                        part_spec.or_else(|| ent.actor_parts.get("body"))
                    } else {
                        part_spec
                    };
                    let p_mat = eff_spec.map(|spec| {
                        oasis_sim::synthesize_part_material(
                            spec,
                            &session.world.elements,
                            ent.material.temperature_k,
                        )
                    });
                    let has_ex = eff_spec.is_some_and(|spec| {
                        spec.material_mg.contains_key("Ex") || spec.surface_coat_mg.contains_key("Ex")
                    });
                    let has_sulfur = eff_spec.is_some_and(|spec| {
                        spec.material_mg.contains_key("S") || spec.surface_coat_mg.contains_key("S")
                    });
                    let has_h2o = eff_spec.is_some_and(|spec| {
                        spec.material_mg.contains_key("H2O") || spec.surface_coat_mg.contains_key("H2O")
                    });
                    let part_skin_key = format!("{}::{}", ent.ref_id, part_name);
                    let has_part_maps = self.actor_skin_bgs.contains_key(&part_skin_key);
                    let is_wing_part = has_ex
                        || part_name == "wings"
                        || att_mesh_opt
                            .and_then(|m| m.physics_mode.as_deref())
                            == Some("wings");
                    let is_face_decal = has_part_maps
                        && matches!(part_name.as_str(), "eyes" | "brows" | "eyebrows" | "lashes" | "mouth");
                    let is_hair_part = (!has_h2o && has_sulfur && !uses_skin)
                        || matches!(part_name.as_str(), "hair" | "facial_hair")
                        || (matches!(part_name.as_str(), "brows" | "eyebrows") && !is_face_decal);
                    let is_eye_part = part_name == "eyes";
                    let is_lash_part = part_name == "lashes";
                    let (albedo, metallic, rough, subsurf, flux, thin_film, is_wing, mat_class, use_tex, p_glint, p_elem_ratios) =
                        if is_wing_part {
                            let m = p_mat.unwrap_or(ent.material);
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or(m.base_albedo_rgb),
                                m.metallic.max(0.18),
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(m.roughness.min(0.22)),
                                m.subsurface.max(0.32),
                                (m.exotic_flux.max(ent.material.exotic_flux) + wing_pulse * 0.75).min(1.35),
                                m.thin_film_iridescence.max(0.85),
                                1.0,
                                0.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                0.0,
                                [0.0, 0.0, 0.0, 0.0],
                            )
                        } else if is_eye_part {
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or([1.0, 1.0, 1.0]),
                                0.0,
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(0.05),
                                0.05,
                                if eff_spec.and_then(|p| p.emissive_map.as_ref()).is_some() { 0.32 } else { 0.0 },
                                0.0,
                                0.0,
                                0.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                0.0,
                                [0.0, 0.0, 0.0, 0.0],
                            )
                        } else if is_lash_part {
                            let m = p_mat.unwrap_or_default();
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or([0.015, 0.010, 0.008]),
                                0.0,
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(0.40),
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                0.0,
                                [m.organic_ratio, m.mineral_ratio, m.fiber_ratio, m.fluid_ratio],
                            )
                        } else if is_face_decal {
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or([1.0, 1.0, 1.0]),
                                0.0,
                                eff_spec
                                    .and_then(|p| p.finish_roughness)
                                    .unwrap_or(if part_name == "mouth" { 0.32 } else { 0.40 }),
                                if part_name == "mouth" { 0.25 } else { 0.05 },
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                1.0,
                                0.0,
                                [0.0, 0.0, 0.0, 0.0],
                            )
                        } else if is_hair_part {
                            let m = p_mat.unwrap_or(ent.material);
                            let gltf_rgb = att_mesh_opt
                                .and_then(|am| am.base_color_factor)
                                .map(|c| [c[0], c[1], c[2]])
                                .unwrap_or([0.18, 0.14, 0.11]);
                            let gltf_met = att_mesh_opt.and_then(|am| am.metallic_factor).unwrap_or(0.0);
                            let gltf_rgh = att_mesh_opt
                                .and_then(|am| am.roughness_factor)
                                .unwrap_or_else(|| m.roughness.clamp(0.28, 0.48));
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or(gltf_rgb),
                                gltf_met,
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(gltf_rgh),
                                m.subsurface.max(0.22),
                                0.0,
                                0.0,
                                0.0,
                                2.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                0.0,
                                [0.0, 0.0, m.fiber_ratio, 0.0],
                            )
                        } else if part_name == "mouth" {
                            let m = p_mat.unwrap_or(ent.material);
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or([0.44, 0.16, 0.16]),
                                0.0,
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(0.32),
                                0.45,
                                0.0,
                                0.0,
                                0.0,
                                1.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                0.0,
                                [m.organic_ratio.max(0.8), 0.0, 0.0, 0.0],
                            )
                        } else if uses_skin {
                            let m = p_mat.unwrap_or(ent.material);
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or([0.95, 0.84, 0.80]),
                                m.metallic,
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(m.roughness.clamp(0.32, 0.52)),
                                m.subsurface.max(0.58),
                                0.0,
                                0.0,
                                0.0,
                                1.0,
                                if has_part_maps || ent.skin_albedo_path.is_some() { 1.0 } else { 0.0 },
                                m.glint_density,
                                [m.organic_ratio, m.mineral_ratio, m.fiber_ratio, m.fluid_ratio],
                            )
                        } else if let Some(m) = p_mat {
                            (
                                eff_spec.and_then(|p| p.pigment_rgb).unwrap_or(m.base_albedo_rgb),
                                m.metallic,
                                eff_spec.and_then(|p| p.finish_roughness).unwrap_or(m.roughness),
                                m.subsurface,
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                m.glint_density,
                                [m.organic_ratio, m.mineral_ratio, m.fiber_ratio, m.fluid_ratio],
                            )
                        } else {
                            let gltf_rgb = att_mesh_opt
                                .and_then(|m| m.base_color_factor)
                                .map(|c| [c[0], c[1], c[2]])
                                .unwrap_or([0.85, 0.85, 0.85]);
                            (
                                gltf_rgb,
                                att_mesh_opt.and_then(|m| m.metallic_factor).unwrap_or(0.0),
                                att_mesh_opt.and_then(|m| m.roughness_factor).unwrap_or(0.5),
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                                if has_part_maps { 1.0 } else { 0.0 },
                                0.0,
                                [0.0, 0.0, 0.0, 0.0],
                            )
                        };

                    let mut draw_model = model;
                    let mut draw_pal_off = palette_offset;
                    let is_socket_att = att_mesh_opt.is_some_and(|m| m.attach_socket.is_some());
                    let is_hair_shader_jiggle = is_socket_att
                        && !used_dynamic_body_cloth
                        && att_mesh_opt.and_then(|m| m.physics_mode.as_deref()) == Some("shader_jiggle")
                        && att_mesh_opt.is_none_or(|m| m.local_skeleton.is_none())
                        && palette_offset >= 0.0;
                    if used_dynamic_body_cloth {
                        // Per-vertex XPBD cloth outputs vertices in actor-local space with actor transform via `model` only
                        draw_pal_off = -1.0;
                    } else if let Some(sock) = att_mesh_opt.and_then(|m| m.attach_socket.as_deref()) {
                        let att_state = actor_phys_opt.and_then(|a| a.attachment_states.get(part_name.as_str()));
                        let mount_m = att_state
                            .map(|s| s.mount_actor_mat)
                            .or_else(|| session.assets.skeleton.rest_socket_world_matrix(sock))
                            .unwrap_or_else(oasis_core::skeleton::mat4_identity);
                        draw_model = mat4_mul(&model, &mount_m);
                        if is_hair_shader_jiggle {
                            draw_pal_off = -(palette_offset + 2.0);
                        } else if let Some(s) = att_state.filter(|s| !s.palette.is_empty()) {
                            if palette_cursor + s.palette.len() <= max_palette_mats {
                                draw_pal_off = palette_cursor as f32;
                                for m in &s.palette {
                                    palette_floats.extend_from_slice(m);
                                }
                                palette_cursor += s.palette.len();
                            } else {
                                draw_pal_off = -1.0;
                            }
                        } else {
                            draw_pal_off = -1.0;
                        }
                    }
                    let actor_body_jiggle_allowed = !ent.equipped_apparel.values().any(|s| {
                        matches!(
                            s.slot.as_str(),
                            "upper_body" | "lower_body" | "outfit" | "swimwear" | "torso" | "waist_wrap"
                        ) && (s.jiggle_enabled == Some(false)
                            || s.cloth_sim.as_ref().is_some_and(|c| c.enabled))
                    });
                    let rough_floor_packed = if (!is_socket_att && part_name == "body" && actor_body_jiggle_allowed) || is_hair_shader_jiggle {
                        -0.24
                    } else {
                        0.24
                    };

                    let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                    inst_floats.extend_from_slice(&draw_model);
                    inst_floats.extend_from_slice(&[albedo[0], albedo[1], albedo[2], metallic]);
                    inst_floats.extend_from_slice(&[rough, subsurf, ent.material.temperature_k, flux]);
                    inst_floats.extend_from_slice(&[
                        ent.material.oxidation_ratio,
                        ent.material.wetness_ratio,
                        ent.material.oil_coat_ratio,
                        ent.material.char_ratio,
                    ]);
                    inst_floats.extend_from_slice(&[thin_film, p_glint, 0.0, is_wing]);
                    inst_floats.extend_from_slice(&[mat_class, draw_pal_off, use_tex, rough_floor_packed]);
                    inst_floats.extend_from_slice(&p_elem_ratios);
                    let has_entity_maps = ent.skin_albedo_path.is_some()
                        || ent.skin_normal_path.is_some()
                        || ent.skin_sss_path.is_some()
                        || ent.diffuse_map.is_some()
                        || ent.normal_map.is_some()
                        || ent.pbr_map.is_some()
                        || ent.emissive_map.is_some();
                    let resolved_skin_ref = if has_part_maps {
                        Some(part_skin_key)
                    } else if uses_skin && has_entity_maps {
                        Some(ent.ref_id.clone())
                    } else {
                        None
                    };
                    draws.push(DrawItem {
                        mesh_key: Some(key),
                        inst_idx: idx,
                        skin_ref_id: resolved_skin_ref,
                        ref_id: Some(ent.ref_id.clone()),
                        pass_kind: if is_wing_part {
                            DrawPass::Transparent
                        } else if is_face_decal {
                            DrawPass::Cutout
                        } else {
                            DrawPass::Opaque
                        },
                        shadow_only: hide_player_head && is_head_part,
                        world_pos: ent.position,
                        bound_radius: 1.8 * ent.scale,
                    });
                }
                for slot in ent.equipped_apparel.values() {
                    let mut used_dynamic_cloth = false;
                    let resolved_apparel_key = if slot.cloth_sim.as_ref().is_some_and(|c| c.enabled) {
                        if let Some(surface) = cloth_actor_surfaces.and_then(|m| m.get(&slot.slot)) {
                            use std::fmt::Write;
                            self.frame_cloth_key_buf.clear();
                            let _ = write!(&mut self.frame_cloth_key_buf, "cloth::{}::{}", ent.ref_id, slot.slot);
                            let vbytes = to_bytes(&surface.cpu_vertices);
                            let idx_len = surface.indices.len() as u32;
                            let vlen = vbytes.len() as u64;
                            let hit = if let Some(gm) = self.dynamic_cloth_meshes.get_mut(&self.frame_cloth_key_buf) {
                                if !needs_cloth_buffer_realloc(gm.mesh.index_count, gm.mesh.vbuf.size(), idx_len, vlen) {
                                    self.queue.write_buffer(&gm.mesh.vbuf, 0, vbytes);
                                    gm.last_used_frame = cur_frame;
                                    true
                                } else {
                                    false
                                }
                            } else {
                                false
                            };
                            if !hit {
                                if let Some(old_gm) = self.dynamic_cloth_meshes.remove(&self.frame_cloth_key_buf) {
                                    old_gm.mesh.vbuf.destroy();
                                    old_gm.mesh.ibuf.destroy();
                                }
                                let vbuf = self.device.create_buffer_init(
                                    &wgpu::util::BufferInitDescriptor {
                                        label: Some(&self.frame_cloth_key_buf),
                                        contents: vbytes,
                                        usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
                                    },
                                );
                                let ibuf = self.device.create_buffer_init(
                                    &wgpu::util::BufferInitDescriptor {
                                        label: Some(&self.frame_cloth_key_buf),
                                        contents: to_bytes(&surface.indices),
                                        usage: wgpu::BufferUsages::INDEX,
                                    },
                                );
                                self.dynamic_cloth_meshes.insert(
                                    self.frame_cloth_key_buf.clone(),
                                    DynamicClothBuf {
                                        mesh: GpuMeshBuf {
                                            vbuf,
                                            ibuf,
                                            index_count: idx_len,
                                        },
                                        last_used_frame: cur_frame,
                                    },
                                );
                                self.dynamic_cloth_alloc_count = self.dynamic_cloth_alloc_count.wrapping_add(1);
                            }
                            used_dynamic_cloth = true;
                            Some(self.frame_cloth_key_buf.clone())
                        } else {
                            None
                        }
                    } else if !ent.body_morphs.is_empty()
                        && session
                            .assets
                            .meshes
                            .get(&slot.mesh_path)
                            .is_some_and(|m| !m.morph_targets.is_empty())
                    {
                        let morphed_key = morph_cache_key(&ent.ref_id, &slot.mesh_path, &ent.body_morphs);
                        if !self.static_meshes.contains_key(&morphed_key) {
                            if let Some(mesh) = session.assets.meshes.get(&slot.mesh_path) {
                                let prefix = format!("{}::{}::m", ent.ref_id, slot.mesh_path);
                                self.evict_static_meshes_with_prefix(&prefix);
                                let morphed = mesh.evaluate_morph_weights(&ent.body_morphs);
                                let vbuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                                    label: Some(&morphed_key),
                                    contents: to_bytes(&morphed),
                                    usage: wgpu::BufferUsages::VERTEX,
                                });
                                let ibuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                                    label: Some(&morphed_key),
                                    contents: to_bytes(&mesh.indices),
                                    usage: wgpu::BufferUsages::INDEX,
                                });
                                self.static_meshes.insert(
                                    morphed_key.clone(),
                                    GpuMeshBuf {
                                        vbuf,
                                        ibuf,
                                        index_count: mesh.indices.len() as u32,
                                    },
                                );
                            }
                        }
                        self.static_meshes.contains_key(&morphed_key).then_some(morphed_key)
                    } else if self.static_meshes.contains_key(&slot.mesh_path) {
                        Some(slot.mesh_path.clone())
                    } else if let Some(mesh) = session.assets.meshes.get(&slot.mesh_path) {
                        let vbuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some(&slot.mesh_path),
                            contents: to_bytes(&mesh.vertices),
                            usage: wgpu::BufferUsages::VERTEX,
                        });
                        let ibuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some(&slot.mesh_path),
                            contents: to_bytes(&mesh.indices),
                            usage: wgpu::BufferUsages::INDEX,
                        });
                        self.static_meshes.insert(
                            slot.mesh_path.clone(),
                            GpuMeshBuf {
                                vbuf,
                                ibuf,
                                index_count: mesh.indices.len() as u32,
                            },
                        );
                        Some(slot.mesh_path.clone())
                    } else {
                        None
                    };
                    if let Some(apparel_key) = resolved_apparel_key {
                        let skin_ref = slot
                            .diffuse_map
                            .as_ref()
                            .filter(|dmap| self.actor_skin_bgs.contains_key(*dmap))
                            .cloned();
                        let use_tex = if skin_ref.is_some() { 1.0 } else { 0.0 };
                        let att_mesh_opt = session.assets.meshes.get(&slot.mesh_path);
                        let mut apparel_model = model;
                        let mut apparel_palette_offset = if used_dynamic_cloth { -1.0 } else { palette_offset };
                        let mut is_socket_apparel = false;
                        if !used_dynamic_cloth {
                            if let Some(sock) = att_mesh_opt.and_then(|m| m.attach_socket.as_deref()) {
                                is_socket_apparel = true;
                                let att_state = actor_phys_opt.and_then(|a| a.attachment_states.get(slot.slot.as_str()));
                                let mount_m = att_state
                                    .map(|s| s.mount_actor_mat)
                                    .or_else(|| session.assets.skeleton.rest_socket_world_matrix(sock))
                                    .unwrap_or_else(oasis_core::skeleton::mat4_identity);
                                apparel_model = mat4_mul(&model, &mount_m);
                                if let Some(s) = att_state.filter(|s| !s.palette.is_empty()) {
                                    if palette_cursor + s.palette.len() <= max_palette_mats {
                                        apparel_palette_offset = palette_cursor as f32;
                                        for m in &s.palette {
                                            palette_floats.extend_from_slice(m);
                                        }
                                        palette_cursor += s.palette.len();
                                    } else {
                                        apparel_palette_offset = -1.0;
                                    }
                                } else {
                                    apparel_palette_offset = -1.0;
                                }
                            }
                        }
                        let is_head_apparel = matches!(
                            slot.slot.as_str(),
                            "head" | "hat" | "cap" | "helmet" | "hood"
                        );
                        let actor_body_jiggle_allowed = !ent.equipped_apparel.values().any(|s| {
                            matches!(
                                s.slot.as_str(),
                                "upper_body" | "lower_body" | "outfit" | "swimwear" | "torso" | "waist_wrap"
                            ) && (s.jiggle_enabled == Some(false)
                                || s.cloth_sim.as_ref().is_some_and(|c| c.enabled))
                        });
                        let enable_jiggle = actor_body_jiggle_allowed
                            && slot.jiggle_enabled != Some(false)
                            && !used_dynamic_cloth
                            && !is_socket_apparel
                            && matches!(
                                slot.slot.as_str(),
                                "upper_body" | "lower_body" | "outfit" | "swimwear" | "torso" | "waist_wrap"
                            );
                        let rough_floor_packed = if enable_jiggle { -0.20 } else { 0.20 };
                        let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                        inst_floats.extend_from_slice(&apparel_model);
                        inst_floats.extend_from_slice(&[
                            slot.pigment_rgb[0],
                            slot.pigment_rgb[1],
                            slot.pigment_rgb[2],
                            slot.metallic,
                        ]);
                        inst_floats.extend_from_slice(&[
                            slot.finish_roughness,
                            0.15,
                            ent.material.temperature_k,
                            slot.emissive,
                        ]);
                        inst_floats.extend_from_slice(&[0.0, ent.material.wetness_ratio, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[slot.thin_film, 0.15, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.0, apparel_palette_offset, use_tex, rough_floor_packed]);
                        inst_floats.extend_from_slice(&[0.0, 0.0, 1.0, 0.0]);
                        let has_skin_tex = skin_ref.is_some();
                        draws.push(DrawItem {
                            mesh_key: Some(apparel_key),
                            inst_idx: idx,
                            skin_ref_id: skin_ref,
                            ref_id: Some(ent.ref_id.clone()),
                            pass_kind: if has_skin_tex {
                                DrawPass::Cutout
                            } else {
                                DrawPass::Opaque
                            },
                            shadow_only: hide_player_head && is_head_apparel,
                            world_pos: ent.position,
                            bound_radius: 1.8 * vis_s,
                        });
                    }
                }
                if is_player {
                    for ed in &session.actor_equipped_draws {
                        let wpath = ed.mesh_path.as_str();
                        if !self.static_meshes.contains_key(wpath) {
                            if let Some(mesh) = session.assets.meshes.get(wpath) {
                                let vbuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                                    label: Some(wpath),
                                    contents: to_bytes(&mesh.vertices),
                                    usage: wgpu::BufferUsages::VERTEX,
                                });
                                let ibuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                                    label: Some(wpath),
                                    contents: to_bytes(&mesh.indices),
                                    usage: wgpu::BufferUsages::INDEX,
                                });
                                self.static_meshes.insert(
                                    wpath.to_string(),
                                    GpuMeshBuf {
                                        vbuf,
                                        ibuf,
                                        index_count: mesh.indices.len() as u32,
                                    },
                                );
                            }
                        }
                        if self.static_meshes.contains_key(wpath) {
                            let weapon_ent = session.world.entities.iter().find(|e| e.ref_id == ed.ref_id);
                            let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                            inst_floats.extend_from_slice(&ed.world_mat);
                            if let Some(we) = weapon_ent {
                                let mat = &we.material;
                                let has_custom_maps = we.diffuse_map.is_some()
                                    || we.normal_map.is_some()
                                    || we.pbr_map.is_some()
                                    || we.emissive_map.is_some();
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
                                    mesh_key: Some(wpath.to_string()),
                                    inst_idx: idx,
                                    skin_ref_id: if has_custom_maps {
                                        if self.actor_skin_bgs.contains_key(&we.ref_id) {
                                            Some(we.ref_id.clone())
                                        } else {
                                            we.diffuse_map.clone()
                                        }
                                    } else {
                                        None
                                    },
                                    ref_id: Some(format!("equipped_{}", ed.ref_id)),
                                    pass_kind: DrawPass::Opaque,
                                    shadow_only: false,
                                    world_pos: ent.position,
                                    bound_radius: 1.8 * ent.scale,
                                });
                            } else {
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
                                    pass_kind: DrawPass::Opaque,
                                    shadow_only: false,
                                    world_pos: ent.position,
                                    bound_radius: 1.8 * ent.scale,
                                });
                            }
                        }
                    }
                    for (oi, orb) in session.actor_spell_orbs.iter().enumerate() {
                        let phase = session.time_s * 3.4 + (oi as f32) * 1.57;
                        let s = (0.14 + 0.018 * phase.sin()) * (1.0 + 0.45 * orb.pulse);
                        let rq = oasis_core::skeleton::quat_from_euler_xyz_deg([
                            25.0 * phase.cos(),
                            session.time_s * 140.0,
                            20.0 * phase.sin(),
                        ]);
                        let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                        let m = mat4_model_quat(orb.pos, rq, [s, s, s]);
                        inst_floats.extend_from_slice(&m);
                        inst_floats.extend_from_slice(&[0.42, 0.88, 1.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.14, 0.35, 620.0, 3.1 + 1.8 * orb.pulse]);
                        inst_floats.extend_from_slice(&[0.0, 0.0, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.65, 0.3, 0.0, 0.0]);
                        inst_floats.extend_from_slice(&[0.0, -1.0, 0.0, 0.04]);
                        inst_floats.extend_from_slice(&[0.0, 0.0, 0.0, 1.0]);
                        draws.push(DrawItem {
                            mesh_key: Some("__spell_force_pulse_orb".to_string()),
                            inst_idx: idx,
                            skin_ref_id: None,
                            ref_id: Some(format!("equipped_spell_{:?}", orb.hand)),
                            pass_kind: DrawPass::Transparent,
                            shadow_only: false,
                            world_pos: orb.pos,
                            bound_radius: 0.5,
                        });
                    }
                }
                continue;
            }

            if session.hands.is_weapon_drawn(&ent.ref_id) {
                continue;
            }
            if session.picked_up_items.contains(&ent.ref_id)
                || session.hidden_objects.contains(&ent.ref_id)
                || (ent.ref_id == "silk_wrap_01" && session.player_wearing_wrap)
            {
                continue;
            }

            if let Some(mpath) = &ent.mesh_path {
                if !self.static_meshes.contains_key(mpath) {
                    if let Some(mesh) = session.assets.meshes.get(mpath) {
                        let vbuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some(mpath),
                            contents: to_bytes(&mesh.vertices),
                            usage: wgpu::BufferUsages::VERTEX,
                        });
                        let ibuf = self.device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some(mpath),
                            contents: to_bytes(&mesh.indices),
                            usage: wgpu::BufferUsages::INDEX,
                        });
                        self.static_meshes.insert(
                            mpath.clone(),
                            GpuMeshBuf {
                                vbuf,
                                ibuf,
                                index_count: mesh.indices.len() as u32,
                            },
                        );
                    }
                }
                if self.static_meshes.contains_key(mpath) {
                    let idx = (inst_floats.len() / INSTANCE_FLOATS) as u32;
                    let mut draw_pos = ent.position;
                    if ent.base_editor_id == "sanctuary:object_stone_door" && ent.state_open {
                        draw_pos[1] += 2.75 * ent.scale;
                    }
                    let m = mat4_model_quat(draw_pos, ent.rotation_quat, [ent.scale, ent.scale, ent.scale]);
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
                            if self.actor_skin_bgs.contains_key(&ent.ref_id) {
                                Some(ent.ref_id.clone())
                            } else {
                                ent.diffuse_map.clone()
                            }
                        } else {
                            None
                        },
                        ref_id: Some(ent.ref_id.clone()),
                        pass_kind: DrawPass::Opaque,
                        shadow_only: false,
                        world_pos: draw_pos,
                        bound_radius: ent.dimensions_m[0].max(ent.dimensions_m[1]).max(ent.dimensions_m[2]) * 0.75 * ent.scale,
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
                    pass_kind: DrawPass::Transparent,
                    shadow_only: false,
                    world_pos: pos,
                    bound_radius: 0.5,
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
                    pass_kind: DrawPass::Opaque,
                    shadow_only: false,
                    world_pos: p,
                    bound_radius: 0.5,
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

        if self.dynamic_cloth_meshes.values().any(|gm| gm.last_used_frame != cur_frame) {
            let stale_cloth: Vec<String> = self
                .dynamic_cloth_meshes
                .iter()
                .filter_map(|(k, gm)| (gm.last_used_frame != cur_frame).then(|| k.clone()))
                .collect();
            for key in stale_cloth {
                if let Some(gm) = self.dynamic_cloth_meshes.remove(&key) {
                    gm.mesh.vbuf.destroy();
                    gm.mesh.ibuf.destroy();
                }
            }
        }

        let max_inst_floats = MAX_INSTANCES * INSTANCE_FLOATS;
        if inst_floats.len() > max_inst_floats {
            inst_floats.truncate(max_inst_floats);
            draws.retain(|d| (d.inst_idx as usize) < MAX_INSTANCES);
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
        self.frame_inst_floats = inst_floats;
        self.frame_palette_floats = palette_floats;
        self.frame_capsule_floats = capsule_floats;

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

        let base_top = read_vec3("interior_top_lux", [0.022, 0.026, 0.044]);
        let base_bot = read_vec3("interior_bottom_lux", [0.010, 0.014, 0.024]);
        let accent = read_vec3("accent_rgb", [0.66, 0.33, 0.97]);
        let base_exp = read_f32("exposure", 1.0);
        let clock = oasis_core::records::evaluate_clock_lighting(
            session.time_of_day_h,
            base_top,
            base_bot,
            base_exp,
        );
        let top_lux = clock.ambient_top;
        let bot_lux = clock.ambient_bottom;
        let exposure = clock.exposure;
        let bloom_intensity = read_f32("bloom_intensity", 0.42);
        let bloom_threshold = read_f32("bloom_threshold", 0.95);
        let fog_density = read_f32("fog_density", 0.014);
        let contrast = read_f32("contrast", 1.06);

        let toon_feat = session
            .world
            .shader_features
            .iter()
            .find(|sf| sf.feature == "StylizedToon" && sf.enabled);
        let stylized_toon_on = if toon_feat.is_some() { 1.0 } else { 0.0 };
        let rim_strength = toon_feat
            .and_then(|sf| sf.settings.get("rim_strength"))
            .and_then(|v| v.as_f64())
            .map(|x| x as f32)
            .unwrap_or(0.42);
        let water_caustic_strength = toon_feat
            .and_then(|sf| sf.settings.get("water_caustic_strength"))
            .and_then(|v| v.as_f64())
            .map(|x| x as f32)
            .unwrap_or(0.85);
        let (pool_surface_y, pool_bounds_xz) = if let Some(wp) = &session.world.cell.water_pool {
            (
                wp.center[1] + wp.size[1] * 0.5 + 0.02,
                [
                    wp.center[0] - wp.size[0] * 0.5,
                    wp.center[2] - wp.size[2] * 0.5,
                    wp.center[0] + wp.size[0] * 0.5,
                    wp.center[2] + wp.size[2] * 0.5,
                ],
            )
        } else {
            (-9999.0, [0.0; 4])
        };

        let mut u_buf = [0.0f32; 48];
        u_buf[0..16].copy_from_slice(&vp);
        u_buf[16..20].copy_from_slice(&[eye[0], eye[1], eye[2], session.time_s]);
        u_buf[20..24].copy_from_slice(&[top_lux[0], top_lux[1], top_lux[2], exposure]);
        u_buf[24..28].copy_from_slice(&[bot_lux[0], bot_lux[1], bot_lux[2], light_count as f32]);
        u_buf[28..32].copy_from_slice(&[accent[0], accent[1], accent[2], 0.0]);
        u_buf[32..36].copy_from_slice(&[0.65, 1.0, 1.0, capsule_count]);
        u_buf[36..40].copy_from_slice(&[
            top_lux[0] * 0.52 + bot_lux[0] * 0.14,
            top_lux[1] * 0.55 + bot_lux[1] * 0.14,
            top_lux[2] * 0.58 + bot_lux[2] * 0.14,
            fog_density,
        ]);
        u_buf[40..44].copy_from_slice(&[
            stylized_toon_on,
            pool_surface_y,
            rim_strength,
            water_caustic_strength,
        ]);
        u_buf[44..48].copy_from_slice(&pool_bounds_xz);
        self.queue.write_buffer(&self.uniform_buf, 0, to_bytes(&u_buf));

        let post_u = [
            exposure,
            bloom_intensity,
            bloom_threshold,
            if self.config.format.is_srgb() { 1.0 } else { 0.0 },
            contrast,
            0.10,
            0.0,
            0.0,
        ];
        self.queue.write_buffer(&self.post_uniform_buf, 0, to_bytes(&post_u));

        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("oasis_frame_enc"),
            });

        // 1. Single-pass Shadow Atlas pass with per-light radius + face-hemisphere culling
        if !shadow_casters.is_empty() {
            let needed = shadow_casters.len() * 256;
            let mut shadow_staging = std::mem::take(&mut self.frame_shadow_staging);
            shadow_staging.clear();
            shadow_staging.resize(needed, 0u8);
            for caster in &shadow_casters {
                let off = caster.tile * 256;
                shadow_staging[off..off + 64].copy_from_slice(to_bytes(&caster.lvp));
            }
            self.queue
                .write_buffer(&self.shadow_uniform_buf, 0, &shadow_staging);
            self.frame_shadow_staging = shadow_staging;
            let mut spass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("oasis_shadow_atlas_pass"),
                color_attachments: &[],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.shadow_atlas_view,
                    depth_ops: Some(wgpu::Operations {
                        load: wgpu::LoadOp::Clear(1.0),
                        store: wgpu::StoreOp::Store,
                    }),
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
            });
            spass.set_pipeline(&self.shadow_pipeline);
            for caster in &shadow_casters {
                let dyn_offset = (caster.tile * 256) as u32;
                let tx = ((caster.tile as u32 % SHADOW_ATLAS_COLUMNS) * SHADOW_TILE_SIZE) as f32;
                let ty = ((caster.tile as u32 / SHADOW_ATLAS_COLUMNS) * SHADOW_TILE_SIZE) as f32;
                spass.set_viewport(tx, ty, SHADOW_TILE_SIZE as f32, SHADOW_TILE_SIZE as f32, 0.0, 1.0);
                spass.set_scissor_rect(
                    tx as u32,
                    ty as u32,
                    SHADOW_TILE_SIZE,
                    SHADOW_TILE_SIZE,
                );
                spass.set_bind_group(0, &self.shadow_bg, &[dyn_offset]);
                for d in &draws {
                    if d.pass_kind != DrawPass::Opaque {
                        continue;
                    }
                    if caster.source_ref_id.is_some() && d.ref_id == caster.source_ref_id {
                        continue;
                    }
                    let dx = d.world_pos[0] - caster.light_pos[0];
                    let dy = d.world_pos[1] - caster.light_pos[1];
                    let dz = d.world_pos[2] - caster.light_pos[2];
                    let max_r = caster.light_radius + d.bound_radius;
                    if dx * dx + dy * dy + dz * dz > max_r * max_r {
                        continue;
                    }
                    if dx * caster.face_dir[0] + dy * caster.face_dir[1] + dz * caster.face_dir[2] + d.bound_radius < 0.0 {
                        continue;
                    }
                    if let Some(k) = &d.mesh_key {
                        if let Some(gm) = self.static_meshes.get(k).or_else(|| self.dynamic_cloth_meshes.get(k).map(|dc| &dc.mesh)) {
                            spass.set_vertex_buffer(0, gm.vbuf.slice(..));
                            spass.set_index_buffer(gm.ibuf.slice(..), wgpu::IndexFormat::Uint32);
                            spass.draw_indexed(0..gm.index_count, 0, d.inst_idx..(d.inst_idx + 1));
                        }
                    }
                }
            }
        }

        // 2. HDR Reverse-Z Scene pass (opaque -> face-card cutout -> back-to-front transparent)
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
            let emit_draw = |pass: &mut wgpu::RenderPass<'_>, d: &DrawItem| {
                let skin_bg = d
                    .skin_ref_id
                    .as_ref()
                    .and_then(|id| self.actor_skin_bgs.get(id))
                    .unwrap_or(&self.default_skin_bg);
                pass.set_bind_group(1, skin_bg, &[]);
                if let Some(k) = &d.mesh_key {
                    if let Some(gm) = self.static_meshes.get(k).or_else(|| self.dynamic_cloth_meshes.get(k).map(|dc| &dc.mesh)) {
                        pass.set_vertex_buffer(0, gm.vbuf.slice(..));
                        pass.set_index_buffer(gm.ibuf.slice(..), wgpu::IndexFormat::Uint32);
                        pass.draw_indexed(0..gm.index_count, 0, d.inst_idx..(d.inst_idx + 1));
                    }
                } else {
                    pass.set_vertex_buffer(0, self.unit_box.vbuf.slice(..));
                    pass.set_index_buffer(self.unit_box.ibuf.slice(..), wgpu::IndexFormat::Uint32);
                    pass.draw_indexed(0..self.unit_box.index_count, 0, d.inst_idx..(d.inst_idx + 1));
                }
            };

            pass.set_pipeline(&self.scene_pipeline);
            for d in &draws {
                if !d.shadow_only && d.pass_kind == DrawPass::Opaque {
                    emit_draw(&mut pass, d);
                }
            }

            pass.set_pipeline(&self.cutout_pipeline);
            for d in &draws {
                if !d.shadow_only && d.pass_kind == DrawPass::Cutout {
                    emit_draw(&mut pass, d);
                }
            }

            let mut trans_indices: Vec<usize> = draws
                .iter()
                .enumerate()
                .filter_map(|(i, d)| (!d.shadow_only && d.pass_kind == DrawPass::Transparent).then_some(i))
                .collect();
            trans_indices.sort_by(|&a, &b| {
                let dist2 = |idx: usize| {
                    let p = draws[idx].world_pos;
                    let dx = p[0] - eye[0];
                    let dy = p[1] - eye[1];
                    let dz = p[2] - eye[2];
                    dx * dx + dy * dy + dz * dz
                };
                dist2(b).total_cmp(&dist2(a))
            });
            pass.set_pipeline(&self.transparent_pipeline);
            for idx in trans_indices {
                emit_draw(&mut pass, &draws[idx]);
            }
            if !particle_instance_data.is_empty() {
                pass.set_bind_group(0, &self.particle_bg, &[]);
                pass.set_pipeline(&self.particle_pipeline);
                pass.set_vertex_buffer(0, self.particle_quad_buf.slice(..));
                pass.set_vertex_buffer(1, self.particle_instance_buf.slice(..));
                pass.draw(0..6, 0..particle_instance_data.len() as u32);
            }
            pass.set_bind_group(0, &self.scene_bg, &[]);
        }
        self.frame_particle_instances = particle_instance_data;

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
        let mut hud_verts = std::mem::take(&mut self.frame_hud_verts);
        hud_verts.clear();
        hud_verts.extend(build_hud_vertices(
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
        ));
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
        self.frame_hud_verts = hud_verts;

        let sub_idx = self.queue.submit(std::iter::once(encoder.finish()));
        self.window.pre_present_notify();
        output.present();
        let _ = self.device.poll(wgpu::Maintain::Poll);
        self.prev_submission = Some(sub_idx);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::{horizontal_fov_to_vertical_rad, needs_cloth_buffer_realloc};

    #[test]
    fn horizontal_fov_converts_cleanly_to_vertical_fov() {
        let fovy_16_9 = horizontal_fov_to_vertical_rad(80.0, 16.0 / 9.0).to_degrees();
        assert!((fovy_16_9 - 50.534).abs() < 0.1, "got {fovy_16_9}");
        let fovy_square = horizontal_fov_to_vertical_rad(80.0, 1.0).to_degrees();
        assert!((fovy_square - 80.0).abs() < 0.01, "got {fovy_square}");
    }

    #[test]
    fn dynamic_cloth_steady_state_never_reallocates() {
        assert!(!needs_cloth_buffer_realloc(3360, 1224 * 64, 3360, 1224 * 64));
        assert!(needs_cloth_buffer_realloc(3360, 1224 * 64, 3400, 1224 * 64));
        assert!(needs_cloth_buffer_realloc(3360, 1224 * 64, 3360, 1240 * 64));
    }
}
