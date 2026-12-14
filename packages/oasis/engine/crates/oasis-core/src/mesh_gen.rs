use crate::glb_mesh::{GlbMesh, GlbMeshPart, GlbVertex};
use crate::skeleton::CompiledSkeleton;
use crate::texture_gen::ensure_default_skin_textures;
use std::f32::consts::TAU;
use std::fs;
use std::path::Path;

struct GlbBuilder {
    vertices: Vec<GlbVertex>,
    indices: Vec<u32>,
    /// Named material parts as `(name, index_start, index_count)`.
    parts: Vec<(String, u32, u32)>,
    current_joint: u16,
}

impl GlbBuilder {
    fn new() -> Self {
        Self {
            vertices: Vec::new(),
            indices: Vec::new(),
            parts: Vec::new(),
            current_joint: 0,
        }
    }

    fn set_joint(&mut self, joint: u16) {
        self.current_joint = joint;
    }

    fn push_v(&mut self, x: f32, y: f32, z: f32, u: f32, v: f32) -> u32 {
        self.push_v_skinned(x, y, z, u, v, [self.current_joint, 0, 0, 0], [1.0, 0.0, 0.0, 0.0])
    }

    fn push_v_skinned(
        &mut self,
        x: f32,
        y: f32,
        z: f32,
        u: f32,
        v: f32,
        joints: [u16; 4],
        weights: [f32; 4],
    ) -> u32 {
        let idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: [x, y, z],
            uv: [u, v],
            joints,
            weights,
            ..Default::default()
        });
        idx
    }

    fn push_tri(&mut self, a: u32, b: u32, c: u32) {
        self.indices.push(a);
        self.indices.push(b);
        self.indices.push(c);
    }

    /// Begin a named material part: all triangles pushed until `end_part` are
    /// recorded as one index range the renderer can shade separately.
    fn begin_part(&mut self, name: &str) {
        self.parts.push((name.to_string(), self.indices.len() as u32, 0));
    }

    fn end_part(&mut self) {
        if let Some(p) = self.parts.last_mut() {
            p.2 = self.indices.len() as u32 - p.1;
        }
    }

    fn push_quad(&mut self, a: u32, b: u32, c: u32, d: u32) {
        self.push_tri(a, b, c);
        self.push_tri(a, c, d);
    }

    /// Push a single-sided quad oriented so its geometric normal points toward `room_ref`.
    /// This guarantees outer chamber walls and vaults render solid from inside while cutting away from outside.
    fn push_inward_quad(
        &mut self,
        a: [f32; 3],
        b: [f32; 3],
        c: [f32; 3],
        d: [f32; 3],
        room_ref: [f32; 3],
        uv_scale: f32,
    ) {
        let ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
        let ac = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
        let nx = ab[1] * ac[2] - ab[2] * ac[1];
        let ny = ab[2] * ac[0] - ab[0] * ac[2];
        let nz = ab[0] * ac[1] - ab[1] * ac[0];
        let cx = (a[0] + b[0] + c[0] + d[0]) * 0.25;
        let cy = (a[1] + b[1] + c[1] + d[1]) * 0.25;
        let cz = (a[2] + b[2] + c[2] + d[2]) * 0.25;
        let dot = nx * (room_ref[0] - cx) + ny * (room_ref[1] - cy) + nz * (room_ref[2] - cz);

        let len_ab = (ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2]).sqrt().max(0.01);
        let ad = [d[0] - a[0], d[1] - a[1], d[2] - a[2]];
        let len_ad = (ad[0] * ad[0] + ad[1] * ad[1] + ad[2] * ad[2]).sqrt().max(0.01);
        let u_max = len_ab * uv_scale;
        let v_max = len_ad * uv_scale;

        let va = self.push_v(a[0], a[1], a[2], 0.0, 0.0);
        let vb = self.push_v(b[0], b[1], b[2], u_max, 0.0);
        let vc = self.push_v(c[0], c[1], c[2], u_max, v_max);
        let vd = self.push_v(d[0], d[1], d[2], 0.0, v_max);
        if dot >= 0.0 {
            self.push_quad(va, vb, vc, vd);
        } else {
            self.push_quad(va, vd, vc, vb);
        }
    }

    fn add_swept_tube(&mut self, spine: &[[f32; 3]], radii: &[f32], sides: usize) {
        if spine.len() < 2 || spine.len() != radii.len() {
            return;
        }
        let mut ring_starts = Vec::with_capacity(spine.len());
        let denom = (spine.len() - 1).max(1) as f32;
        for (i, &p) in spine.iter().enumerate() {
            let prev = if i == 0 { spine[0] } else { spine[i - 1] };
            let next = if i + 1 == spine.len() { spine[i] } else { spine[i + 1] };
            let tx = next[0] - prev[0];
            let ty = next[1] - prev[1];
            let tz = next[2] - prev[2];
            let tlen = (tx * tx + ty * ty + tz * tz).sqrt().max(1e-5);
            let t = [tx / tlen, ty / tlen, tz / tlen];
            let up = if t[1].abs() > 0.92 { [1.0, 0.0, 0.0] } else { [0.0, 1.0, 0.0] };
            let rx_raw = [
                up[1] * t[2] - up[2] * t[1],
                up[2] * t[0] - up[0] * t[2],
                up[0] * t[1] - up[1] * t[0],
            ];
            let rlen = (rx_raw[0] * rx_raw[0] + rx_raw[1] * rx_raw[1] + rx_raw[2] * rx_raw[2]).sqrt().max(1e-5);
            let n_u = [rx_raw[0] / rlen, rx_raw[1] / rlen, rx_raw[2] / rlen];
            let n_v = [
                t[1] * n_u[2] - t[2] * n_u[1],
                t[2] * n_u[0] - t[0] * n_u[2],
                t[0] * n_u[1] - t[1] * n_u[0],
            ];
            let rad = radii[i];
            let start = self.vertices.len() as u32;
            ring_starts.push(start);
            let v_coord = i as f32 / denom;
            for s in 0..sides {
                let u_coord = s as f32 / sides as f32;
                let (sa, ca) = (u_coord * TAU).sin_cos();
                let x = p[0] + (n_u[0] * ca + n_v[0] * sa) * rad;
                let y = p[1] + (n_u[1] * ca + n_v[1] * sa) * rad;
                let z = p[2] + (n_u[2] * ca + n_v[2] * sa) * rad;
                self.push_v(x, y, z, u_coord, v_coord);
            }
        }
        for r in 0..(spine.len() - 1) {
            let a0 = ring_starts[r];
            let b0 = ring_starts[r + 1];
            for s in 0..sides {
                let ns = ((s + 1) % sides) as u32;
                let su = s as u32;
                self.push_quad(a0 + su, a0 + ns, b0 + ns, b0 + su);
            }
        }
        let c0 = self.push_v(spine[0][0], spine[0][1], spine[0][2], 0.5, 0.0);
        for s in 0..sides {
            let ns = ((s + 1) % sides) as u32;
            self.push_tri(c0, ring_starts[0] + ns, ring_starts[0] + s as u32);
        }
        let last = spine.len() - 1;
        let c1 = self.push_v(spine[last][0], spine[last][1], spine[last][2], 0.5, 1.0);
        for s in 0..sides {
            let ns = ((s + 1) % sides) as u32;
            self.push_tri(c1, ring_starts[last] + s as u32, ring_starts[last] + ns);
        }
    }

    fn add_lathe_rings(&mut self, rings: &[([f32; 3], f32, f32)], segs: usize) {
        let mut ring_starts = Vec::with_capacity(rings.len());
        let r_cnt = (rings.len().saturating_sub(1)).max(1) as f32;
        for (ri, &(center, rx, rz)) in rings.iter().enumerate() {
            let start = self.vertices.len() as u32;
            ring_starts.push(start);
            let v_coord = ri as f32 / r_cnt;
            for s in 0..segs {
                let u_coord = s as f32 / segs as f32;
                let a = u_coord * TAU;
                let (sa, ca) = a.sin_cos();
                self.push_v(center[0] + ca * rx, center[1], center[2] + sa * rz, u_coord, v_coord);
            }
        }
        for r in 0..(rings.len() - 1) {
            let a0 = ring_starts[r];
            let b0 = ring_starts[r + 1];
            for s in 0..segs {
                let ns = ((s + 1) % segs) as u32;
                let su = s as u32;
                self.push_quad(a0 + su, b0 + su, b0 + ns, a0 + ns);
            }
        }
        let bot_c = self.push_v(rings[0].0[0], rings[0].0[1], rings[0].0[2], 0.5, 0.0);
        for s in 0..segs {
            let ns = ((s + 1) % segs) as u32;
            self.push_tri(bot_c, ring_starts[0] + s as u32, ring_starts[0] + ns);
        }
        let last = rings.len() - 1;
        let top_c = self.push_v(rings[last].0[0], rings[last].0[1], rings[last].0[2], 0.5, 1.0);
        for s in 0..segs {
            let ns = ((s + 1) % segs) as u32;
            self.push_tri(top_c, ring_starts[last] + ns, ring_starts[last] + s as u32);
        }
    }

    fn add_box(&mut self, center: [f32; 3], size: [f32; 3]) {
        let [cx, cy, cz] = center;
        let [hx, hy, hz] = [size[0] * 0.5, size[1] * 0.5, size[2] * 0.5];
        let faces: [([f32; 3], [f32; 3], [f32; 3], [f32; 3]); 6] = [
            // +Z front
            ([cx - hx, cy - hy, cz + hz], [cx + hx, cy - hy, cz + hz], [cx + hx, cy + hy, cz + hz], [cx - hx, cy + hy, cz + hz]),
            // -Z back
            ([cx + hx, cy - hy, cz - hz], [cx - hx, cy - hy, cz - hz], [cx - hx, cy + hy, cz - hz], [cx + hx, cy + hy, cz - hz]),
            // +Y top
            ([cx - hx, cy + hy, cz + hz], [cx + hx, cy + hy, cz + hz], [cx + hx, cy + hy, cz - hz], [cx - hx, cy + hy, cz - hz]),
            // -Y bottom
            ([cx - hx, cy - hy, cz - hz], [cx + hx, cy - hy, cz - hz], [cx + hx, cy - hy, cz + hz], [cx - hx, cy - hy, cz + hz]),
            // +X right
            ([cx + hx, cy - hy, cz + hz], [cx + hx, cy - hy, cz - hz], [cx + hx, cy + hy, cz - hz], [cx + hx, cy + hy, cz + hz]),
            // -X left
            ([cx - hx, cy - hy, cz - hz], [cx - hx, cy - hy, cz + hz], [cx - hx, cy + hy, cz + hz], [cx - hx, cy + hy, cz - hz]),
        ];
        for (a, b, c, d) in faces {
            let va = self.push_v(a[0], a[1], a[2], 0.0, 0.0);
            let vb = self.push_v(b[0], b[1], b[2], 1.0, 0.0);
            let vc = self.push_v(c[0], c[1], c[2], 1.0, 1.0);
            let vd = self.push_v(d[0], d[1], d[2], 0.0, 1.0);
            self.push_quad(va, vb, vc, vd);
        }
    }

    fn add_tailored_cushion(&mut self, center: [f32; 3], half: [f32; 3], rot_x_rad: f32) {
        let n = 10usize;
        let (sr, cr) = rot_x_rad.sin_cos();
        let xform = |lx: f32, ly: f32, lz: f32| -> [f32; 3] {
            let ry = ly * cr - lz * sr;
            let rz = ly * sr + lz * cr;
            [center[0] + lx, center[1] + ry, center[2] + rz]
        };
        let mut top_grid = vec![vec![0u32; n + 1]; n + 1];
        let mut bot_grid = vec![vec![0u32; n + 1]; n + 1];
        for ix in 0..=n {
            let fx = (ix as f32 / n as f32) * 2.0 - 1.0;
            for iz in 0..=n {
                let fz = (iz as f32 / n as f32) * 2.0 - 1.0;
                let u = ix as f32 / n as f32;
                let v = iz as f32 / n as f32;
                // Smooth rounded-rectangle superellipse falloff so corners never pinch sharply
                let r_sup = (fx.abs().powf(3.2) + fz.abs().powf(3.2)).powf(1.0 / 3.2).min(1.0);
                let edge = (1.0 - r_sup * r_sup).max(0.0);
                let r2 = fx * fx + fz * fz;
                let tuft = 1.0 - 0.16 * (-r2 * 6.0).exp();
                let crown = half[1] * (0.28 + 0.72 * edge.powf(0.45) * tuft);
                let corner_round = 1.0 - 0.06 * (fx.abs() * fz.abs());
                let lx = fx * half[0] * corner_round;
                let lz = fz * half[2] * corner_round;
                let pt = xform(lx, crown, lz);
                let pb = xform(lx, -crown * 0.85, lz);
                top_grid[ix][iz] = self.push_v(pt[0], pt[1], pt[2], u, v);
                bot_grid[ix][iz] = self.push_v(pb[0], pb[1], pb[2], u, v);
            }
        }
        for ix in 0..n {
            for iz in 0..n {
                self.push_quad(top_grid[ix][iz], top_grid[ix][iz + 1], top_grid[ix + 1][iz + 1], top_grid[ix + 1][iz]);
                self.push_quad(bot_grid[ix][iz], bot_grid[ix + 1][iz], bot_grid[ix + 1][iz + 1], bot_grid[ix][iz + 1]);
            }
        }
        // Closed perimeter gusset stitching top & bottom seams
        for i in 0..n {
            // -Z edge (iz = 0, ix -> ix+1)
            self.push_quad(top_grid[i][0], top_grid[i + 1][0], bot_grid[i + 1][0], bot_grid[i][0]);
            // +Z edge (iz = n, ix+1 -> ix)
            self.push_quad(top_grid[i + 1][n], top_grid[i][n], bot_grid[i][n], bot_grid[i + 1][n]);
            // -X edge (ix = 0, iz+1 -> iz)
            self.push_quad(top_grid[0][i + 1], top_grid[0][i], bot_grid[0][i], bot_grid[0][i + 1]);
            // +X edge (ix = n, iz -> iz+1)
            self.push_quad(top_grid[n][i], top_grid[n][i + 1], bot_grid[n][i + 1], bot_grid[n][i]);
        }
    }

    fn add_ellipsoid(&mut self, center: [f32; 3], radii: [f32; 3], stacks: usize, slices: usize) {
        let mut rings = Vec::new();
        for i in 0..=stacks {
            let v = (i as f32 / stacks as f32) * std::f32::consts::PI;
            let sv = v.sin().max(0.02);
            let cv = -v.cos();
            rings.push((
                [center[0], center[1] + cv * radii[1], center[2]],
                radii[0] * sv,
                radii[2] * sv,
            ));
        }
        self.add_lathe_rings(&rings, slices);
    }

    fn build(self) -> GlbMesh {
        let mut mesh = GlbMesh {
            vertices: self.vertices,
            indices: self.indices,
            morph_targets: Vec::new(),
            parts: self
                .parts
                .into_iter()
                .map(|(name, index_start, index_count)| GlbMeshPart {
                    name,
                    index_start,
                    index_count,
                })
                .collect(),
        };
        mesh.compute_smooth_normals_and_tangents();
        mesh
    }
}

fn jidx(skel: Option<&CompiledSkeleton>, name: &str) -> u16 {
    skel.and_then(|s| s.bone_index(name)).unwrap_or(0) as u16
}

pub fn gen_chamber_floor_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    let room_ref = [0.0, 2.2, 0.0];

    // 1. Promenade deck & sunken pool basin (local y = 0.2 is world Y = 0.0)
    b.add_box([0.0, 0.0, -5.0], [14.0, 0.4, 4.0]);
    b.add_box([0.0, 0.0, 5.0], [14.0, 0.4, 4.0]);
    b.add_box([-5.0, 0.0, 0.0], [4.0, 0.4, 6.0]);
    b.add_box([5.0, 0.0, 0.0], [4.0, 0.4, 6.0]);
    b.add_box([0.0, -0.75, 0.0], [6.4, 0.3, 6.4]);
    // Pool basin inner walls
    b.push_inward_quad([-3.0, -0.6, -3.0], [3.0, -0.6, -3.0], [3.0, 0.2, -3.0], [-3.0, 0.2, -3.0], room_ref, 0.5);
    b.push_inward_quad([3.0, -0.6, 3.0], [-3.0, -0.6, 3.0], [-3.0, 0.2, 3.0], [3.0, 0.2, 3.0], room_ref, 0.5);
    b.push_inward_quad([-3.0, -0.6, 3.0], [-3.0, -0.6, -3.0], [-3.0, 0.2, -3.0], [-3.0, 0.2, 3.0], room_ref, 0.5);
    b.push_inward_quad([3.0, -0.6, -3.0], [3.0, -0.6, 3.0], [3.0, 0.2, 3.0], [3.0, 0.2, -3.0], room_ref, 0.5);

    // 2. Perimeter Arched Colonnade & Recessed Vaulted Alcoves (y = 0.2..4.6, world Y = 0.0..4.4)
    let y0 = 0.2f32;
    let y_spring = 3.2f32;
    let y_top = 4.6f32;
    let bays = [(-7.0f32, -2.4f32, false), (-2.4, 2.4, true), (2.4, 7.0, false)];

    let build_wall = |b: &mut GlbBuilder, wall_idx: usize| {
        // Map (u along wall, w inward normal offset) -> world [x, y, z]
        let to_world = |u: f32, y: f32, depth: f32| -> [f32; 3] {
            match wall_idx {
                0 => [u, y, -7.0 - depth], // North wall (-Z), depth > 0 recesses outward
                1 => [u, y, 7.0 + depth],  // South wall (+Z)
                2 => [-7.0 - depth, y, u], // West wall (-X)
                _ => [7.0 + depth, y, u],  // East wall (+X)
            }
        };
        let has_alcove = wall_idx != 1; // North, West, East have recessed vaulted alcoves

        // Pilasters separating the 3 bays
        for &px in &[-6.78f32, -2.4, 2.4, 6.78] {
            let p_w = if px.abs() > 6.0 { 0.44 } else { 0.48 };
            let c = to_world(px, (y0 + y_top) * 0.5, -0.22);
            let sz = if wall_idx < 2 { [p_w, y_top - y0, 0.44] } else { [0.44, y_top - y0, p_w] };
            b.add_box(c, sz);
            let cap_c = to_world(px, y_spring + 0.08, -0.26);
            let cap_sz = if wall_idx < 2 { [p_w + 0.14, 0.20, 0.52] } else { [0.52, 0.20, p_w + 0.14] };
            b.add_box(cap_c, cap_sz);
        }

        for &(u0, u1, is_center) in &bays {
            let bay_r = (u1 - u0) * 0.42;
            let uc = (u0 + u1) * 0.5;
            let arch_segs = 10usize;

            // Arched stone voussoir soffit + spandrel above each bay
            for s in 0..arch_segs {
                let a0 = (s as f32 / arch_segs as f32) * std::f32::consts::PI;
                let a1 = ((s + 1) as f32 / arch_segs as f32) * std::f32::consts::PI;
                let x0 = uc - bay_r * a0.cos();
                let ya0 = y_spring + bay_r * 0.55 * a0.sin();
                let x1 = uc - bay_r * a1.cos();
                let ya1 = y_spring + bay_r * 0.55 * a1.sin();
                b.push_inward_quad(
                    to_world(x0, ya0, 0.0),
                    to_world(x1, ya1, 0.0),
                    to_world(x1, y_top, 0.0),
                    to_world(x0, y_top, 0.0),
                    room_ref,
                    0.5,
                );
                if is_center && has_alcove {
                    // Barrel-vaulted alcove ceiling soffit (depth 0.0 -> 1.25m)
                    b.push_inward_quad(
                        to_world(x0, ya0, 0.0),
                        to_world(x1, ya1, 0.0),
                        to_world(x1, ya1, 1.25),
                        to_world(x0, ya0, 1.25),
                        room_ref,
                        0.5,
                    );
                }
            }

            if is_center && has_alcove {
                let au0 = uc - bay_r;
                let au1 = uc + bay_r;
                let d_alc = 1.25f32;
                // Alcove back wall, side jambs, and raised dais step
                b.push_inward_quad(
                    to_world(au0, y0, d_alc),
                    to_world(au1, y0, d_alc),
                    to_world(au1, y_spring, d_alc),
                    to_world(au0, y_spring, d_alc),
                    room_ref,
                    0.5,
                );
                b.push_inward_quad(
                    to_world(au0, y0, 0.0),
                    to_world(au0, y0, d_alc),
                    to_world(au0, y_spring, d_alc),
                    to_world(au0, y_spring, 0.0),
                    room_ref,
                    0.5,
                );
                b.push_inward_quad(
                    to_world(au1, y0, d_alc),
                    to_world(au1, y0, 0.0),
                    to_world(au1, y_spring, 0.0),
                    to_world(au1, y_spring, d_alc),
                    room_ref,
                    0.5,
                );
                let step_c = to_world(uc, y0 + 0.04, d_alc * 0.5);
                let step_sz = if wall_idx < 2 { [au1 - au0 + 0.1, 0.08, d_alc + 0.1] } else { [d_alc + 0.1, 0.08, au1 - au0 + 0.1] };
                b.add_box(step_c, step_sz);
                // Upper lunette closing the alcove back above y_spring
                for s in 0..arch_segs {
                    let a0 = (s as f32 / arch_segs as f32) * std::f32::consts::PI;
                    let a1 = ((s + 1) as f32 / arch_segs as f32) * std::f32::consts::PI;
                    let x0 = uc - bay_r * a0.cos();
                    let ya0 = y_spring + bay_r * 0.55 * a0.sin();
                    let x1 = uc - bay_r * a1.cos();
                    let ya1 = y_spring + bay_r * 0.55 * a1.sin();
                    b.push_inward_quad(
                        to_world(x0, y_spring, d_alc),
                        to_world(x1, y_spring, d_alc),
                        to_world(x1, ya1, d_alc),
                        to_world(x0, ya0, d_alc),
                        room_ref,
                        0.5,
                    );
                    b.push_inward_quad(
                        to_world(x0, ya0, d_alc),
                        to_world(x1, ya1, d_alc),
                        to_world(x1, y_top, d_alc),
                        to_world(x0, y_top, d_alc),
                        room_ref,
                        0.5,
                    );
                }
                b.push_inward_quad(
                    to_world(au0, y_top, 0.0),
                    to_world(au1, y_top, 0.0),
                    to_world(au1, y_top, d_alc),
                    to_world(au0, y_top, d_alc),
                    room_ref,
                    0.5,
                );
            } else {
                // Solid ashlar wall bay
                b.push_inward_quad(
                    to_world(u0, y0, 0.0),
                    to_world(u1, y0, 0.0),
                    to_world(u1, y_spring, 0.0),
                    to_world(u0, y_spring, 0.0),
                    room_ref,
                    0.5,
                );
            }

            if !is_center || !has_alcove {
                let fill_depth = -0.06;
                for (side_u0, side_u1) in [(u0, uc - bay_r), (uc + bay_r, u1)] {
                    b.push_inward_quad(
                        to_world(side_u0, y0, fill_depth),
                        to_world(side_u1, y0, fill_depth),
                        to_world(side_u1, y_top, fill_depth),
                        to_world(side_u0, y_top, fill_depth),
                        room_ref,
                        0.5,
                    );
                }
                let y_door_top = y0 + 2.85;
                for s in 0..arch_segs {
                    let a0 = (s as f32 / arch_segs as f32) * std::f32::consts::PI;
                    let a1 = ((s + 1) as f32 / arch_segs as f32) * std::f32::consts::PI;
                    let x0 = uc - bay_r * a0.cos();
                    let ya0 = y_spring + bay_r * 0.55 * a0.sin();
                    let x1 = uc - bay_r * a1.cos();
                    let ya1 = y_spring + bay_r * 0.55 * a1.sin();
                    let yb = if wall_idx == 1 && is_center && x0 > -0.92 && x1 < 0.92 {
                        y_door_top
                    } else {
                        y0
                    };
                    b.push_inward_quad(
                        to_world(x0, yb, fill_depth),
                        to_world(x1, yb, fill_depth),
                        to_world(x1, ya1, fill_depth),
                        to_world(x0, ya0, fill_depth),
                        room_ref,
                        0.5,
                    );
                }
            }
        }
    };

    for w in 0..4 {
        build_wall(&mut b, w);
    }

    // 3. Vaulted Ceiling Dome with Central Oculus Opening (r = 1.35m at local y = 6.4)
    let r_rings = 8usize;
    let a_segs = 24usize;
    let oculus_r = 1.35f32;
    let mut ring_pts: Vec<Vec<[f32; 3]>> = Vec::with_capacity(r_rings + 1);
    for ri in 0..=r_rings {
        let t = ri as f32 / r_rings as f32; // 0 = oculus rim, 1 = outer square wall
        let y_vault = 6.4 - 1.8 * (t * std::f32::consts::FRAC_PI_2).sin().powf(1.35);
        let mut pts = Vec::with_capacity(a_segs);
        for ai in 0..a_segs {
            let ang = (ai as f32 / a_segs as f32) * TAU;
            let (sa, ca) = ang.sin_cos();
            let sq_scale = 7.0 / ca.abs().max(sa.abs()).max(1e-4);
            let sx = ca * sq_scale;
            let sz = sa * sq_scale;
            let ox = ca * oculus_r;
            let oz = sa * oculus_r;
            let px = ox + (sx - ox) * t;
            let pz = oz + (sz - oz) * t;
            pts.push([px, y_vault, pz]);
        }
        ring_pts.push(pts);
    }
    for ri in 0..r_rings {
        for ai in 0..a_segs {
            let na = (ai + 1) % a_segs;
            b.push_inward_quad(
                ring_pts[ri][ai],
                ring_pts[ri][na],
                ring_pts[ri + 1][na],
                ring_pts[ri + 1][ai],
                room_ref,
                0.35,
            );
        }
    }
    let cap_center = b.push_v(0.0, 6.4, 0.0, 0.5, 0.5);
    for ai in 0..a_segs {
        let a0 = (ai as f32 / a_segs as f32) * TAU;
        let a1 = ((ai + 1) as f32 / a_segs as f32) * TAU;
        let (s0, c0) = a0.sin_cos();
        let (s1, c1) = a1.sin_cos();
        let v0 = b.push_v(c0 * oculus_r, 6.4, s0 * oculus_r, 0.5 + c0 * 0.5, 0.5 + s0 * 0.5);
        let v1 = b.push_v(c1 * oculus_r, 6.4, s1 * oculus_r, 0.5 + c1 * 0.5, 0.5 + s1 * 0.5);
        b.push_tri(cap_center, v0, v1);
    }
    // Stone oculus collar ring
    for ai in 0..a_segs {
        let na = (ai + 1) % a_segs;
        let a0 = (ai as f32 / a_segs as f32) * TAU;
        let a1 = (na as f32 / a_segs as f32) * TAU;
        let (s0, c0) = a0.sin_cos();
        let (s1, c1) = a1.sin_cos();
        let r_in = 1.32f32;
        let r_out = 1.56f32;
        b.push_inward_quad(
            [c0 * r_in, 6.20, s0 * r_in],
            [c1 * r_in, 6.20, s1 * r_in],
            [c1 * r_in, 6.55, s1 * r_in],
            [c0 * r_in, 6.55, s0 * r_in],
            room_ref,
            0.5,
        );
        b.push_inward_quad(
            [c0 * r_in, 6.20, s0 * r_in],
            [c1 * r_in, 6.20, s1 * r_in],
            [c1 * r_out, 6.20, s1 * r_out],
            [c0 * r_out, 6.20, s0 * r_out],
            room_ref,
            0.5,
        );
    }

    append_pool_rim_geometry(&mut b, 0.25);

    b.build()
}

pub fn gen_basalt_pillar_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, -2.35, 0.0], [1.05, 0.5, 1.05]);
    b.add_lathe_rings(
        &[
            ([0.0, -2.1, 0.0], 0.44, 0.44),
            ([0.0, -1.8, 0.0], 0.38, 0.38),
            ([0.0, 0.0, 0.0], 0.36, 0.36),
            ([0.0, 1.8, 0.0], 0.34, 0.34),
            ([0.0, 2.1, 0.0], 0.46, 0.46),
        ],
        12,
    );
    b.add_box([0.0, 2.35, 0.0], [1.1, 0.45, 1.1]);
    b.build()
}

fn append_pool_rim_geometry(b: &mut GlbBuilder, y_off: f32) {
    // Continuous mitered beveled coping loop around the 6.0m x 6.0m pool
    let profile: &[(f32, f32)] = &[
        (2.94, -0.14), // bottom inner
        (2.94, 0.08),  // inner bullnose start
        (2.97, 0.13),  // inner bullnose curve
        (3.04, 0.14),  // flat top inner
        (3.34, 0.14),  // flat top outer
        (3.44, 0.04),  // 45-deg outer chamfer
        (3.44, -0.14), // bottom outer
    ];
    let corners: &[(f32, f32)] = &[(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)];
    let pn = profile.len();
    let mut rings: Vec<Vec<u32>> = Vec::with_capacity(4);
    for (ci, &(sx, sz)) in corners.iter().enumerate() {
        let mut ring = Vec::with_capacity(pn);
        for (pi, &(r, y)) in profile.iter().enumerate() {
            let v = b.push_v(sx * r, y + y_off, sz * r, ci as f32 * 2.0, pi as f32 / (pn - 1) as f32);
            ring.push(v);
        }
        rings.push(ring);
    }
    for ci in 0..4 {
        let ni = (ci + 1) % 4;
        for pi in 0..pn {
            let np = (pi + 1) % pn;
            b.push_quad(rings[ci][pi], rings[ni][pi], rings[ni][np], rings[ci][np]);
        }
    }
}

pub fn gen_pool_rim_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    append_pool_rim_geometry(&mut b, 0.0);
    b.build()
}

pub fn gen_plush_cushion_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Closed rounded-corner puffed velvet throw pillow (0.66 x 0.22 x 0.66)
    b.add_tailored_cushion([0.0, 0.0, 0.0], [0.33, 0.11, 0.33], 0.0);
    b.build()
}

pub fn gen_ember_brazier_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Single-leg pedestal brazier grounded at y=0.0: octagonal plinth -> waisted column -> flared fire-bowl
    b.begin_part("bowl");
    b.add_lathe_rings(
        &[
            ([0.0, 0.00, 0.0], 0.29, 0.29),
            ([0.0, 0.07, 0.0], 0.29, 0.29),
            ([0.0, 0.10, 0.0], 0.22, 0.22),
            ([0.0, 0.15, 0.0], 0.16, 0.16),
        ],
        8,
    );
    b.add_lathe_rings(
        &[
            ([0.0, 0.15, 0.0], 0.15, 0.15),
            ([0.0, 0.20, 0.0], 0.11, 0.11),
            ([0.0, 0.38, 0.0], 0.082, 0.082),
            ([0.0, 0.44, 0.0], 0.125, 0.125), // central collar ring
            ([0.0, 0.49, 0.0], 0.082, 0.082),
            ([0.0, 0.68, 0.0], 0.115, 0.115),
            ([0.0, 0.73, 0.0], 0.15, 0.15),   // upper neck ring
            ([0.0, 0.80, 0.0], 0.31, 0.31),   // bowl flare
            ([0.0, 0.89, 0.0], 0.40, 0.40),   // bowl rim
            ([0.0, 0.93, 0.0], 0.42, 0.42),   // rolled lip
            ([0.0, 0.93, 0.0], 0.35, 0.35),   // inner lip
            ([0.0, 0.84, 0.0], 0.24, 0.24),   // inner basin
        ],
        18,
    );
    b.end_part();
    b.begin_part("embers");
    b.add_ellipsoid([0.0, 0.91, 0.0], [0.30, 0.10, 0.30], 5, 16);
    b.end_part();
    b.build()
}

pub fn gen_lounge_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Recessed carved plinth + upholstered deck + 3 tailored seat cushions + 3 angled backrest cushions + capped bolsters
    b.add_box([0.0, -0.31, 0.0], [2.46, 0.14, 0.96]);
    b.add_box([0.0, -0.18, 0.02], [2.56, 0.14, 1.02]);
    for sx in [-0.79f32, 0.0, 0.79] {
        b.add_tailored_cushion([sx, -0.04, 0.07], [0.385, 0.085, 0.40], 0.0);
    }
    // Upholstered back frame + 3 tilted backrest cushions
    b.add_box([0.0, 0.20, -0.41], [2.52, 0.50, 0.14]);
    for sx in [-0.79f32, 0.0, 0.79] {
        b.add_tailored_cushion([sx, 0.24, -0.28], [0.38, 0.20, 0.095], -0.18);
    }
    // Left & right rolled bolster armrests with smooth rounded end caps
    for sx in [-1.17f32, 1.17] {
        b.add_swept_tube(
            &[
                [sx, 0.12, -0.30],
                [sx, 0.12, -0.26],
                [sx, 0.12, -0.14],
                [sx, 0.12, 0.06],
                [sx, 0.12, 0.26],
                [sx, 0.12, 0.38],
                [sx, 0.12, 0.42],
            ],
            &[0.02, 0.078, 0.105, 0.105, 0.105, 0.078, 0.02],
            16,
        );
    }
    b.build()
}

pub fn gen_side_table_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, 0.525, 0.0], [0.70, 0.07, 0.56]);
    for x in [-0.29f32, 0.29] {
        for z in [-0.22f32, 0.22] {
            b.add_box([x, 0.255, z], [0.052, 0.51, 0.052]);
        }
    }
    for z in [-0.22f32, 0.22] {
        b.add_box([0.0, 0.43, z], [0.60, 0.10, 0.04]);
    }
    for x in [-0.29f32, 0.29] {
        b.add_box([x, 0.43, 0.0], [0.04, 0.10, 0.40]);
    }
    b.build()
}

pub fn gen_candle_menorah_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Gold frame: base, trunk, arms, cups.
    b.begin_part("gilded_frame");
    b.add_lathe_rings(
        &[
            ([0.0, 0.01, 0.0], 0.14, 0.12),
            ([0.0, 0.04, 0.0], 0.14, 0.12),
            ([0.0, 0.07, 0.0], 0.08, 0.07),
        ],
        16,
    );
    b.add_swept_tube(
        &[[0.0, 0.06, 0.0], [0.0, 0.25, 0.0], [0.0, 0.49, 0.0]],
        &[0.025, 0.018, 0.014],
        12,
    );

    for sign in [-1.0f32, 1.0] {
        for x in [0.08f32, 0.16, 0.24] {
            b.add_swept_tube(
                &[
                    [0.0, 0.16, 0.0],
                    [sign * x * 0.34, 0.23, 0.0],
                    [sign * x * 0.72, 0.34, 0.0],
                    [sign * x, 0.42, 0.0],
                ],
                &[0.014, 0.013, 0.012, 0.014],
                10,
            );
            b.add_lathe_rings(
                &[
                    ([sign * x, 0.40, 0.0], 0.025, 0.025),
                    ([sign * x, 0.42, 0.0], 0.031, 0.031),
                    ([sign * x, 0.43, 0.0], 0.022, 0.022),
                ],
                12,
            );
        }
    }
    b.add_lathe_rings(
        &[
            ([0.0, 0.48, 0.0], 0.025, 0.025),
            ([0.0, 0.50, 0.0], 0.031, 0.031),
            ([0.0, 0.51, 0.0], 0.022, 0.022),
        ],
        12,
    );
    // Beeswax candles merged from the retired menorah_candles companion
    // object: one on the center cup, one per arm, wick tops at 0.56/0.64 m
    // meeting their flame emitters and lights.
    // End the gold frame part before the wax begins.
    b.end_part();
    b.begin_part("wax");
    for (x, base_y) in [
        (0.0f32, 0.51),
        (-0.08, 0.43),
        (0.08, 0.43),
        (-0.16, 0.43),
        (0.16, 0.43),
        (-0.24, 0.43),
        (0.24, 0.43),
    ] {
        b.add_lathe_rings(
            &[
                ([x, base_y, 0.0], 0.021, 0.021),
                ([x, base_y + 0.12, 0.0], 0.021, 0.021),
                ([x, base_y + 0.13, 0.0], 0.018, 0.018),
            ],
            12,
        );
    }
    b.end_part();
    b.build()
}

pub fn gen_wall_sconce_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Wrought-iron wall backplate + curved arm + flared sconce cup + ember core
    b.add_box([0.0, -0.02, -0.14], [0.14, 0.36, 0.03]);
    b.add_swept_tube(
        &[
            [0.0, -0.08, -0.13],
            [0.0, -0.04, -0.03],
            [0.0, 0.02, 0.06],
            [0.0, 0.10, 0.08],
        ],
        &[0.022, 0.018, 0.018, 0.022],
        10,
    );
    b.add_lathe_rings(
        &[
            ([0.0, 0.09, 0.08], 0.035, 0.035),
            ([0.0, 0.16, 0.08], 0.095, 0.095),
            ([0.0, 0.22, 0.08], 0.125, 0.125),
            ([0.0, 0.22, 0.08], 0.095, 0.095),
        ],
        14,
    );
    b.add_ellipsoid([0.0, 0.22, 0.08], [0.085, 0.055, 0.085], 4, 12);
    b.build()
}

pub fn gen_display_mount_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, 0.0, -0.26], [0.68, 1.12, 0.08]);
    b.add_box([-0.25, 0.0, -0.14], [0.06, 0.84, 0.16]);
    b.add_box([0.25, 0.0, -0.14], [0.06, 0.84, 0.16]);
    b.add_box([0.0, 0.34, -0.12], [0.72, 0.08, 0.20]);
    b.add_box([0.0, -0.30, -0.12], [0.72, 0.08, 0.20]);
    b.build()
}

pub fn gen_warhammer_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.set_joint(jidx(skel, "WeaponHand.R"));

    // Faceted pommel cap + flared base
    b.add_lathe_rings(
        &[
            ([0.0, -0.66, 0.0], 0.012, 0.012),
            ([0.0, -0.63, 0.0], 0.034, 0.030),
            ([0.0, -0.59, 0.0], 0.028, 0.026),
            ([0.0, -0.57, 0.0], 0.020, 0.020),
        ],
        8,
    );

    // Oak haft with raised leather grip & mid-shaft bolster rings
    b.add_lathe_rings(
        &[
            ([0.0, -0.57, 0.0], 0.021, 0.019),
            ([0.0, -0.42, 0.0], 0.025, 0.022),
            ([0.0, -0.40, 0.0], 0.028, 0.025),
            ([0.0, -0.38, 0.0], 0.023, 0.021),
            ([0.0, -0.15, 0.0], 0.022, 0.020),
            ([0.0, -0.13, 0.0], 0.027, 0.024),
            ([0.0, -0.11, 0.0], 0.022, 0.020),
            ([0.0, 0.28, 0.0], 0.024, 0.022),
        ],
        10,
    );

    // Flared iron langet collar
    b.add_lathe_rings(
        &[
            ([0.0, 0.28, 0.0], 0.027, 0.025),
            ([0.0, 0.36, 0.0], 0.035, 0.032),
            ([0.0, 0.44, 0.0], 0.042, 0.038),
            ([0.0, 0.54, 0.0], 0.038, 0.035),
        ],
        8,
    );

    // Central socket block
    b.add_box([0.0, 0.49, 0.0], [0.11, 0.12, 0.095]);

    // Chamfered octagonal striking hammerhead (+X)
    b.add_swept_tube(
        &[
            [0.03, 0.49, 0.0],
            [0.08, 0.49, 0.0],
            [0.14, 0.49, 0.0],
            [0.165, 0.49, 0.0],
        ],
        &[0.052, 0.062, 0.068, 0.056],
        8,
    );
    b.add_box([0.168, 0.49, 0.0], [0.018, 0.095, 0.095]);

    // Swept curved armor-piercing back spike (-X)
    b.add_swept_tube(
        &[
            [-0.03, 0.49, 0.0],
            [-0.08, 0.50, 0.0],
            [-0.14, 0.48, 0.0],
            [-0.19, 0.44, 0.0],
            [-0.22, 0.41, 0.0],
        ],
        &[0.038, 0.030, 0.020, 0.010, 0.003],
        6,
    );

    // Top crown spike (+Y)
    b.add_lathe_rings(
        &[
            ([0.0, 0.54, 0.0], 0.030, 0.030),
            ([0.0, 0.59, 0.0], 0.018, 0.018),
            ([0.0, 0.66, 0.0], 0.004, 0.004),
        ],
        6,
    );

    b.build()
}

pub fn gen_sebile_wings_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = GlbBuilder::new();
    let add_wing_lobe = |b: &mut GlbBuilder,
                         sx: f32,
                         j_root: u16,
                         j_mid: u16,
                         j_tip: u16,
                         span_m: f32,
                         root_y: f32,
                         tip_dy: f32,
                         max_chord: f32,
                         swallowtail: f32,
                         segs: usize| {
        let mut top_le = Vec::with_capacity(segs + 1);
        let mut top_te = Vec::with_capacity(segs + 1);
        let mut bot_le = Vec::with_capacity(segs + 1);
        let mut bot_te = Vec::with_capacity(segs + 1);
        for i in 0..=segs {
            let u = i as f32 / segs as f32;
            let (joints, weights) = if u < 0.45 {
                let t = (u / 0.45).clamp(0.0, 1.0);
                ([j_root, j_mid, 0, 0], [1.0 - t, t, 0.0, 0.0])
            } else {
                let t = ((u - 0.45) / 0.55).clamp(0.0, 1.0);
                ([j_mid, j_tip, 0, 0], [1.0 - t, t, 0.0, 0.0])
            };
            let x = sx * (0.04 + span_m * u);
            let y_mid = root_y + tip_dy * u.powf(0.88);
            let z_le = -0.15 - 0.14 * (u * std::f32::consts::PI * 0.82).sin();
            // Graceful butterfly wing chord profile with gentle scalloped trailing edge
            let envelope = (u * std::f32::consts::PI).sin().powf(0.58) + 0.18 * (1.0 - u);
            let scallop = 0.015 * (u * 18.0).sin() * u;
            let chord = (max_chord * envelope + swallowtail * u * u + scallop).max(0.035);
            let thick = 0.005 * (1.0 - 0.65 * u);
            let camber = 0.025 * (u * std::f32::consts::PI).sin();
            top_le.push(b.push_v_skinned(x, y_mid + 0.5 * chord, z_le + thick + camber, u, 0.0, joints, weights));
            top_te.push(b.push_v_skinned(x, y_mid - 0.5 * chord, z_le + thick, u, 1.0, joints, weights));
            bot_le.push(b.push_v_skinned(x, y_mid + 0.5 * chord, z_le - thick + camber, u, 0.0, joints, weights));
            bot_te.push(b.push_v_skinned(x, y_mid - 0.5 * chord, z_le - thick, u, 1.0, joints, weights));
        }
        for i in 0..segs {
            if sx > 0.0 {
                b.push_quad(top_le[i], top_le[i + 1], top_te[i + 1], top_te[i]);
                b.push_quad(bot_le[i], bot_te[i], bot_te[i + 1], bot_le[i + 1]);
            } else {
                b.push_quad(top_le[i], top_te[i], top_te[i + 1], top_le[i + 1]);
                b.push_quad(bot_le[i], bot_le[i + 1], bot_te[i + 1], bot_te[i]);
            }
        }
    };

    for (side, sx) in [("L", 1.0f32), ("R", -1.0f32)] {
        let j_root = jidx(skel, &format!("WingRoot.{side}"));
        let j_mid = jidx(skel, &format!("WingMid.{side}"));
        let j_tip = jidx(skel, &format!("WingTip.{side}"));
        add_wing_lobe(&mut b, sx, j_root, j_mid, j_tip, 0.90, 1.32, 0.46, 0.36, 0.0, 12);
        add_wing_lobe(&mut b, sx, j_root, j_mid, j_tip, 0.58, 1.20, -0.34, 0.25, 0.05, 10);
    }
    b.build()
}

pub fn gen_folded_silk_wrap_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, -0.025, 0.0], [0.42, 0.034, 0.32]);
    b.add_box([0.0, 0.006, 0.0], [0.39, 0.030, 0.295]);
    b.add_box([0.01, 0.032, -0.005], [0.35, 0.026, 0.265]);
    b.build()
}

pub fn gen_short_sword_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Continuous 0.72m Sanctuary Short Sword: faceted pommel -> oval grip -> flared crossguard -> diamond-bevel blade
    b.add_lathe_rings(
        &[
            ([0.0, -0.350, 0.0], 0.012, 0.012),
            ([0.0, -0.334, 0.0], 0.026, 0.024),
            ([0.0, -0.312, 0.0], 0.026, 0.024),
            ([0.0, -0.295, 0.0], 0.015, 0.013),
        ],
        12,
    );
    b.add_lathe_rings(
        &[
            ([0.0, -0.295, 0.0], 0.016, 0.012),
            ([0.0, -0.215, 0.0], 0.020, 0.015),
            ([0.0, -0.130, 0.0], 0.017, 0.013),
        ],
        12,
    );
    // Flared crossguard + quillon ends
    b.add_box([0.0, -0.114, 0.0], [0.165, 0.032, 0.036]);
    b.add_box([-0.082, -0.110, 0.0], [0.024, 0.040, 0.028]);
    b.add_box([0.082, -0.110, 0.0], [0.024, 0.040, 0.028]);
    // Continuous lofted diamond-cross-section blade with crisp central spine ridge
    let blade_stations: &[(f32, f32, f32)] = &[
        (-0.098, 0.033, 0.013),
        (0.020, 0.030, 0.012),
        (0.140, 0.027, 0.011),
        (0.240, 0.023, 0.0095),
        (0.310, 0.016, 0.007),
        (0.350, 0.007, 0.004),
        (0.368, 0.0006, 0.0006),
    ];
    for w in blade_stations.windows(2) {
        let (y0, hx0, hz0) = w[0];
        let (y1, hx1, hz1) = w[1];
        let v0 = (y0 + 0.1) * 2.0;
        let v1 = (y1 + 0.1) * 2.0;
        let facets: [([f32; 3], [f32; 3], [f32; 3], [f32; 3]); 4] = [
            // +X / +Z bevel
            ([0.0, y0, hz0], [hx0, y0, 0.0], [hx1, y1, 0.0], [0.0, y1, hz1]),
            // -X / +Z bevel
            ([-hx0, y0, 0.0], [0.0, y0, hz0], [0.0, y1, hz1], [-hx1, y1, 0.0]),
            // -X / -Z bevel
            ([0.0, y0, -hz0], [-hx0, y0, 0.0], [-hx1, y1, 0.0], [0.0, y1, -hz1]),
            // +X / -Z bevel
            ([hx0, y0, 0.0], [0.0, y0, -hz0], [0.0, y1, -hz1], [hx1, y1, 0.0]),
        ];
        for (a, bpt, c, d) in facets {
            let va = b.push_v(a[0], a[1], a[2], 0.0, v0);
            let vb = b.push_v(bpt[0], bpt[1], bpt[2], 1.0, v0);
            let vc = b.push_v(c[0], c[1], c[2], 1.0, v1);
            let vd = b.push_v(d[0], d[1], d[2], 0.0, v1);
            b.push_quad(va, vb, vc, vd);
        }
    }
    b.build()
}

pub fn gen_recurve_bow_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Continuous 24-station lofted recurve stave centered on the riser grip at [0, 0, 0]
    let stations = 24usize;
    let mut rings: Vec<[u32; 4]> = Vec::with_capacity(stations + 1);
    for s in 0..=stations {
        let t = s as f32 / stations as f32;
        let y = -0.55 + 1.10 * t;
        let u = (y / 0.55).abs().clamp(0.0, 1.0);
        let z = -0.11 * (u * std::f32::consts::PI * 0.72).sin() + 0.025 * u * u;
        let hx = 0.014 - 0.006 * u;
        let hz = 0.016 - 0.009 * u;
        let v_uv = t * 2.0;
        let v0 = b.push_v(-hx, y, z + hz, 0.0, v_uv);
        let v1 = b.push_v(hx, y, z + hz, 0.25, v_uv);
        let v2 = b.push_v(hx, y, z - hz, 0.5, v_uv);
        let v3 = b.push_v(-hx, y, z - hz, 0.75, v_uv);
        rings.push([v0, v1, v2, v3]);
    }
    for s in 0..stations {
        let r0 = rings[s];
        let r1 = rings[s + 1];
        for j in 0..4 {
            let jn = (j + 1) % 4;
            b.push_quad(r0[j], r0[jn], r1[jn], r1[j]);
        }
    }
    let bot = rings[0];
    b.push_quad(bot[3], bot[2], bot[1], bot[0]);
    let top = rings[stations];
    b.push_quad(top[0], top[1], top[2], top[3]);
    // Taut bowstring anchored directly between the upper and lower tips (z = -0.060)
    b.add_box([0.0, 0.0, -0.060], [0.004, 0.55, 0.004]);
    b.build()
}

pub fn gen_arrow_quiver_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Tapered leather quiver body (outward CCW lathe normals) + full interior lining & floor + 5 feathered arrows
    b.begin_part("quiver");
    b.add_lathe_rings(
        &[
            ([0.0, 0.00, 0.0], 0.055, 0.055),
            ([0.0, 0.03, 0.0], 0.058, 0.058),
            ([0.0, 0.22, 0.0], 0.064, 0.064),
            ([0.0, 0.42, 0.0], 0.072, 0.072),
            ([0.0, 0.43, 0.0], 0.078, 0.078),
            ([0.0, 0.46, 0.0], 0.078, 0.078),
            ([0.0, 0.46, 0.0], 0.064, 0.064),
            ([0.0, 0.36, 0.0], 0.058, 0.058),
            ([0.0, 0.22, 0.0], 0.054, 0.054),
            ([0.0, 0.03, 0.0], 0.048, 0.048),
        ],
        16,
    );
    b.end_part();
    b.begin_part("arrows");
    for (ax, az, top_y) in [
        (-0.024f32, -0.015f32, 0.56f32),
        (0.022, -0.018, 0.57),
        (0.0, 0.022, 0.58),
        (-0.016, 0.018, 0.55),
        (0.020, 0.014, 0.56),
    ] {
        b.add_lathe_rings(
            &[
                ([ax, 0.03, az], 0.0045, 0.0045),
                ([ax, top_y, az], 0.0045, 0.0045),
                ([ax, top_y + 0.012, az], 0.006, 0.006),
            ],
            8,
        );
        let fletch_y = top_y - 0.028;
        b.add_box([ax, fletch_y, az], [0.022, 0.044, 0.003]);
        b.add_box([ax, fletch_y, az], [0.003, 0.044, 0.022]);
    }
    b.end_part();
    b.build()
}

pub fn gen_aegis_shield_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Convex 18-sector circular targe shield facing +Z (0.54m diameter) with boss & forearm grip
    let sectors = 18usize;
    let rings_spec: &[(f32, f32)] = &[
        (0.00, 0.068),  // Central iron boss peak (+Z)
        (0.075, 0.048), // Boss rim
        (0.18, 0.030),  // Convex shield body
        (0.255, 0.016), // Outer bronze bezel
        (0.272, 0.004), // Outer rim edge
        (0.255, -0.014),// Rear rim bevel
        (0.14, -0.010), // Rear concave dish
        (0.00, -0.008), // Rear center
    ];
    let mut ring_verts: Vec<Vec<u32>> = Vec::with_capacity(rings_spec.len());
    for (ri, &(rad, z)) in rings_spec.iter().enumerate() {
        let v_uv = ri as f32 / (rings_spec.len() - 1) as f32;
        let mut rv = Vec::with_capacity(sectors + 1);
        for s in 0..=sectors {
            let u = s as f32 / sectors as f32;
            let ang = u * std::f32::consts::TAU;
            let (sa, ca) = ang.sin_cos();
            rv.push(b.push_v(ca * rad, sa * rad, z, u, v_uv));
        }
        ring_verts.push(rv);
    }
    for ri in 0..(rings_spec.len() - 1) {
        for s in 0..sectors {
            let a = ring_verts[ri][s];
            let c = ring_verts[ri][s + 1];
            let d = ring_verts[ri + 1][s];
            let e = ring_verts[ri + 1][s + 1];
            b.push_quad(a, d, e, c);
        }
    }
    // Rear leather forearm brace & handgrip
    b.add_box([-0.08, 0.0, -0.032], [0.028, 0.16, 0.042]);
    b.add_box([0.08, 0.0, -0.032], [0.028, 0.16, 0.042]);
    b.build()
}

pub fn gen_force_pulse_orb_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Closed 3D faceted crystalline arcane orb
    b.add_lathe_rings(
        &[
            ([0.0, -0.44, 0.0], 0.04, 0.04),
            ([0.0, -0.32, 0.0], 0.30, 0.30),
            ([0.0, -0.12, 0.0], 0.44, 0.44),
            ([0.0, 0.12, 0.0], 0.44, 0.44),
            ([0.0, 0.32, 0.0], 0.30, 0.30),
            ([0.0, 0.44, 0.0], 0.04, 0.04),
        ],
        14,
    );
    // Equatorial arcane sigil ring collar
    b.add_lathe_rings(
        &[
            ([0.0, -0.09, 0.0], 0.56, 0.56),
            ([0.0, 0.0, 0.0], 0.64, 0.64),
            ([0.0, 0.09, 0.0], 0.56, 0.56),
        ],
        16,
    );
    b.build()
}

pub fn gen_pool_slime_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Smooth gelatinous droplet dome resting at y = 0..0.46m + inner suspended core
    b.add_lathe_rings(
        &[
            ([0.0, 0.00, 0.0], 0.24, 0.24),
            ([0.0, 0.06, 0.0], 0.34, 0.34),
            ([0.0, 0.16, 0.0], 0.36, 0.36),
            ([0.0, 0.28, 0.0], 0.30, 0.30),
            ([0.0, 0.39, 0.0], 0.18, 0.18),
            ([0.0, 0.46, 0.0], 0.05, 0.05),
        ],
        12,
    );
    b.add_box([0.0, 0.18, 0.0], [0.09, 0.09, 0.09]);
    b.add_box([0.11, 0.22, 0.21], [0.035, 0.035, 0.025]);
    b.add_box([-0.11, 0.22, 0.21], [0.035, 0.035, 0.025]);
    b.build()
}

pub fn gen_basalt_cairn_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Clustered mineral stones (AlSi + Fe + Ex) for harvesting
    b.add_lathe_rings(
        &[
            ([0.0, 0.00, 0.0], 0.32, 0.28),
            ([0.0, 0.14, 0.0], 0.26, 0.22),
            ([0.0, 0.30, 0.0], 0.15, 0.14),
            ([0.0, 0.40, 0.0], 0.06, 0.06),
        ],
        6,
    );
    b.add_box([-0.22, 0.09, 0.14], [0.24, 0.18, 0.22]);
    b.add_box([0.21, 0.11, -0.11], [0.22, 0.22, 0.22]);
    b.add_box([0.06, 0.34, 0.04], [0.14, 0.14, 0.14]);
    b.build()
}

pub fn gen_stone_door_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // Ornate arched basalt & iron-bound double gate (2.4m wide, 3.2m tall)
    b.add_box([-1.05, 1.45, 0.0], [0.36, 2.90, 0.40]);
    b.add_box([1.05, 1.45, 0.0], [0.36, 2.90, 0.40]);
    b.add_box([0.0, 3.00, 0.0], [2.52, 0.40, 0.44]);
    // Recessed double door leaves
    b.add_box([-0.44, 1.40, 0.02], [0.86, 2.80, 0.16]);
    b.add_box([0.44, 1.40, 0.02], [0.86, 2.80, 0.16]);
    // Central arcane rune seal & horizontal iron crossbars
    b.add_box([0.0, 1.40, 0.11], [0.12, 2.76, 0.08]);
    b.add_box([0.0, 0.72, 0.10], [1.68, 0.12, 0.08]);
    b.add_box([0.0, 2.08, 0.10], [1.68, 0.12, 0.08]);
    b.add_box([0.0, 1.48, 0.14], [0.44, 0.44, 0.08]);
    b.build()
}

// ---- Modular building kit (2.0m grid, 3.0m story) ----

pub fn gen_floor_tile_2m_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, 0.1, 0.0], [2.0, 0.2, 2.0]);
    b.build()
}

pub fn gen_wall_segment_2m_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, 1.5, 0.0], [2.0, 3.0, 0.28]);
    b.build()
}

pub fn gen_wall_window_2m_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    let t = 0.22f32; // thickness
    // Wall spans x -1..1, y 0..3. Window opening: x -0.6..0.6, y 0.9..2.1.
    // Below sill, above lintel, left, right.
    b.add_box([0.0, 0.45, 0.0], [2.0, 0.9, t]);
    b.add_box([0.0, 2.55, 0.0], [2.0, 0.9, t]);
    b.add_box([-0.8, 1.5, 0.0], [0.4, 1.2, t]);
    b.add_box([0.8, 1.5, 0.0], [0.4, 1.2, t]);
    // Sill and lintel frames.
    b.add_box([0.0, 0.95, 0.0], [1.4, 0.1, t + 0.08]);
    b.add_box([0.0, 2.05, 0.0], [1.4, 0.1, t + 0.08]);
    b.build()
}

pub fn gen_wall_doorway_2m_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    let t = 0.22f32;
    // Side columns: opening x -0.55..0.55, height 2.2.
    b.add_box([-0.775, 1.5, 0.0], [0.45, 3.0, t]);
    b.add_box([0.775, 1.5, 0.0], [0.45, 3.0, t]);
    // Stepped-box arch voussoirs above the opening up to y = 3.0.
    for (i, (half_span, y)) in [(0.62f32, 2.25f32), (0.52, 2.55), (0.40, 2.85)]
        .iter()
        .copied()
        .enumerate()
    {
        let width = half_span * 2.0;
        let _ = i;
        b.add_box([0.0, y, 0.0], [width, 0.3, t]);
    }
    b.build()
}

pub fn gen_roof_slab_2m_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, 0.12, 0.0], [2.0, 0.24, 2.0]);
    b.build()
}

pub fn gen_stair_flight_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    // 12 treads: 0.25m riser/tread, 2m wide, run +3m along +x, rise +3m along +y.
    // Bottom step starts x 0..0.25 at y 0..0.25.
    for i in 0..12 {
        let x = 0.125 + (i as f32) * 0.25;
        let y = 0.125 + (i as f32) * 0.25;
        b.add_box([x, y, 0.0], [0.25, 0.25, 2.0]);
    }
    // Stringers.
    b.add_box([1.5, 1.35, -1.0], [3.35, 0.3, 0.08]);
    b.add_box([1.5, 1.35, 1.0], [3.35, 0.3, 0.08]);
    b.build()
}

pub fn gen_bridge_deck_2m_glb() -> GlbMesh {
    let mut b = GlbBuilder::new();
    b.add_box([0.0, 0.0, 0.0], [2.0, 0.24, 2.0]);
    // Side beams along x.
    b.add_box([0.0, -0.2, -0.95], [2.0, 0.2, 0.1]);
    b.add_box([0.0, -0.2, 0.95], [2.0, 0.2, 0.1]);
    b.build()
}

pub fn ensure_core_and_sanctuary_assets(plugins_dir: &Path) -> Result<(), String> {
    let core_m = plugins_dir.join("core.oesm/meshes");
    let sanc_m = plugins_dir.join("sanctuary.oesp/meshes");

    let skel_path = core_m.join("actors/humanoid/skeleton.glb");
    let skel = fs::read(&skel_path)
        .ok()
        .and_then(|raw| crate::skeleton::SkeletonDef::from_glb_bytes(&raw).ok())
        .and_then(|def| CompiledSkeleton::from_def(&def).ok());

    let files = [
        (sanc_m.join("architecture/chamber_floor.glb"), gen_chamber_floor_glb().to_glb_bytes()),
        (core_m.join("architecture/floor_tile_2m.glb"), gen_floor_tile_2m_glb().to_glb_bytes()),
        (core_m.join("architecture/wall_segment_2m.glb"), gen_wall_segment_2m_glb().to_glb_bytes()),
        (core_m.join("architecture/wall_window_2m.glb"), gen_wall_window_2m_glb().to_glb_bytes()),
        (core_m.join("architecture/wall_doorway_2m.glb"), gen_wall_doorway_2m_glb().to_glb_bytes()),
        (core_m.join("architecture/roof_slab_2m.glb"), gen_roof_slab_2m_glb().to_glb_bytes()),
        (core_m.join("architecture/stair_flight.glb"), gen_stair_flight_glb().to_glb_bytes()),
        (core_m.join("architecture/bridge_deck_2m.glb"), gen_bridge_deck_2m_glb().to_glb_bytes()),
        (sanc_m.join("architecture/basalt_pillar.glb"), gen_basalt_pillar_glb().to_glb_bytes()),
        (sanc_m.join("architecture/pool_basin_rim.glb"), gen_pool_rim_glb().to_glb_bytes()),
        (sanc_m.join("furniture/plush_cushion.glb"), gen_plush_cushion_glb().to_glb_bytes()),
        (sanc_m.join("furniture/ember_brazier.glb"), gen_ember_brazier_glb().to_glb_bytes()),
        (sanc_m.join("furniture/lounge.glb"), gen_lounge_glb().to_glb_bytes()),
        (sanc_m.join("furniture/side_table.glb"), gen_side_table_glb().to_glb_bytes()),
        // Sculpted menorah (data/oasis/dcc_staging/objects/sculpt_menorah.py + escritor_menorah.py) —
        // no longer generated here so init_assets cannot overwrite it.
        (sanc_m.join("furniture/wall_sconce.glb"), gen_wall_sconce_glb().to_glb_bytes()),
        (sanc_m.join("furniture/display_mount.glb"), gen_display_mount_glb().to_glb_bytes()),
        (sanc_m.join("weapons/runed_warhammer.glb"), gen_warhammer_glb(skel.as_ref()).to_glb_bytes()),
        (sanc_m.join("weapons/sanctuary_short_sword.glb"), gen_short_sword_glb().to_glb_bytes()),
        (sanc_m.join("weapons/sanctuary_recurve_bow.glb"), gen_recurve_bow_glb().to_glb_bytes()),
        (sanc_m.join("weapons/sanctuary_aegis_shield.glb"), gen_aegis_shield_glb().to_glb_bytes()),
        (sanc_m.join("weapons/force_pulse_orb.glb"), gen_force_pulse_orb_glb().to_glb_bytes()),
        (sanc_m.join("weapons/arrow_quiver.glb"), gen_arrow_quiver_glb().to_glb_bytes()),
        (sanc_m.join("armor/silk_sanctuary_wrap.glb"), crate::actor_sculpt::gen_silk_wrap_glb(false, skel.as_ref()).to_glb_bytes()),
        (sanc_m.join("armor/silk_wrap_folded.glb"), gen_folded_silk_wrap_glb().to_glb_bytes()),
        (sanc_m.join("monsters/pool_slime.glb"), gen_pool_slime_glb().to_glb_bytes()),
        (sanc_m.join("props/basalt_cairn.glb"), gen_basalt_cairn_glb().to_glb_bytes()),
        (sanc_m.join("architecture/stone_door.glb"), gen_stone_door_glb().to_glb_bytes()),
        (core_m.join("actors/humanoid/female_body.glb"), crate::actor_sculpt::gen_stylized_humanoid_body_glb(true, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_body.glb"), crate::actor_sculpt::gen_stylized_humanoid_body_glb(false, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_genitals.glb"), crate::actor_sculpt::gen_stylized_humanoid_genitals_glb(skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/female_head.glb"), crate::actor_sculpt::gen_stylized_head_glb(true, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_head.glb"), crate::actor_sculpt::gen_stylized_head_glb(false, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/female_eyes.glb"), crate::actor_sculpt::gen_stylized_eyes_glb(true, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_eyes.glb"), crate::actor_sculpt::gen_stylized_eyes_glb(false, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/female_lashes.glb"), crate::actor_sculpt::gen_stylized_lashes_glb(true, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_lashes.glb"), crate::actor_sculpt::gen_stylized_lashes_glb(false, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/female_brows.glb"), crate::actor_sculpt::gen_stylized_brows_glb(true, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_brows.glb"), crate::actor_sculpt::gen_stylized_brows_glb(false, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/female_mouth.glb"), crate::actor_sculpt::gen_stylized_mouth_glb(true, skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/humanoid/male_mouth.glb"), crate::actor_sculpt::gen_stylized_mouth_glb(false, skel.as_ref()).to_glb_bytes()),
        (sanc_m.join("actors/sebile/fairy_wings.glb"), gen_sebile_wings_glb(skel.as_ref()).to_glb_bytes()),
        (sanc_m.join("actors/sebile/elven_ears.glb"), crate::actor_sculpt::gen_sebile_elven_ears_glb(skel.as_ref()).to_glb_bytes()),
        (sanc_m.join("actors/sebile/long_fae_hair.glb"), crate::actor_sculpt::gen_sebile_long_hair_glb(skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/visitor/asym_fringe_hair.glb"), crate::actor_sculpt::gen_visitor_asym_hair_glb(skel.as_ref()).to_glb_bytes()),
        (core_m.join("actors/visitor/chevron_goatee.glb"), crate::actor_sculpt::gen_visitor_chevron_goatee_glb(skel.as_ref()).to_glb_bytes()),
    ];

    for (path, bytes) in files {
        if path.is_file() && path.to_string_lossy().contains("actors") {
            continue;
        }
        crate::texture_gen::write_if_changed_atomic(&path, &bytes)?;
    }

    ensure_default_skin_textures(plugins_dir)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn enclosed_chamber_and_clean_props_roundtrip_glb_with_valid_frames() {
        let chamber_bytes = gen_chamber_floor_glb().to_glb_bytes();
        let chamber = GlbMesh::from_glb_bytes(&chamber_bytes).unwrap();
        let max_y = chamber.vertices.iter().map(|v| v.pos[1]).fold(f32::NEG_INFINITY, f32::max);
        assert!(max_y > 6.2, "chamber vault max_y={max_y}");
        assert!(chamber.indices.len() > 600);
        for expected in [[0.0, 4.6, -8.25], [-8.25, 4.6, 0.0], [8.25, 4.6, 0.0]] {
            let has_closure_vertex = chamber.vertices.iter().any(|v| {
                (0..3).all(|axis| (v.pos[axis] - expected[axis]).abs() < 1e-4)
            });
            assert!(has_closure_vertex, "alcove ceiling closure missing at {expected:?}");
        }
        for expected in [
            [-4.7, 0.2, -6.94],
            [4.7, 0.2, -6.94],
            [-4.7, 0.2, 6.94],
            [0.0, 3.05, 6.94],
            [4.7, 0.2, 6.94],
            [-6.94, 0.2, -4.7],
            [-6.94, 0.2, 4.7],
            [6.94, 0.2, -4.7],
            [6.94, 0.2, 4.7],
        ] {
            let has_arch_infill = chamber.vertices.iter().any(|v| {
                (0..3).all(|axis| (v.pos[axis] - expected[axis]).abs() < 1e-4)
            });
            assert!(has_arch_infill, "open arch infill missing at {expected:?}");
        }
        let cap_center = chamber
            .vertices
            .iter()
            .position(|v| v.pos == [0.0, 6.4, 0.0])
            .expect("ceiling oculus cap center");
        assert_eq!(
            chamber.indices.iter().filter(|&&i| i as usize == cap_center).count(),
            24,
            "ceiling oculus must be covered by the cap fan"
        );

        for mesh in [
            gen_pool_rim_glb(),
            gen_plush_cushion_glb(),
            gen_ember_brazier_glb(),
            gen_lounge_glb(),
            gen_side_table_glb(),
            gen_candle_menorah_glb(),
            gen_wall_sconce_glb(),
            gen_display_mount_glb(),
            gen_warhammer_glb(None),
            gen_short_sword_glb(),
            gen_recurve_bow_glb(),
            gen_sebile_wings_glb(None),
            gen_folded_silk_wrap_glb(),
            gen_force_pulse_orb_glb(),
            gen_pool_slime_glb(),
            gen_basalt_cairn_glb(),
            gen_stone_door_glb(),
        ] {
            let parsed = GlbMesh::from_glb_bytes(&mesh.to_glb_bytes()).unwrap();
            assert!(!parsed.vertices.is_empty());
            assert!(!parsed.indices.is_empty());
            for v in &parsed.vertices {
                assert!(v.norm.iter().all(|x| x.is_finite()));
                assert!(v.tangent.iter().all(|x| x.is_finite()));
            }
        }

        // Merged menorah: the seven beeswax candles now ride in the frame
        // mesh itself; the center wick tops out just above 0.63 m local.
        let menorah = gen_candle_menorah_glb();
        let menorah_max_y = menorah
            .vertices
            .iter()
            .map(|v| v.pos[1])
            .fold(f32::NEG_INFINITY, f32::max);
        assert!(
            menorah_max_y > 0.63,
            "merged candle menorah lost its candle tops, max_y={menorah_max_y}"
        );

        let sword = gen_short_sword_glb();
        let min_y = sword.vertices.iter().map(|v| v.pos[1]).fold(f32::INFINITY, f32::min);
        let max_y = sword.vertices.iter().map(|v| v.pos[1]).fold(f32::NEG_INFINITY, f32::max);
        assert!(min_y < -0.33 && max_y > 0.35, "sword y span [{min_y}, {max_y}]");
        let cushion = gen_plush_cushion_glb();
        assert!(cushion.indices.len() > 1200, "cushion should include stitched perimeter seam quads");

        // Lounge swept-tube bolster armrests must have outward-facing radial normals
        let lounge = gen_lounge_glb();
        let mut outer_arm_verts = 0usize;
        for v in &lounge.vertices {
            if v.pos[0].abs() > 1.24 && (v.pos[1] - 0.12).abs() < 0.03 && v.pos[2].abs() < 0.20 {
                outer_arm_verts += 1;
                assert!(
                    v.norm[0] * v.pos[0].signum() > 0.75,
                    "Bolster outer vertex {:?} has inverted normal {:?}",
                    v.pos,
                    v.norm
                );
            }
        }
        assert!(outer_arm_verts >= 4, "Expected outer bolster vertices, found {outer_arm_verts}");

        let quiver = gen_arrow_quiver_glb();
        let quiver_part = quiver.parts.iter().find(|p| p.name == "quiver").unwrap();
        let q_start = quiver_part.index_start as usize;
        let q_end = q_start + quiver_part.index_count as usize;
        let mut cyl_outward = 0usize;
        let mut cyl_inward = 0usize;
        let mut inner_inward = 0usize;
        let mut inner_outward = 0usize;
        let mut bot_down = 0usize;
        let mut bot_up = 0usize;
        let mut floor_up = 0usize;
        let mut floor_down = 0usize;
        for tri in quiver.indices[q_start..q_end].chunks_exact(3) {
            let p0 = quiver.vertices[tri[0] as usize].pos;
            let p1 = quiver.vertices[tri[1] as usize].pos;
            let p2 = quiver.vertices[tri[2] as usize].pos;
            let cy = (p0[1] + p1[1] + p2[1]) / 3.0;
            let cx = (p0[0] + p1[0] + p2[0]) / 3.0;
            let cz = (p0[2] + p1[2] + p2[2]) / 3.0;
            let cr = (cx * cx + cz * cz).sqrt();
            let u = [p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]];
            let v = [p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]];
            let nx = u[1] * v[2] - u[2] * v[1];
            let ny = u[2] * v[0] - u[0] * v[2];
            let nz = u[0] * v[1] - u[1] * v[0];
            let nlen = (nx * nx + ny * ny + nz * nz).sqrt().max(1e-6);
            let nny = ny / nlen;
            if (cy - 0.00).abs() < 0.005 && nny.abs() > 0.9 {
                if nny < -0.9 { bot_down += 1; } else { bot_up += 1; }
            } else if (cy - 0.03).abs() < 0.005 && nny.abs() > 0.9 {
                if nny > 0.9 { floor_up += 1; } else { floor_down += 1; }
            } else if cy > 0.06 && cy < 0.34 {
                if cr > 0.0575 {
                    if nx * cx + nz * cz > 0.0 { cyl_outward += 1; } else { cyl_inward += 1; }
                } else if cr > 0.040 {
                    if nx * cx + nz * cz < 0.0 { inner_inward += 1; } else { inner_outward += 1; }
                }
            }
        }
        assert!(cyl_outward > 0 && cyl_inward == 0, "quiver outer wall outward={cyl_outward} inward={cyl_inward}");
        assert!(inner_inward > 0 && inner_outward == 0, "quiver inner wall inward={inner_inward} outward={inner_outward}");
        assert!(bot_down > 0 && bot_up == 0, "quiver bottom cap down={bot_down} up={bot_up}");
        assert!(floor_up > 0 && floor_down == 0, "quiver inner floor cap up={floor_up} down={floor_down}");

        let brazier = gen_ember_brazier_glb();
        let br_min_y = brazier.vertices.iter().map(|v| v.pos[1]).fold(f32::INFINITY, f32::min);
        assert!(br_min_y >= -1e-4 && br_min_y <= 1e-4, "brazier plinth must rest at y=0, got {br_min_y}");
        assert!(brazier.parts.iter().any(|p| p.name == "bowl"));
        assert!(brazier.parts.iter().any(|p| p.name == "embers"));
    }
}
