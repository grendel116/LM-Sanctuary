use crate::glb_mesh::{GlbMesh, GlbVertex, MorphTarget};
use crate::skeleton::CompiledSkeleton;
use std::f32::consts::PI;

fn jidx(skel: Option<&CompiledSkeleton>, name: &str) -> u16 {
    skel.and_then(|s| s.bone_index(name)).unwrap_or(0) as u16
}

#[inline]
fn cross3(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]
}

#[inline]
fn dot3(a: [f32; 3], b: [f32; 3]) -> f32 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

#[inline]
fn sub3(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

#[inline]
fn norm3(v: [f32; 3]) -> [f32; 3] {
    let l = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt().max(1e-6);
    [v[0] / l, v[1] / l, v[2] / l]
}

struct SculptBuf {
    vertices: Vec<GlbVertex>,
    indices: Vec<u32>,
}

impl SculptBuf {
    fn new() -> Self {
        Self {
            vertices: Vec::new(),
            indices: Vec::new(),
        }
    }

    fn build(self) -> GlbMesh {
        let mut mesh = GlbMesh {
            parts: Vec::new(),
            vertices: self.vertices,
            indices: self.indices,
            morph_targets: Vec::new(),
        };
        mesh.compute_smooth_normals_and_tangents();
        mesh
    }

    fn push_outward_tri(&mut self, a: u32, b: u32, c: u32, inside_pt: [f32; 3]) {
        let pa = self.vertices[a as usize].pos;
        let pb = self.vertices[b as usize].pos;
        let pc = self.vertices[c as usize].pos;
        let n = cross3(sub3(pb, pa), sub3(pc, pa));
        let centroid = [
            (pa[0] + pb[0] + pc[0]) / 3.0,
            (pa[1] + pb[1] + pc[1]) / 3.0,
            (pa[2] + pb[2] + pc[2]) / 3.0,
        ];
        let out = sub3(centroid, inside_pt);
        if dot3(n, out) >= 0.0 {
            self.indices.push(a);
            self.indices.push(b);
            self.indices.push(c);
        } else {
            self.indices.push(a);
            self.indices.push(c);
            self.indices.push(b);
        }
    }

    fn joint_pair(ja: u16, jb: u16, blend: f32) -> ([u16; 4], [f32; 4]) {
        let b = blend.clamp(0.0, 1.0);
        if ja == jb || b <= 1e-4 {
            ([ja, 0, 0, 0], [1.0, 0.0, 0.0, 0.0])
        } else if b >= 0.9999 {
            ([jb, 0, 0, 0], [1.0, 0.0, 0.0, 0.0])
        } else {
            ([ja, jb, 0, 0], [1.0 - b, b, 0.0, 0.0])
        }
    }

    fn blend_soft_joint(
        base_j: [u16; 4],
        base_w: [f32; 4],
        soft_j: u16,
        soft_w: f32,
    ) -> ([u16; 4], [f32; 4]) {
        if soft_j == 0 || soft_w <= 1e-3 {
            return (base_j, base_w);
        }
        let sw = soft_w.clamp(0.0, 0.86);
        let rem = 1.0 - sw;
        (
            [base_j[0], base_j[1], soft_j, 0],
            [base_w[0] * rem, base_w[1] * rem, sw, 0.0],
        )
    }

    /// Welded lofted tube with blended 2-bone skinning and guaranteed outward winding
    /// regardless of whether rings progress `+Y` or `-Y`.
    fn add_skinned_loft(
        &mut self,
        rings: &[([f32; 3], f32, f32, f32, f32, u16, u16, f32)],
        radial_segs: usize,
        cap_ends: bool,
    ) {
        if rings.len() < 2 || radial_segs < 3 {
            return;
        }
        let stride = radial_segs + 1;
        let base = self.vertices.len() as u32;
        let n_rings = rings.len();
        for (ri, &(center, rx, rz, front_scale, back_scale, ja, jb, blend)) in rings.iter().enumerate() {
            let u = ri as f32 / (n_rings - 1).max(1) as f32;
            let (joints, weights) = Self::joint_pair(ja, jb, blend);
            for si in 0..=radial_segs {
                let v = si as f32 / radial_segs as f32;
                let a = v * PI * 2.0;
                let ca = a.cos();
                let sa = a.sin();
                let z_mod = if sa >= 0.0 { front_scale } else { back_scale };
                self.vertices.push(GlbVertex {
                    pos: [
                        center[0] + ca * rx,
                        center[1],
                        center[2] + sa * rz * z_mod,
                    ],
                    uv: [u, v],
                    joints,
                    weights,
                    ..Default::default()
                });
            }
        }
        for ri in 0..(n_rings - 1) {
            let c_a = rings[ri].0;
            let c_b = rings[ri + 1].0;
            let inside = [
                (c_a[0] + c_b[0]) * 0.5,
                (c_a[1] + c_b[1]) * 0.5,
                (c_a[2] + c_b[2]) * 0.5,
            ];
            for si in 0..radial_segs {
                let i0 = base + (ri * stride + si) as u32;
                let i1 = i0 + 1;
                let i2 = i0 + stride as u32;
                let i3 = i2 + 1;
                self.push_outward_tri(i0, i2, i1, inside);
                self.push_outward_tri(i1, i2, i3, inside);
            }
        }
        if cap_ends {
            let (c0, _, _, _, _, ja0, jb0, b0) = rings[0];
            let (joints0, weights0) = Self::joint_pair(ja0, jb0, b0);
            let bot_idx = self.vertices.len() as u32;
            self.vertices.push(GlbVertex {
                pos: c0,
                uv: [0.0, 0.5],
                joints: joints0,
                weights: weights0,
                ..Default::default()
            });
            let inside0 = rings[1].0;
            for si in 0..radial_segs {
                self.push_outward_tri(bot_idx, base + si as u32, base + (si + 1) as u32, inside0);
            }

            let (cn, _, _, _, _, jan, jbn, bn) = *rings.last().unwrap();
            let (jointsn, weightsn) = Self::joint_pair(jan, jbn, bn);
            let top_idx = self.vertices.len() as u32;
            self.vertices.push(GlbVertex {
                pos: cn,
                uv: [1.0, 0.5],
                joints: jointsn,
                weights: weightsn,
                ..Default::default()
            });
            let insiden = rings[n_rings - 2].0;
            let top_ring = base + ((n_rings - 1) * stride) as u32;
            for si in 0..radial_segs {
                self.push_outward_tri(top_idx, top_ring + (si + 1) as u32, top_ring + si as u32, insiden);
            }
        }
    }

    /// Smooth C1 compactly supported dome `(1 - (d/r)^2)^2` on `|d| < r`.
    #[inline]
    fn c1_dome(d: f32, r: f32) -> f32 {
        let t = (d / r).abs();
        if t >= 1.0 {
            0.0
        } else {
            let u = 1.0 - t * t;
            u * u
        }
    }

    /// Broad hemispherical C1 dome `smoothstep(1, 0, (d/r)^2)` on `|d| < r` (no pointy cone tip).
    #[inline]
    fn round_dome(d: f32, r: f32) -> f32 {
        let t = (d / r).abs();
        if t >= 1.0 {
            0.0
        } else {
            let t2 = t * t;
            let u = 1.0 - t2;
            u * u * (1.0 + 2.0 * t2)
        }
    }

    /// Cubic Hermite smoothstep from `e0` to `e1`.
    #[inline]
    fn smoothstep(e0: f32, e1: f32, x: f32) -> f32 {
        let t = ((x - e0) / (e1 - e0)).clamp(0.0, 1.0);
        t * t * (3.0 - 2.0 * t)
    }

    /// Polynomial smooth maximum so bilateral anatomical domes merge without additive spikes.
    #[inline]
    fn smooth_max(a: f32, b: f32, k: f32) -> f32 {
        let h = (k - (a - b).abs()).max(0.0) / k.max(1e-5);
        a.max(b) + h * h * k * 0.25
    }

    /// Integrated seamless torso loft with continuous anatomical bust/pectoral and bilateral glute contours.
    fn add_sculpted_torso(
        &mut self,
        rings: &[([f32; 3], f32, f32, f32, f32, u16, u16, f32)],
        radial_segs: usize,
        female: bool,
        skel: Option<&CompiledSkeleton>,
    ) {
        if rings.len() < 2 || radial_segs < 3 {
            return;
        }
        let stride = radial_segs + 1;
        let base = self.vertices.len() as u32;
        let n_rings = rings.len();
        let j_bl = jidx(skel, "Breast.L");
        let j_br = jidx(skel, "Breast.R");
        let j_gl = jidx(skel, "Glute.L");
        let j_gr = jidx(skel, "Glute.R");
        let j_belly = jidx(skel, "Belly");

        for (ri, &(center, rx, rz, front_scale, back_scale, ja, jb, blend)) in rings.iter().enumerate() {
            let u = ri as f32 / (n_rings - 1).max(1) as f32;
            let (base_joints, base_weights) = Self::joint_pair(ja, jb, blend);
            let y = center[1];
            for si in 0..=radial_segs {
                let v = si as f32 / radial_segs as f32;
                let a = v * PI * 2.0;
                let ca = a.cos();
                let sa = a.sin();
                let z_mod = if sa >= 0.0 { front_scale } else { back_scale };
                let mut x = center[0] + ca * rx;
                let mut z = center[2] + sa * rz * z_mod;
                let mut soft_j = 0u16;
                let mut soft_w = 0.0f32;

                // Smooth spherical anatomical modulation + Gaussian-tapered CBPC soft-tissue skinning.
                // Note: at a = PI/2 + ang_from_front, cos(a) = -sin(ang) so ang < 0 is +X (Left).
                if sa > 0.02 {
                    let ang_from_front = a - PI * 0.5;
                    if female {
                        let vy_r = if y >= 1.246 { 0.092 } else { 0.068 };
                        let dy = (y - 1.246) / vy_r;
                        let lobe_l = Self::round_dome(dy.hypot((ang_from_front + 0.46) / 0.58), 1.0);
                        let lobe_r = Self::round_dome(dy.hypot((ang_from_front - 0.46) / 0.58), 1.0);
                        let lobes = Self::smooth_max(lobe_l, lobe_r, 0.12);
                        z += lobes * 0.036;
                        x += (lobe_r - lobe_l) * 0.004;
                        let b_gauss = (-((y - 1.248) / 0.042).powi(2)
                            - ((ang_from_front.abs() - 0.46) / 0.38).powi(2))
                        .exp();
                        let bw = (b_gauss * 0.56).clamp(0.0, 0.56);
                        if bw > soft_w {
                            soft_w = bw;
                            soft_j = if x >= 0.0 { j_bl } else { j_br };
                        }
                    } else {
                        let vy_r = if y >= 1.274 { 0.072 } else { 0.056 };
                        let dy = (y - 1.274) / vy_r;
                        let lobe_l = Self::round_dome(dy.hypot((ang_from_front + 0.50) / 0.64), 1.0);
                        let lobe_r = Self::round_dome(dy.hypot((ang_from_front - 0.50) / 0.64), 1.0);
                        let lobes = Self::smooth_max(lobe_l, lobe_r, 0.16);
                        z += lobes * 0.012;
                        let b_gauss = (-((y - 1.274) / 0.040).powi(2)
                            - ((ang_from_front.abs() - 0.50) / 0.40).powi(2))
                        .exp();
                        let bw = (b_gauss * 0.40).clamp(0.0, 0.40);
                        if bw > soft_w {
                            soft_w = bw;
                            soft_j = if x >= 0.0 { j_bl } else { j_br };
                        }
                    }
                    let belly_w = (Self::round_dome((y - 1.01) / 0.115, 1.0)
                        * Self::round_dome(ang_from_front / 0.78, 1.0)
                        * 0.58)
                        .clamp(0.0, 0.58);
                    if belly_w > soft_w {
                        soft_w = belly_w;
                        soft_j = j_belly;
                    }
                } else if sa < -0.02 {
                    // Note: at a = 1.5*PI + ang_from_back, cos(a) = +sin(ang) so ang > 0 is +X (Left).
                    let ang_from_back = a - PI * 1.5;
                    let vy_r = if y >= 0.868 { 0.112 } else { 0.088 };
                    let dy = (y - 0.868) / vy_r;
                    let gl_l = Self::round_dome(dy.hypot((ang_from_back - 0.46) / 0.72), 1.0);
                    let gl_r = Self::round_dome(dy.hypot((ang_from_back + 0.46) / 0.72), 1.0);
                    let cheeks = Self::smooth_max(gl_l, gl_r, 0.14);
                    // Confine sacral cleft strictly below lumbar back (y <= 0.928) so back has zero grooves
                    let cleft_y = Self::round_dome(y - 0.860, 0.068);
                    let cleft_depth = if female { 0.34 } else { 0.48 };
                    let cleft = 1.0 - cleft_depth * cleft_y * Self::round_dome(ang_from_back, 0.26);
                    let glute = cheeks * cleft;
                    z -= glute * (if female { 0.032 } else { 0.022 });
                    x += (gl_l - gl_r) * (if female { 0.004 } else { 0.002 });
                    let g_gauss = (-((y - 0.868) / 0.048).powi(2)
                        - ((ang_from_back.abs() - 0.46) / 0.42).powi(2))
                    .exp();
                    let gw = (g_gauss * 0.48).clamp(0.0, 0.48);
                    if gw > soft_w {
                        soft_w = gw;
                        soft_j = if x >= 0.0 { j_gl } else { j_gr };
                    }
                }

                let (joints, weights) = Self::blend_soft_joint(base_joints, base_weights, soft_j, soft_w);
                self.vertices.push(GlbVertex {
                    pos: [x, y, z],
                    uv: [u, v],
                    joints,
                    weights,
                    ..Default::default()
                });
            }
        }

        for ri in 0..(n_rings - 1) {
            let c_a = rings[ri].0;
            let c_b = rings[ri + 1].0;
            let inside = [
                (c_a[0] + c_b[0]) * 0.5,
                (c_a[1] + c_b[1]) * 0.5,
                (c_a[2] + c_b[2]) * 0.5,
            ];
            for si in 0..radial_segs {
                let i0 = base + (ri * stride + si) as u32;
                let i1 = i0 + 1;
                let i2 = i0 + stride as u32;
                let i3 = i2 + 1;
                self.push_outward_tri(i0, i2, i1, inside);
                self.push_outward_tri(i1, i2, i3, inside);
            }
        }

        let (c0, _, _, _, _, ja0, jb0, b0) = rings[0];
        let (joints0, weights0) = Self::joint_pair(ja0, jb0, b0);
        let bot_idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: c0,
            uv: [0.0, 0.5],
            joints: joints0,
            weights: weights0,
            ..Default::default()
        });
        for si in 0..radial_segs {
            self.push_outward_tri(bot_idx, base + si as u32, base + (si + 1) as u32, rings[1].0);
        }

        let (cn, _, _, _, _, jan, jbn, bn) = *rings.last().unwrap();
        let (jointsn, weightsn) = Self::joint_pair(jan, jbn, bn);
        let top_idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: cn,
            uv: [1.0, 0.5],
            joints: jointsn,
            weights: weightsn,
            ..Default::default()
        });
        let top_ring = base + ((n_rings - 1) * stride) as u32;
        for si in 0..radial_segs {
            self.push_outward_tri(top_idx, top_ring + (si + 1) as u32, top_ring + si as u32, rings[n_rings - 2].0);
        }
    }

    fn add_skinned_ellipsoid(
        &mut self,
        center: [f32; 3],
        radii: [f32; 3],
        stacks: usize,
        slices: usize,
        joint: u16,
    ) {
        self.add_skinned_ellipsoid_pair(center, radii, stacks, slices, joint, joint, 0.0);
    }

    fn add_skinned_ellipsoid_pair(
        &mut self,
        center: [f32; 3],
        radii: [f32; 3],
        stacks: usize,
        slices: usize,
        ja: u16,
        jb: u16,
        blend: f32,
    ) {
        let base = self.vertices.len() as u32;
        let (joints, weights) = Self::joint_pair(ja, jb, blend);
        for i in 0..=stacks {
            let v = i as f32 / stacks as f32;
            let phi = v * PI;
            for j in 0..=slices {
                let u = j as f32 / slices as f32;
                let theta = u * PI * 2.0;
                let nx = phi.sin() * theta.cos();
                let ny = phi.cos();
                let nz = phi.sin() * theta.sin();
                self.vertices.push(GlbVertex {
                    pos: [
                        center[0] + nx * radii[0],
                        center[1] + ny * radii[1],
                        center[2] + nz * radii[2],
                    ],
                    uv: [u, v],
                    joints,
                    weights,
                    ..Default::default()
                });
            }
        }
        let stride = slices + 1;
        for i in 0..stacks {
            for j in 0..slices {
                let a = base + (i * stride + j) as u32;
                let b = a + stride as u32;
                let c = b + 1;
                let d = a + 1;
                if i + 1 < stacks {
                    self.indices.extend_from_slice(&[a, c, b]);
                }
                if i > 0 {
                    self.indices.extend_from_slice(&[a, d, c]);
                }
            }
        }
    }

    /// Swept smooth anatomical tube with closed root/tip caps and guaranteed outward winding.
    fn add_skinned_strand(
        &mut self,
        nodes: &[([f32; 3], f32, f32, u16, u16, f32)],
        radial_segs: usize,
    ) {
        if nodes.len() < 2 || radial_segs < 3 {
            return;
        }
        let stride = radial_segs + 1;
        let base = self.vertices.len() as u32;
        let n_nodes = nodes.len();
        for (ni, &(pos, rx, rz, ja, jb, blend)) in nodes.iter().enumerate() {
            let u = ni as f32 / (n_nodes - 1).max(1) as f32;
            let tang = if ni == 0 {
                sub3(nodes[1].0, pos)
            } else if ni + 1 == n_nodes {
                sub3(pos, nodes[ni - 1].0)
            } else {
                sub3(nodes[ni + 1].0, nodes[ni - 1].0)
            };
            let t = norm3(tang);
            let up = if t[2].abs() > 0.85 { [1.0, 0.0, 0.0] } else { [0.0, 0.0, 1.0] };
            let axis_x = norm3(cross3(up, t));
            let axis_z = cross3(t, axis_x);
            let (joints, weights) = Self::joint_pair(ja, jb, blend);
            for si in 0..=radial_segs {
                let v = si as f32 / radial_segs as f32;
                let a = v * PI * 2.0;
                let ca = a.cos() * rx;
                let sa = a.sin() * rz;
                self.vertices.push(GlbVertex {
                    pos: [
                        pos[0] + axis_x[0] * ca + axis_z[0] * sa,
                        pos[1] + axis_x[1] * ca + axis_z[1] * sa,
                        pos[2] + axis_x[2] * ca + axis_z[2] * sa,
                    ],
                    uv: [u, v],
                    joints,
                    weights,
                    ..Default::default()
                });
            }
        }
        for ni in 0..(n_nodes - 1) {
            for si in 0..radial_segs {
                let i0 = base + (ni * stride + si) as u32;
                let i1 = i0 + 1;
                let i2 = i0 + stride as u32;
                let i3 = i2 + 1;
                // Orthonormal right-handed frame (axis_x, axis_z, t) makes [i0,i1,i2] & [i1,i3,i2] strictly outward CCW
                self.indices.extend_from_slice(&[i0, i1, i2, i1, i3, i2]);
            }
        }
        let (p0, _, _, ja0, jb0, b0) = nodes[0];
        let (joints0, weights0) = Self::joint_pair(ja0, jb0, b0);
        let root_idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: p0,
            uv: [0.0, 0.5],
            joints: joints0,
            weights: weights0,
            ..Default::default()
        });
        for si in 0..radial_segs {
            self.push_outward_tri(root_idx, base + (si + 1) as u32, base + si as u32, nodes[1].0);
        }

        let (pn, _, _, jan, jbn, bn) = *nodes.last().unwrap();
        let (jointsn, weightsn) = Self::joint_pair(jan, jbn, bn);
        let tip_idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: pn,
            uv: [1.0, 0.5],
            joints: jointsn,
            weights: weightsn,
            ..Default::default()
        });
        let tip_ring = base + ((n_nodes - 1) * stride) as u32;
        for si in 0..radial_segs {
            self.push_outward_tri(tip_idx, tip_ring + si as u32, tip_ring + (si + 1) as u32, nodes[n_nodes - 2].0);
        }
    }

    /// Flat, surface-tangent overlapping hair ribbon lock with `uv.x` along strand `0..1`
    /// and closed root/tip caps.
    fn add_hair_ribbon(
        &mut self,
        nodes: &[([f32; 3], [f32; 3], f32, f32, u16, u16, f32)],
        radial_segs: usize,
    ) {
        if nodes.len() < 2 || radial_segs < 4 {
            return;
        }
        let stride = radial_segs + 1;
        let base = self.vertices.len() as u32;
        let n_nodes = nodes.len();
        for (ni, &(pos, out_hint, half_w, half_t, ja, jb, blend)) in nodes.iter().enumerate() {
            let u = ni as f32 / (n_nodes - 1).max(1) as f32;
            let tang = if ni == 0 {
                sub3(nodes[1].0, pos)
            } else if ni + 1 == n_nodes {
                sub3(pos, nodes[ni - 1].0)
            } else {
                sub3(nodes[ni + 1].0, nodes[ni - 1].0)
            };
            let t = norm3(tang);
            let hint = norm3(out_hint);
            let side_raw = cross3(hint, t);
            let side_len2 = dot3(side_raw, side_raw);
            let side = if side_len2 > 1e-4 {
                norm3(side_raw)
            } else {
                let fb = if t[0].abs() < 0.85 { [1.0, 0.0, 0.0] } else { [0.0, 0.0, 1.0] };
                norm3(cross3(fb, t))
            };
            let norm = norm3(cross3(t, side));
            let (joints, weights) = Self::joint_pair(ja, jb, blend);
            for si in 0..=radial_segs {
                let v = si as f32 / radial_segs as f32;
                let a = v * PI * 2.0;
                let cw = a.cos() * half_w;
                let st = a.sin() * half_t;
                self.vertices.push(GlbVertex {
                    pos: [
                        pos[0] + side[0] * cw + norm[0] * st,
                        pos[1] + side[1] * cw + norm[1] * st,
                        pos[2] + side[2] * cw + norm[2] * st,
                    ],
                    uv: [u, v],
                    joints,
                    weights,
                    ..Default::default()
                });
            }
        }
        for ni in 0..(n_nodes - 1) {
            for si in 0..radial_segs {
                let i0 = base + (ni * stride + si) as u32;
                let i1 = i0 + 1;
                let i2 = i0 + stride as u32;
                let i3 = i2 + 1;
                // Orthonormal right-handed frame (axis_x, axis_z, t) makes [i0,i1,i2] & [i1,i3,i2] strictly outward CCW
                self.indices.extend_from_slice(&[i0, i1, i2, i1, i3, i2]);
            }
        }
        let (p0, _, _, _, ja0, jb0, b0) = nodes[0];
        let (joints0, weights0) = Self::joint_pair(ja0, jb0, b0);
        let root_idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: p0,
            uv: [0.0, 0.5],
            joints: joints0,
            weights: weights0,
            ..Default::default()
        });
        for si in 0..radial_segs {
            self.push_outward_tri(root_idx, base + (si + 1) as u32, base + si as u32, nodes[1].0);
        }

        let (pn, _, _, _, jan, jbn, bn) = *nodes.last().unwrap();
        let (jointsn, weightsn) = Self::joint_pair(jan, jbn, bn);
        let tip_idx = self.vertices.len() as u32;
        self.vertices.push(GlbVertex {
            pos: pn,
            uv: [1.0, 0.5],
            joints: jointsn,
            weights: weightsn,
            ..Default::default()
        });
        let tip_ring = base + ((n_nodes - 1) * stride) as u32;
        for si in 0..radial_segs {
            self.push_outward_tri(tip_idx, tip_ring + si as u32, tip_ring + (si + 1) as u32, nodes[n_nodes - 2].0);
        }
    }

    /// Continuous sculpted hair shell cap wrapping crown, temples, and back of skull down to the nape.
    fn add_hair_cap_shell(&mut self, female: bool, part_x: f32, crown_lift: f32, j_head: u16) {
        let stacks = 14usize;
        let slices = 28usize;
        let stride = slices + 1;
        let base = self.vertices.len() as u32;
        let center_inside = [0.0, 1.578, 0.0];

        for i in 0..=stacks {
            let frac = i as f32 / stacks as f32; // 0 = crown apex, 1 = hairline rim
            for j in 0..=slices {
                let u = j as f32 / slices as f32;
                let theta = u * PI * 2.0;
                let s_t = theta.sin(); // +1 front, -1 back
                let c_t = theta.cos();
                // Front hairline stays above eyes/brows; back & sides wrap down to the nape
                let front_w = s_t.max(0.0);
                let temple_dip = (-((c_t.abs() - 0.72) / 0.25).powi(2)).exp() * front_w;
                let phi_max = (0.76 - front_w * 0.37 + temple_dip * 0.14) * PI;
                let phi = frac * phi_max;
                let ny = phi.cos();
                let sin_p = phi.sin();
                let nx = sin_p * c_t;
                let nz = sin_p * s_t;

                let mut p = eval_head_point(female, ny, nx, nz);
                let part_groove = (-((p[0] - part_x) / 0.018).powi(2)).exp() * (ny.max(0.0));
                let outset = 0.011 + crown_lift * ny.max(0.0) - part_groove * 0.005;
                let dir = norm3(sub3(p, center_inside));
                // Tuck the final hairline rim slightly into the skull so no gap ever shows underneath
                let radial_off = if i == stacks { -0.003 } else { outset };
                p[0] += dir[0] * radial_off;
                p[1] += dir[1] * radial_off + (crown_lift * 0.4 * ny.max(0.0));
                p[2] += dir[2] * radial_off;

                self.vertices.push(GlbVertex {
                    pos: p,
                    uv: [frac * 0.45, u],
                    joints: [j_head, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                    ..Default::default()
                });
            }
        }
        for i in 0..stacks {
            for j in 0..slices {
                let a = base + (i * stride + j) as u32;
                let b = a + stride as u32;
                let c = b + 1;
                let d = a + 1;
                self.push_outward_tri(a, c, b, center_inside);
                self.push_outward_tri(a, d, c, center_inside);
            }
        }
    }
}

fn head_dims(female: bool) -> (f32, f32, f32, f32) {
    let rx = if female { 0.093 } else { 0.096 };
    let ry = if female { 0.122 } else { 0.122 };
    let rz = if female { 0.104 } else { 0.106 };
    let cy = if female { 1.572 } else { 1.578 };
    (rx, ry, rz, cy)
}

fn eval_head_point(female: bool, ny: f32, nx: f32, nz: f32) -> [f32; 3] {
    let (rx_base, ry_base, rz_base, center_y) = head_dims(female);
    let jaw_t = ((-ny).max(0.0)).powf(1.25);
    let width_scale = 1.0 - jaw_t * (if female { 0.24 } else { 0.28 });
    let depth_scale = 1.0 - jaw_t * (if female { 0.06 } else { 0.16 });

    let mut x = nx * rx_base * width_scale;
    let mut y = center_y + ny * ry_base;
    let mut z = nz * rz_base * depth_scale;

    if nz > 0.20 {
        if female {
            let face_plane_w = (-(ny + 0.35).powi(2) / 0.18).exp() * (-(nx).powi(2) / 0.35).exp();
            z += face_plane_w * 0.008;
        }
        let cheek_w = (-(ny + 0.18).powi(2) / 0.05).exp() * (-(nx.abs() - 0.52).powi(2) / 0.06).exp();
        z += cheek_w * 0.010;
        let eye_w = (-(ny - 0.06).powi(2) / 0.025).exp() * (-(nx.abs() - 0.36).powi(2) / 0.04).exp();
        z -= eye_w * 0.006;
        let nose_w = if female {
            (-(ny + 0.10).powi(2) / 0.032).exp() * (-(nx).powi(2) / 0.018).exp()
        } else {
            (-(ny + 0.12).powi(2) / 0.018).exp() * (-(nx).powi(2) / 0.015).exp()
        };
        z += nose_w * (if female { 0.013 } else { 0.018 });
        y -= nose_w * 0.002;
        let chin_w = (-(ny + 0.85).powi(2) / 0.04).exp() * (-(nx).powi(2) / 0.06).exp();
        z += chin_w * 0.010;
        x *= 1.0 - chin_w * 0.12;
    }
    [x, y, z]
}

fn head_front_z(female: bool, x: f32, y: f32) -> f32 {
    let (rx_base, ry_base, _, center_y) = head_dims(female);
    let ny = ((y - center_y) / ry_base).clamp(-0.96, 0.96);
    let sin_p = (1.0 - ny * ny).sqrt().max(0.08);
    let jaw_t = ((-ny).max(0.0)).powf(1.25);
    let width_scale = 1.0 - jaw_t * (if female { 0.24 } else { 0.28 });
    let nx = (x / (rx_base * width_scale)).clamp(-sin_p * 0.96, sin_p * 0.96);
    let nz = (sin_p * sin_p - nx * nx).max(0.001).sqrt();
    eval_head_point(female, ny, nx, nz)[2]
}

#[derive(Clone, Copy)]
struct PhysiqueMorphParams {
    hip_w: f32,
    glute_proj: f32,
    waist_w: f32,
    belly_proj: f32,
    chest_w: f32,
    bust_proj: f32,
    bust_sag: f32,
    thigh_rad: f32,
    arm_rad: f32,
}

/// Smooth spherical C1 anatomical regional morphing using explicit part ranges (`torso_end`, `arms_end`)
/// so limbs scale around their own bone axes with hands and feet locked to `Hand.L/R` and `Foot.L/R`,
/// while sculpting broad rounded bilateral glutes, hip-to-thigh flow, waist taper, belly, and bust/pecs.
fn build_physique_morph_delta(
    verts: &[GlbVertex],
    female: bool,
    p: PhysiqueMorphParams,
    torso_end: usize,
    arms_end: usize,
) -> Vec<[f32; 3]> {
    let sh_x = if female { 0.158f32 } else { 0.188f32 };
    let hip_x = if female { 0.095f32 } else { 0.092f32 };

    verts
        .iter()
        .enumerate()
        .map(|(idx, v)| {
            let [x, y, z] = v.pos;
            let ax = x.abs();
            let sx = if x >= 0.0 { 1.0f32 } else { -1.0f32 };

            // 1. Arms (`torso_end..arms_end`): radial scaling around arm bone axis + chest-width shoulder tracking
            if idx >= torso_end && idx < arms_end {
                let wrist_fade = SculptBuf::smoothstep(0.83, 0.93, y);
                let sh_fade = SculptBuf::smoothstep(sh_x - 0.020, sh_x + 0.018, ax)
                    * (1.0 - SculptBuf::smoothstep(1.33, 1.37, y));
                let k = (p.arm_rad - 1.0) * wrist_fade * sh_fade;
                let arm_cx = sx * (sh_x + 0.030);
                let arm_cz = 0.008;
                let lat_shift = sx * ax.min(sh_x + 0.028) * (p.chest_w - 1.0) * SculptBuf::smoothstep(0.88, 1.18, y);
                return [(x - arm_cx) * k + lat_shift, 0.0, (z - arm_cz) * k];
            }

            // 2. Legs (`arms_end..`): radial scaling around leg axis; feet locked, tucked top rings damped
            if idx >= arms_end {
                let ankle_fade = SculptBuf::smoothstep(0.12, 0.27, y);
                let upper_tuck = 1.0 - SculptBuf::smoothstep(0.85, 0.92, y);
                let upper_thigh_boost = SculptBuf::round_dome(y - 0.75, 0.16);
                let calf_boost = SculptBuf::round_dome(y - 0.355, 0.115) * 0.50;
                let k_rad = (p.thigh_rad - 1.0)
                    * ankle_fade
                    * upper_tuck
                    * (0.68 + 0.50 * upper_thigh_boost + calf_boost);
                let leg_cx = sx * hip_x;
                let inner_damp = 1.0 - 0.28 * SculptBuf::smoothstep(hip_x + 0.02, hip_x - 0.02, ax);
                let mut dx = (x - leg_cx) * k_rad * inner_damp;
                let mut dz = z * k_rad;
                let hip_track = SculptBuf::smoothstep(0.74, 0.90, y);
                dx += sx * hip_x * (p.hip_w - 1.0) * 0.32 * hip_track;
                if z < 0.0 {
                    let fold = SculptBuf::round_dome(y - 0.815, 0.085) * ((-z) / 0.082).clamp(0.0, 1.0);
                    dz -= p.glute_proj * 0.014 * fold;
                }
                return [dx, 0.0, dz];
            }

            // 3. Torso (`0..torso_end`): monotonic C1 hip->waist->chest lateral scaling + rounded anatomical contours
            let neck_guard = 1.0 - SculptBuf::smoothstep(1.34, 1.40, y);
            if neck_guard <= 1e-4 {
                return [0.0, 0.0, 0.0];
            }

            let lat_scale = if y <= 1.045 {
                let t = SculptBuf::smoothstep(0.885, 1.045, y);
                p.hip_w + (p.waist_w - p.hip_w) * t
            } else {
                let t = SculptBuf::smoothstep(1.045, 1.260, y);
                p.waist_w + (p.chest_w - p.waist_w) * t
            };

            let mut dx = x * (lat_scale - 1.0) * neck_guard;
            let mut dy = 0.0f32;
            let mut dz = z * ((lat_scale - 1.0) * 0.45) * neck_guard;

            // Posterior bilateral rounded glute cheeks (-Z), keeping sacral cleft strictly below lumbar back
            if z < -0.004 {
                let glute_r = if y >= 0.868 { 0.112 } else { 0.088 };
                let cheek_cx = if female { 0.068 } else { 0.064 };
                let cheek_rx = if female { 0.095 } else { 0.088 };
                let d_glute = ((y - 0.868) / glute_r).hypot((ax - cheek_cx) / cheek_rx);
                let glute_dome = SculptBuf::round_dome(d_glute, 1.0);
                let broad_y = SculptBuf::round_dome(y - 0.868, glute_r);
                let cleft_y = SculptBuf::round_dome(y - 0.860, 0.068);
                let cleft_damp = 1.0 - 0.10 * cleft_y * SculptBuf::round_dome(ax, 0.038);
                let back_fac = SculptBuf::smoothstep(-0.005, -0.085, z);
                let g_amt = p.glute_proj * (0.52 * broad_y + 0.48 * glute_dome) * cleft_damp * back_fac * neck_guard;
                dz -= g_amt * 0.026;
                dy -= g_amt.max(0.0) * 0.003 * SculptBuf::smoothstep(0.87, 0.80, y);
                dx += sx * g_amt * 0.010 * glute_dome;
            }

            // Anterior lower-abdomen / belly curve (+Z)
            if z > 0.008 {
                let belly_y = SculptBuf::round_dome(y - 1.00, 0.115);
                let mid_x = SculptBuf::c1_dome(ax, 0.135);
                let front_fac = SculptBuf::smoothstep(0.008, 0.088, z);
                let b_amt = p.belly_proj * belly_y * mid_x * front_fac * neck_guard;
                dz += b_amt * 0.032;
                dy -= b_amt.max(0.0) * 0.006;
            }

            // Bust / Pectoral 2D rounded dual-lobe projection without excessive static underbust droop
            if z > 0.010 {
                let bust_cy = if female { 1.246 } else { 1.274 };
                let bust_r = if y >= bust_cy {
                    if female { 0.092 } else { 0.072 }
                } else if female {
                    0.068
                } else {
                    0.058
                };
                let lobe_cx = if female { 0.066 } else { 0.076 };
                let lobe_rx = if female { 0.082 } else { 0.088 };
                let d_bust = ((y - bust_cy) / bust_r).hypot((ax - lobe_cx) / lobe_rx);
                let lobe_dome = SculptBuf::round_dome(d_bust, 1.0);
                let broad_y = SculptBuf::round_dome(y - bust_cy, bust_r);
                let front_fac = SculptBuf::smoothstep(0.010, 0.090, z);
                let lobe_w = (0.24 * broad_y + 0.76 * lobe_dome) * front_fac * neck_guard;
                dz += p.bust_proj * lobe_w * (if female { 0.038 } else { 0.012 });
                dx += sx * p.bust_proj * lobe_w * (if female { 0.012 } else { 0.006 }) * lobe_dome;
                let lower_pole = SculptBuf::smoothstep(bust_cy + 0.03, bust_cy - 0.05, y);
                dy -= p.bust_sag * lobe_w * (0.45 + 0.55 * lower_pole) * (if female { 0.008 } else { 0.002 });
            }

            [dx, dy, dz]
        })
        .collect()
}

fn female_physique_morph_specs() -> &'static [(&'static str, PhysiqueMorphParams)] {
    &[
        (
            "Petite",
            PhysiqueMorphParams { hip_w: 0.91, glute_proj: -0.25, waist_w: 0.89, belly_proj: -0.15, chest_w: 0.92, bust_proj: -0.35, bust_sag: 0.0, thigh_rad: 0.90, arm_rad: 0.90 },
        ),
        (
            "Regular",
            PhysiqueMorphParams { hip_w: 0.98, glute_proj: 0.20, waist_w: 0.94, belly_proj: -0.02, chest_w: 1.01, bust_proj: 0.175, bust_sag: 0.085, thigh_rad: 0.995, arm_rad: 0.98 },
        ),
        (
            "Athletic",
            PhysiqueMorphParams { hip_w: 1.06, glute_proj: 0.58, waist_w: 0.98, belly_proj: 0.04, chest_w: 1.08, bust_proj: 0.52, bust_sag: 0.28, thigh_rad: 1.10, arm_rad: 1.07 },
        ),
        (
            "Chubby",
            PhysiqueMorphParams { hip_w: 1.18, glute_proj: 1.05, waist_w: 1.18, belly_proj: 1.10, chest_w: 1.15, bust_proj: 1.05, bust_sag: 0.78, thigh_rad: 1.22, arm_rad: 1.18 },
        ),
        (
            "Lusty",
            PhysiqueMorphParams { hip_w: 1.04, glute_proj: 0.55, waist_w: 0.93, belly_proj: 0.05, chest_w: 1.04, bust_proj: 0.62, bust_sag: 0.32, thigh_rad: 1.05, arm_rad: 0.98 },
        ),
        (
            "Luscious",
            PhysiqueMorphParams { hip_w: 1.17, glute_proj: 1.25, waist_w: 0.95, belly_proj: 0.22, chest_w: 1.14, bust_proj: 1.35, bust_sag: 0.92, thigh_rad: 1.18, arm_rad: 1.05 },
        ),
    ]
}

fn male_physique_morph_specs() -> &'static [(&'static str, PhysiqueMorphParams)] {
    &[
        (
            "Small",
            PhysiqueMorphParams { hip_w: 0.93, glute_proj: -0.15, waist_w: 0.91, belly_proj: -0.10, chest_w: 0.93, bust_proj: -0.15, bust_sag: 0.0, thigh_rad: 0.91, arm_rad: 0.90 },
        ),
        (
            "Regular",
            PhysiqueMorphParams { hip_w: 0.995, glute_proj: 0.225, waist_w: 0.96, belly_proj: -0.01, chest_w: 1.045, bust_proj: 0.335, bust_sag: 0.045, thigh_rad: 1.025, arm_rad: 1.03 },
        ),
        (
            "Muscular",
            PhysiqueMorphParams { hip_w: 1.05, glute_proj: 0.62, waist_w: 1.00, belly_proj: 0.0, chest_w: 1.18, bust_proj: 0.92, bust_sag: 0.14, thigh_rad: 1.18, arm_rad: 1.20 },
        ),
        (
            "Large",
            PhysiqueMorphParams { hip_w: 1.14, glute_proj: 0.82, waist_w: 1.18, belly_proj: 1.15, chest_w: 1.19, bust_proj: 0.85, bust_sag: 0.42, thigh_rad: 1.20, arm_rad: 1.18 },
        ),
        (
            "Toned",
            PhysiqueMorphParams { hip_w: 1.02, glute_proj: 0.42, waist_w: 0.95, belly_proj: -0.05, chest_w: 1.10, bust_proj: 0.55, bust_sag: 0.08, thigh_rad: 1.08, arm_rad: 1.08 },
        ),
        (
            "Heroic",
            PhysiqueMorphParams { hip_w: 1.09, glute_proj: 0.88, waist_w: 0.98, belly_proj: 0.08, chest_w: 1.24, bust_proj: 1.15, bust_sag: 0.20, thigh_rad: 1.22, arm_rad: 1.24 },
        ),
    ]
}

/// Clean-room anime-stylized smooth humanoid body (`female` or naked `male` with sculpted anatomy).
pub fn gen_stylized_humanoid_body_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_pelv = jidx(skel, "Pelvis");
    let j_sp0 = jidx(skel, "Spine0");
    let j_sp1 = jidx(skel, "Spine1");
    let j_chest = jidx(skel, "Chest");
    let j_neck = jidx(skel, "Neck");

    let (hip_w, waist_w, chest_w, chest_d) = if female {
        (0.168, 0.106, 0.146, 0.106)
    } else {
        (0.148, 0.128, 0.175, 0.118)
    };
    let pelv_d = if female { 0.098 } else { 0.094 };
    let bk = if female { 1.03 } else { 1.01 };
    let fr_hi = if female { 1.03 } else { 1.00 };
    let fr_mid = if female { 1.04 } else { 1.01 };
    let lerp = |a: f32, b: f32, t: f32| a + (b - a) * t;

    // Dense 25-ring monotonic seamless torso (48 radial segs) with clean waist taper and lumbar curve
    b.add_sculpted_torso(
        &[
            ([0.0, 0.788, -0.002], 0.056, 0.060, 0.94, 1.01, j_pelv, j_pelv, 0.0),
            ([0.0, 0.808, -0.005], hip_w * 0.72, 0.084, 0.94, 1.02, j_pelv, j_pelv, 0.0),
            ([0.0, 0.830, -0.007], hip_w * 0.88, 0.092, 0.95, 1.02, j_pelv, j_pelv, 0.0),
            ([0.0, 0.855, -0.008], hip_w * 0.96, pelv_d * 0.99, 0.95, bk, j_pelv, j_pelv, 0.0),
            ([0.0, 0.880, -0.007], hip_w, pelv_d, 0.95, bk, j_pelv, j_pelv, 0.0),
            ([0.0, 0.908, -0.005], hip_w * 0.99, pelv_d * 0.98, 0.95, bk, j_pelv, j_sp0, 0.12),
            ([0.0, 0.938, -0.002], lerp(hip_w, waist_w, 0.16), pelv_d * 0.95, 0.95, 1.02, j_pelv, j_sp0, 0.25),
            ([0.0, 0.970, 0.002], lerp(hip_w, waist_w, 0.46), 0.090, 0.95, 1.01, j_pelv, j_sp0, 0.45),
            ([0.0, 1.006, 0.004], lerp(hip_w, waist_w, 0.80), 0.087, 0.96, 1.00, j_sp0, j_sp1, 0.20),
            ([0.0, 1.045, 0.005], waist_w, 0.086, 0.96, 1.00, j_sp0, j_sp1, 0.38),
            ([0.0, 1.085, 0.004], lerp(waist_w, chest_w, 0.18), 0.089, 0.97, 1.01, j_sp1, j_chest, 0.25),
            ([0.0, 1.125, 0.004], lerp(waist_w, chest_w, 0.42), 0.093, 0.99, 1.02, j_sp1, j_chest, 0.42),
            ([0.0, 1.160, 0.003], lerp(waist_w, chest_w, 0.65), chest_d * 0.90, 1.00, 1.02, j_sp1, j_chest, 0.72),
            ([0.0, 1.192, 0.003], lerp(waist_w, chest_w, 0.82), chest_d * 0.95, fr_hi, 1.02, j_chest, j_chest, 0.0),
            ([0.0, 1.220, 0.002], lerp(waist_w, chest_w, 0.92), chest_d * 0.99, fr_mid, 1.02, j_chest, j_chest, 0.0),
            ([0.0, 1.246, 0.002], lerp(waist_w, chest_w, 0.97), chest_d * 1.01, fr_mid, 1.02, j_chest, j_chest, 0.0),
            ([0.0, 1.272, 0.001], chest_w, chest_d * 1.00, fr_mid, 1.01, j_chest, j_chest, 0.0),
            ([0.0, 1.298, 0.0], chest_w, chest_d * 0.98, fr_hi, 1.00, j_chest, j_chest, 0.0),
            ([0.0, 1.326, -0.001], chest_w * 0.97, chest_d * 0.93, 1.00, 1.00, j_chest, j_chest, 0.0),
            ([0.0, 1.356, -0.003], chest_w * 0.88, 0.090, 0.98, 1.00, j_chest, j_neck, 0.22),
            ([0.0, 1.385, -0.002], chest_w * 0.54, 0.068, 0.99, 1.00, j_chest, j_neck, 0.60),
            ([0.0, 1.412, 0.0], 0.056, 0.053, 1.0, 1.0, j_neck, j_neck, 0.0),
            ([0.0, 1.445, 0.002], 0.050, 0.049, 1.0, 1.0, j_neck, j_neck, 0.0),
            ([0.0, 1.480, 0.004], 0.047, 0.047, 1.0, 1.0, j_neck, j_neck, 0.0),
            ([0.0, 1.495, 0.004], 0.045, 0.045, 1.0, 1.0, j_neck, j_neck, 0.0),
        ],
        48,
        female,
        skel,
    );
    let torso_end = b.vertices.len();

    // Swept orthonormal arms anchored inside Chest (`sh_x - 0.068`) with consistent CCW outward winding
    for (side, sx) in [("L", 1.0f32), ("R", -1.0f32)] {
        let j_clav = jidx(skel, &format!("Clavicle.{side}"));
        let j_ua = jidx(skel, &format!("UpperArm.{side}"));
        let j_fa = jidx(skel, &format!("Forearm.{side}"));
        let j_hd = jidx(skel, &format!("Hand.{side}"));
        let sh_x = if female { 0.158 } else { 0.188 };
        let r_arm = if female { 1.0 } else { 1.14 };

        b.add_skinned_strand(
            &[
                ([sx * (sh_x - 0.068), 1.316, -0.004], 0.044 * r_arm, 0.044 * r_arm, j_chest, j_clav, 0.20),
                ([sx * (sh_x - 0.032), 1.324, -0.002], 0.045 * r_arm, 0.045 * r_arm, j_chest, j_clav, 0.50),
                ([sx * (sh_x - 0.002), 1.318, -0.001], 0.045 * r_arm, 0.044 * r_arm, j_clav, j_ua, 0.45),
                ([sx * (sh_x + 0.020), 1.298, 0.0], 0.044 * r_arm, 0.043 * r_arm, j_clav, j_ua, 0.78),
                ([sx * (sh_x + 0.031), 1.268, 0.0], 0.041 * r_arm, 0.041 * r_arm, j_ua, j_ua, 0.0),
                ([sx * (sh_x + 0.032), 1.230, 0.0], 0.039 * r_arm, 0.039 * r_arm, j_ua, j_ua, 0.0),
                ([sx * (sh_x + 0.032), 1.175, 0.0], 0.037 * r_arm, 0.038 * r_arm, j_ua, j_ua, 0.0),
                ([sx * (sh_x + 0.032), 1.095, 0.003], 0.035 * r_arm, 0.035 * r_arm, j_ua, j_fa, 0.35),
                ([sx * (sh_x + 0.033), 1.040, 0.008], 0.035 * r_arm, 0.035 * r_arm, j_ua, j_fa, 0.65),
                ([sx * (sh_x + 0.034), 0.960, 0.014], 0.033 * r_arm, 0.033 * r_arm, j_fa, j_fa, 0.0),
                ([sx * (sh_x + 0.035), 0.890, 0.019], 0.028 * r_arm, 0.027 * r_arm, j_fa, j_hd, 0.25),
                ([sx * (sh_x + 0.035), 0.840, 0.022], 0.023 * r_arm, 0.022 * r_arm, j_fa, j_hd, 0.58),
                ([sx * (sh_x + 0.035), 0.795, 0.025], 0.022 * r_arm, 0.031 * r_arm, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.034), 0.755, 0.027], 0.019 * r_arm, 0.029 * r_arm, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.032), 0.720, 0.028], 0.013 * r_arm, 0.023 * r_arm, j_hd, j_hd, 0.0),
            ],
            20,
        );
        b.add_skinned_strand(
            &[
                ([sx * (sh_x + 0.026), 0.785, 0.044], 0.011, 0.011, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.018), 0.755, 0.058], 0.009, 0.009, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.014), 0.738, 0.064], 0.005, 0.005, j_hd, j_hd, 0.0),
            ],
            12,
        );
    }
    let arms_end = b.vertices.len();

    // Welded continuous legs tucked smoothly into pelvis & contoured feet (`y = 0.0..0.92`)
    for (side, sx) in [("L", 1.0f32), ("R", -1.0f32)] {
        let j_th = jidx(skel, &format!("Thigh.{side}"));
        let j_cf = jidx(skel, &format!("Calf.{side}"));
        let j_ft = jidx(skel, &format!("Foot.{side}"));
        let hip_x = if female { 0.095 } else { 0.092 };
        let th_r = if female { 0.082 } else { 0.078 };

        let leg_start = b.vertices.len();
        b.add_skinned_loft(
            &[
                ([sx * (hip_x * 0.62), 0.920, -0.008], 0.030, 0.032, 0.95, 1.00, j_pelv, j_th, 0.25),
                ([sx * (hip_x * 0.80), 0.885, -0.006], 0.054, 0.060, 0.95, 1.02, j_pelv, j_th, 0.50),
                ([sx * (hip_x * 0.90), 0.848, -0.004], th_r * 0.82, th_r * 0.90, 0.96, 1.05, j_pelv, j_th, 0.72),
                ([sx * (hip_x * 0.95), 0.812, -0.002], th_r * 0.90, th_r * 0.95, 0.98, 1.08, j_th, j_th, 0.0),
                ([sx * hip_x, 0.760, 0.001], th_r * 0.91, th_r * 0.95, 1.0, 1.05, j_th, j_th, 0.0),
                ([sx * hip_x, 0.680, 0.004], th_r * 0.86, th_r * 0.88, 1.0, 1.01, j_th, j_th, 0.0),
                ([sx * hip_x, 0.615, 0.005], 0.063, 0.064, 1.0, 1.0, j_th, j_th, 0.0),
                ([sx * hip_x, 0.540, 0.005], 0.055, 0.056, 1.0, 1.0, j_th, j_cf, 0.25),
                ([sx * hip_x, 0.485, 0.004], 0.051, 0.052, 1.0, 1.0, j_th, j_cf, 0.55),
                ([sx * hip_x, 0.420, -0.002], 0.052, 0.054, 0.97, 1.10, j_cf, j_cf, 0.0),
                ([sx * hip_x, 0.345, -0.006], 0.053, 0.056, 0.95, 1.14, j_cf, j_cf, 0.0),
                ([sx * hip_x, 0.255, -0.005], 0.044, 0.046, 0.98, 1.06, j_cf, j_cf, 0.0),
                ([sx * hip_x, 0.165, -0.004], 0.036, 0.038, 1.0, 1.0, j_cf, j_ft, 0.35),
                ([sx * hip_x, 0.110, 0.0], 0.034, 0.038, 1.0, 1.0, j_cf, j_ft, 0.70),
                ([sx * hip_x, 0.058, 0.008], 0.035, 0.045, 1.0, 1.0, j_ft, j_ft, 0.0),
                ([sx * hip_x, 0.022, 0.024], 0.039, 0.068, 1.18, 0.82, j_ft, j_ft, 0.0),
                ([sx * hip_x, 0.005, 0.035], 0.041, 0.084, 1.24, 0.76, j_ft, j_ft, 0.0),
            ],
            24,
            true,
        );
        let j_th_soft = jidx(skel, &format!("ThighSoft.{side}"));
        if j_th_soft != 0 {
            for v in &mut b.vertices[leg_start..] {
                if v.pos[1] >= 0.60 && v.pos[1] <= 0.87 {
                    let dy = (v.pos[1] - 0.74) / 0.12;
                    let back_w = ((-v.pos[2]).max(0.0) / th_r).clamp(0.0, 1.0);
                    let med_w = (1.0 - (v.pos[0].abs() / (hip_x + th_r)).clamp(0.0, 1.0)) * 0.55;
                    let sw = ((-dy * dy).exp() * (back_w * 0.58 + med_w * 0.42)).clamp(0.0, 0.58);
                    if sw > 0.02 {
                        let (nj, nw) = SculptBuf::blend_soft_joint(v.joints, v.weights, j_th_soft, sw);
                        v.joints = nj;
                        v.weights = nw;
                    }
                }
            }
        }
        b.add_skinned_ellipsoid([sx * hip_x, 0.024, 0.078], [0.042, 0.024, 0.068], 10, 16, j_ft);
    }

    let mut mesh = b.build();
    let specs: &[(&str, PhysiqueMorphParams)] = if female {
        female_physique_morph_specs()
    } else {
        male_physique_morph_specs()
    };

    for &(name, params) in specs {
        mesh.morph_targets.push(MorphTarget {
            name: name.to_string(),
            pos_deltas: build_physique_morph_delta(&mesh.vertices, female, params, torso_end, arms_end),
        });
    }
    mesh
}

pub fn gen_stylized_humanoid_genitals_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_pelv = jidx(skel, "Pelvis");
    let j_scr = jidx(skel, "Scrotum");
    let j_a1 = jidx(skel, "Anatomy.1");
    let j_a2 = jidx(skel, "Anatomy.2");
    let j_a3 = jidx(skel, "Anatomy.3");
    b.add_skinned_ellipsoid_pair([0.0, 0.818, 0.072], [0.030, 0.028, 0.026], 6, 10, j_pelv, j_scr, 0.82);
    b.add_skinned_strand(
        &[
            ([0.0, 0.855, 0.082], 0.017, 0.017, j_pelv, j_a1, 0.65),
            ([0.0, 0.835, 0.112], 0.016, 0.016, j_a1, j_a2, 0.45),
            ([0.0, 0.805, 0.128], 0.016, 0.016, j_a1, j_a2, 0.85),
            ([0.0, 0.785, 0.132], 0.018, 0.018, j_a2, j_a3, 0.65),
            ([0.0, 0.768, 0.130], 0.007, 0.007, j_a3, j_a3, 0.0),
        ],
        10,
    );
    let mut mesh = b.build();
    for &(name, p) in male_physique_morph_specs() {
        mesh.morph_targets.push(MorphTarget {
            name: name.to_string(),
            pos_deltas: mesh
                .vertices
                .iter()
                .map(|v| [v.pos[0] * (p.hip_w - 1.0), 0.0, v.pos[2] * (p.hip_w - 1.0) * 0.65])
                .collect(),
        });
    }
    mesh
}

/// Smooth stylized anime head with outward winding, tapered jaw, nose tip, and male ears.
pub fn gen_stylized_head_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_neck = jidx(skel, "Neck");
    let j_head = jidx(skel, "Head");

    b.add_skinned_loft(
        &[
            ([0.0, 1.40, 0.0], 0.050, 0.050, 1.0, 1.0, j_neck, j_neck, 0.0),
            ([0.0, 1.46, 0.004], 0.045, 0.045, 1.0, 1.0, j_neck, j_head, 0.45),
            ([0.0, 1.50, 0.005], 0.042, 0.044, 1.0, 1.0, j_head, j_head, 0.0),
        ],
        16,
        false,
    );

    let stacks = 24usize;
    let slices = 28usize;
    let base = b.vertices.len() as u32;
    for i in 0..=stacks {
        let v = i as f32 / stacks as f32;
        let phi = v * PI;
        let ny = phi.cos();
        let sin_p = phi.sin();
        for j in 0..=slices {
            let u = j as f32 / slices as f32;
            let theta = u * PI * 2.0;
            let nx = sin_p * theta.cos();
            let nz = sin_p * theta.sin();
            let pos = eval_head_point(female, ny, nx, nz);
            b.vertices.push(GlbVertex {
                pos,
                uv: [0.5 + nx * 0.38, 0.5 - ny * 0.38],
                joints: [j_head, 0, 0, 0],
                weights: [1.0, 0.0, 0.0, 0.0],
                ..Default::default()
            });
        }
    }
    let stride = slices + 1;
    let center_inside = [0.0, 1.578, 0.0];
    for i in 0..stacks {
        for j in 0..slices {
            let a = base + (i * stride + j) as u32;
            let c_b = a + stride as u32;
            let c = c_b + 1;
            let d = a + 1;
            b.push_outward_tri(a, c, c_b, center_inside);
            b.push_outward_tri(a, d, c, center_inside);
        }
    }

    if female {
        for sx in [-1.0f32, 1.0] {
            b.add_skinned_ellipsoid([sx * 0.088, 1.568, -0.006], [0.010, 0.022, 0.014], 6, 10, j_head);
        }
    } else {
        for sx in [-1.0f32, 1.0] {
            b.add_skinned_ellipsoid([sx * 0.094, 1.572, -0.006], [0.012, 0.026, 0.016], 6, 10, j_head);
        }
    }

    let mut mesh = b.build();
    if female {
        for v in &mut mesh.vertices {
            if v.pos[1] > 1.45 && v.pos[1] < 1.59 && v.pos[2] > 0.010 {
                let y_w = ((1.59 - v.pos[1]) / 0.025).clamp(0.0, 1.0);
                let front_w = (((v.pos[2] - 0.010) / 0.045).clamp(0.0, 1.0)) * y_w;
                let target_n = norm3([
                    v.norm[0] * 0.65,
                    v.norm[1].clamp(-0.08, 0.30) * 0.35,
                    v.norm[2].max(0.70) + 0.35,
                ]);
                let mix = front_w * 0.88;
                v.norm = norm3([
                    v.norm[0] * (1.0 - mix) + target_n[0] * mix,
                    v.norm[1] * (1.0 - mix) + target_n[1] * mix,
                    v.norm[2] * (1.0 - mix) + target_n[2] * mix,
                ]);
                let t3 = [v.tangent[0], v.tangent[1], v.tangent[2]];
                let d = dot3(t3, v.norm);
                let ortho = norm3([t3[0] - v.norm[0] * d, t3[1] - v.norm[1] * d, t3[2] - v.norm[2] * d]);
                v.tangent = [ortho[0], ortho[1], ortho[2], v.tangent[3]];
            }
        }
    }
    mesh
}

fn push_curved_face_card(
    b: &mut SculptBuf,
    female: bool,
    j_head: u16,
    x_center: f32,
    y_center: f32,
    half_w: f32,
    half_h: f32,
    z_offset: f32,
    gx: usize,
    gy: usize,
    flip_u: bool,
) {
    let base = b.vertices.len() as u32;
    for iy in 0..=gy {
        let v_grid = iy as f32 / gy as f32;
        let dy = 1.0 - 2.0 * v_grid;
        let y = y_center + dy * half_h;
        for ix in 0..=gx {
            let u_grid = ix as f32 / gx as f32;
            let dx = 2.0 * u_grid - 1.0;
            let x = x_center + dx * half_w;
            let z = head_front_z(female, x, y) + z_offset;
            let u = if flip_u { 1.0 - u_grid } else { u_grid };
            b.vertices.push(GlbVertex {
                pos: [x, y, z],
                uv: [u, v_grid],
                joints: [j_head, 0, 0, 0],
                weights: [1.0, 0.0, 0.0, 0.0],
                ..Default::default()
            });
        }
    }
    let stride = gx + 1;
    let inside = [x_center, y_center, 0.02];
    for iy in 0..gy {
        for ix in 0..gx {
            let a = base + (iy * stride + ix) as u32;
            let c_b = a + stride as u32;
            let c = c_b + 1;
            let d = a + 1;
            b.push_outward_tri(a, c_b, c, inside);
            b.push_outward_tri(a, c, d, inside);
        }
    }
}

/// Curved 2D eye + eyelash decal cards conformed to the head surface.
pub fn gen_stylized_eyes_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let eye_x = if female { 0.037 } else { 0.035 };
    let eye_y = if female { 1.585 } else { 1.588 };
    let half_w = if female { 0.031 } else { 0.025 };
    let half_h = if female { 0.022 } else { 0.017 };

    for sx in [-1.0f32, 1.0] {
        push_curved_face_card(
            &mut b,
            female,
            j_head,
            sx * eye_x,
            eye_y,
            half_w,
            half_h,
            0.0024,
            8,
            6,
            sx < 0.0,
        );
    }
    b.build()
}

/// Sculpted 3D dark upper eyelash arches conformed flush above the almond eyes.
pub fn gen_stylized_lashes_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let eye_x = if female { 0.035 } else { 0.034 };
    let eye_y = if female { 1.584 } else { 1.588 };
    let eye_w = if female { 0.023 } else { 0.020 };
    let eye_h = if female { 0.017 } else { 0.0135 };
    let thick = if female { 0.0038 } else { 0.0026 };

    for sx in [-1.0f32, 1.0] {
        let mut pts = Vec::new();
        let steps = [-0.95f32, -0.45, 0.0, 0.45, 0.95];
        for &dx in &steps {
            let arch = (1.0 - 0.92 * dx * dx).max(0.0).powf(0.65);
            let cat_tilt = (if female { 0.0030 } else { 0.0010 }) * sx * dx;
            let x = sx * eye_x + dx * eye_w;
            let y = eye_y + eye_h * arch + cat_tilt + 0.0012;
            let z = head_front_z(female, x, y) + 0.0032;
            let taper = 0.65 + 0.45 * (1.0 - dx * dx);
            pts.push(([x, y, z], thick * taper, thick * 0.85 * taper, j_head, j_head, 0.0));
        }
        if female {
            let fx = sx * (eye_x + eye_w + 0.007);
            let fy = eye_y + 0.008;
            let fz = head_front_z(female, fx, fy) + 0.0028;
            pts.push(([fx, fy, fz], thick * 0.35, thick * 0.35, j_head, j_head, 0.0));
        }
        b.add_skinned_strand(&pts, 6);
    }
    b.build()
}

/// Curved 2D brow decal cards conformed to the head surface.
pub fn gen_stylized_brows_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let brow_x = if female { 0.038 } else { 0.036 };
    let brow_y = if female { 1.616 } else { 1.615 };
    let half_w = if female { 0.028 } else { 0.026 };

    for sx in [-1.0f32, 1.0] {
        push_curved_face_card(
            &mut b,
            female,
            j_head,
            sx * brow_x,
            brow_y,
            half_w,
            0.011,
            0.0026,
            8,
            4,
            sx < 0.0,
        );
    }
    b.build()
}

/// Centered curved 2D mouth decal card conformed to the head surface.
pub fn gen_stylized_mouth_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let mouth_y = if female { 1.526 } else { 1.525 };
    let half_w = if female { 0.024 } else { 0.025 };
    let half_h = if female { 0.013 } else { 0.012 };

    push_curved_face_card(
        &mut b,
        female,
        j_head,
        0.0,
        mouth_y,
        half_w,
        half_h,
        0.0024,
        8,
        4,
        false,
    );
    b.build()
}

/// Sebile's long pointed upward-swept fae/elven ears.
pub fn gen_sebile_elven_ears_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    for sx in [-1.0f32, 1.0] {
        b.add_skinned_strand(
            &[
                ([sx * 0.084, 1.576, -0.004], 0.014, 0.020, j_head, j_head, 0.0),
                ([sx * 0.118, 1.592, -0.016], 0.011, 0.016, j_head, j_head, 0.0),
                ([sx * 0.155, 1.612, -0.030], 0.007, 0.011, j_head, j_head, 0.0),
                ([sx * 0.188, 1.628, -0.042], 0.0025, 0.003, j_head, j_head, 0.0),
            ],
            8,
        );
    }
    b.build()
}

/// Sebile's sleek center-parted ice-platinum long hair (full cranial shell + wide flat ribbon locks).
pub fn gen_sebile_long_hair_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let j_fl1 = jidx(skel, "HairFront.L.1");
    let j_fl2 = jidx(skel, "HairFront.L.2");
    let j_fl3 = jidx(skel, "HairFront.L.3");
    let j_fr1 = jidx(skel, "HairFront.R.1");
    let j_fr2 = jidx(skel, "HairFront.R.2");
    let j_fr3 = jidx(skel, "HairFront.R.3");
    let j_sl1 = jidx(skel, "HairSide.L.1");
    let j_sl2 = jidx(skel, "HairSide.L.2");
    let j_sl3 = jidx(skel, "HairSide.L.3");
    let j_sr1 = jidx(skel, "HairSide.R.1");
    let j_sr2 = jidx(skel, "HairSide.R.2");
    let j_sr3 = jidx(skel, "HairSide.R.3");
    let j_bk1 = jidx(skel, "HairBack.1");
    let j_bk2 = jidx(skel, "HairBack.2");
    let j_bk3 = jidx(skel, "HairBack.3");
    let j_bk4 = jidx(skel, "HairBack.4");

    b.add_hair_cap_shell(true, 0.0, 0.012, j_head);

    // Center-parted face-framing front ribbons
    for (sx, j1, j2, j3) in [
        (1.0f32, j_fl1, j_fl2, j_fl3),
        (-1.0f32, j_fr1, j_fr2, j_fr3),
    ] {
        b.add_hair_ribbon(
            &[
                ([sx * 0.016, 1.685, 0.048], [sx * 0.25, 0.7, 0.9], 0.026, 0.008, j_head, j1, 0.4),
                ([sx * 0.068, 1.622, 0.068], [sx * 0.7, 0.2, 0.7], 0.030, 0.009, j1, j2, 0.35),
                ([sx * 0.084, 1.522, 0.065], [sx * 0.85, 0.0, 0.5], 0.028, 0.008, j2, j3, 0.35),
                ([sx * 0.088, 1.405, 0.060], [sx * 0.85, 0.0, 0.5], 0.022, 0.007, j3, j3, 0.0),
                ([sx * 0.084, 1.300, 0.052], [sx * 0.85, 0.0, 0.5], 0.007, 0.004, j3, j3, 0.0),
            ],
            10,
        );
    }

    // Wide side ribbons flowing behind her elven ears
    for (sx, j1, j2, j3) in [
        (1.0f32, j_sl1, j_sl2, j_sl3),
        (-1.0f32, j_sr1, j_sr2, j_sr3),
    ] {
        b.add_hair_ribbon(
            &[
                ([sx * 0.068, 1.652, 0.002], [sx, 0.2, 0.0], 0.034, 0.009, j_head, j1, 0.45),
                ([sx * 0.098, 1.560, -0.026], [sx, 0.0, -0.3], 0.036, 0.010, j1, j2, 0.4),
                ([sx * 0.112, 1.435, -0.040], [sx * 0.9, 0.0, -0.45], 0.034, 0.009, j2, j3, 0.45),
                ([sx * 0.118, 1.310, -0.034], [sx * 0.85, 0.0, -0.5], 0.026, 0.008, j3, j3, 0.0),
                ([sx * 0.110, 1.205, -0.024], [sx * 0.85, 0.0, -0.5], 0.008, 0.004, j3, j3, 0.0),
            ],
            10,
        );
    }

    // Wide overlapping flat back hair curtain down to mid-back
    for (ox, oz, len_scale) in [
        (0.0f32, -0.100f32, 1.00f32),
        (0.032, -0.096, 0.98),
        (-0.032, -0.096, 0.98),
        (0.062, -0.086, 0.94),
        (-0.062, -0.086, 0.94),
        (0.090, -0.070, 0.89),
        (-0.090, -0.070, 0.89),
    ] {
        let drop = 0.58 * len_scale;
        let out = [ox * 1.5, 0.0, -1.0];
        b.add_hair_ribbon(
            &[
                ([ox * 0.55, 1.655, oz * 0.72], out, 0.042, 0.010, j_head, j_bk1, 0.5),
                ([ox * 0.88, 1.560, oz], out, 0.050, 0.011, j_bk1, j_bk2, 0.45),
                ([ox * 1.04, 1.560 - drop * 0.36, oz - 0.022], out, 0.048, 0.010, j_bk2, j_bk3, 0.5),
                ([ox * 1.10, 1.560 - drop * 0.72, oz - 0.034], out, 0.038, 0.009, j_bk3, j_bk4, 0.55),
                ([ox * 1.12, 1.560 - drop, oz - 0.038], out, 0.010, 0.005, j_bk4, j_bk4, 0.0),
            ],
            10,
        );
    }

    b.build()
}

/// Visitor's side-parted chestnut crown + swept asymmetric fringe + feathered nape ribbons.
pub fn gen_visitor_asym_hair_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let j_fl1 = jidx(skel, "HairFront.L.1");
    let j_fl2 = jidx(skel, "HairFront.L.2");
    let j_fr1 = jidx(skel, "HairFront.R.1");
    let j_fr2 = jidx(skel, "HairFront.R.2");
    let j_fr3 = jidx(skel, "HairFront.R.3");
    let j_sl1 = jidx(skel, "HairSide.L.1");
    let j_sr1 = jidx(skel, "HairSide.R.1");
    let j_bk1 = jidx(skel, "HairBack.1");
    let j_bk2 = jidx(skel, "HairBack.2");

    b.add_hair_cap_shell(false, 0.036, 0.015, j_head);

    // Signature long asymmetric swept fringe across his right temple/cheek
    for (dx, dz, hw, len_d) in [(0.0f32, 0.0f32, 0.032f32, 1.0f32), (-0.018, -0.014, 0.028, 0.88)] {
        b.add_hair_ribbon(
            &[
                ([0.026 + dx * 0.3, 1.694, 0.044 + dz], [0.1, 0.6, 0.8], hw * 0.9, 0.009, j_head, j_fr1, 0.45),
                ([-0.038 + dx, 1.662, 0.074 + dz], [-0.45, 0.25, 0.85], hw, 0.009, j_fr1, j_fr2, 0.4),
                ([-0.078 + dx, 1.590, 0.072 + dz], [-0.85, 0.0, 0.5], hw * 0.85, 0.008, j_fr2, j_fr3, 0.45),
                ([-0.088 + dx, 1.590 - 0.115 * len_d, 0.060 + dz], [-0.9, 0.0, 0.4], 0.008, 0.004, j_fr3, j_fr3, 0.0),
            ],
            10,
        );
    }

    // Shorter left temple sweep
    b.add_hair_ribbon(
        &[
            ([0.040, 1.682, 0.046], [0.35, 0.5, 0.8], 0.028, 0.008, j_head, j_fl1, 0.4),
            ([0.086, 1.622, 0.052], [0.85, 0.1, 0.5], 0.026, 0.008, j_fl1, j_fl2, 0.45),
            ([0.096, 1.542, 0.034], [0.9, 0.0, 0.3], 0.009, 0.004, j_fl2, j_fl2, 0.0),
        ],
        10,
    );

    // Tapered sideburns
    for (sx, js) in [(1.0f32, j_sl1), (-1.0f32, j_sr1)] {
        b.add_hair_ribbon(
            &[
                ([sx * 0.086, 1.622, 0.006], [sx, 0.0, 0.1], 0.020, 0.007, j_head, js, 0.4),
                ([sx * 0.092, 1.545, 0.008], [sx, 0.0, 0.1], 0.010, 0.004, js, js, 0.0),
            ],
            8,
        );
    }

    // 5 wide overlapping flat nape ribbons with feathered tips
    for (ox, oz, len_s) in [
        (-0.072f32, -0.074f32, 0.90f32),
        (-0.036, -0.092, 0.98),
        (0.0, -0.098, 1.00),
        (0.036, -0.092, 0.98),
        (0.072, -0.074, 0.90),
    ] {
        let out = [ox * 2.0, 0.0, -1.0];
        b.add_hair_ribbon(
            &[
                ([ox * 0.85, 1.620, oz * 0.86], out, 0.036, 0.009, j_head, j_bk1, 0.45),
                ([ox * 1.06, 1.525, oz - 0.012], out, 0.040, 0.009, j_bk1, j_bk2, 0.5),
                ([ox * 1.16, 1.525 - 0.095 * len_s, oz - 0.006], out, 0.010, 0.004, j_bk2, j_bk2, 0.0),
            ],
            8,
        );
    }

    b.build()
}

/// Visitor's sculpted handlebar/chevron mustache + tapered chin goatee conformed to his face.
pub fn gen_visitor_chevron_goatee_glb(skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");

    for sx in [-1.0f32, 1.0] {
        let pts = [
            (0.0f32, 1.542f32, 0.0072f32),
            (sx * 0.013, 1.540, 0.0078),
            (sx * 0.025, 1.534, 0.0065),
            (sx * 0.031, 1.522, 0.0032),
        ];
        let nodes: Vec<_> = pts
            .iter()
            .map(|&(x, y, r)| {
                let z = head_front_z(false, x, y) + 0.0045;
                ([x, y, z], r, r * 0.72, j_head, j_head, 0.0)
            })
            .collect();
        b.add_skinned_strand(&nodes, 8);
    }

    let chin_pts = [
        (0.0f32, 1.510f32, 0.013f32),
        (0.0, 1.494, 0.015),
        (0.0, 1.478, 0.008),
    ];
    let chin_nodes: Vec<_> = chin_pts
        .iter()
        .map(|&(x, y, r)| {
            let z = head_front_z(false, x, y) + 0.0048;
            ([x, y, z], r, r * 0.55, j_head, j_head, 0.0)
        })
        .collect();
    b.add_skinned_strand(&chin_nodes, 8);

    b.build()
}

/// Double-sided closed-shell Sanctuary Silk Pareo (`y = 0.54..0.92`) skinned across `Pelvis`
/// and the 4x3 `Cloth*` 2D XPBD lattice chains.
pub fn gen_silk_wrap_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_pelv = jidx(skel, "Pelvis");
    let c_chains = [
        [jidx(skel, "ClothFront.L.1"), jidx(skel, "ClothFront.L.2"), jidx(skel, "ClothFront.L.3")],
        [jidx(skel, "ClothFront.R.1"), jidx(skel, "ClothFront.R.2"), jidx(skel, "ClothFront.R.3")],
        [jidx(skel, "ClothBack.R.1"), jidx(skel, "ClothBack.R.2"), jidx(skel, "ClothBack.R.3")],
        [jidx(skel, "ClothBack.L.1"), jidx(skel, "ClothBack.L.2"), jidx(skel, "ClothBack.L.3")],
    ];

    let rows = 9usize;
    let slices = 24usize;
    let stride = slices + 1;
    let half_t = 0.002f32;
    let rx_base = if female { 0.178 } else { 0.168 };
    let rz_base = if female { 0.132 } else { 0.126 };

    let skin_wrap = |frac_y: f32, ca: f32, sa: f32| -> ([u16; 4], [f32; 4]) {
        if frac_y <= 0.10 {
            return ([j_pelv, 0, 0, 0], [1.0, 0.0, 0.0, 0.0]);
        }
        let u_y = ((frac_y - 0.10) / 0.90).clamp(0.0, 1.0);
        let row_idx = if u_y < 0.35 {
            0usize
        } else if u_y < 0.72 {
            1usize
        } else {
            2usize
        };
        let wx_l = (ca + 1.0) * 0.5;
        let wx_r = (1.0 - ca) * 0.5;
        let wz_f = (sa + 1.0) * 0.5;
        let wz_b = (1.0 - sa) * 0.5;
        let q_weights = [
            wx_l * wz_f, // Front.L
            wx_r * wz_f, // Front.R
            wx_r * wz_b, // Back.R
            wx_l * wz_b, // Back.L
        ];
        // Pick top two quadrants so every seam smoothly bridges across the lattice
        let mut pairs = [
            (c_chains[0][row_idx], q_weights[0]),
            (c_chains[1][row_idx], q_weights[1]),
            (c_chains[2][row_idx], q_weights[2]),
            (c_chains[3][row_idx], q_weights[3]),
        ];
        pairs.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
        let w_sum = (pairs[0].1 + pairs[1].1).max(1e-4);
        let wa = pairs[0].1 / w_sum;
        let wb = pairs[1].1 / w_sum;
        if row_idx == 0 && u_y < 0.22 {
            let pelv_w = 1.0 - (u_y / 0.22);
            let rem = 1.0 - pelv_w;
            ([j_pelv, pairs[0].0, pairs[1].0, 0], [pelv_w, wa * rem, wb * rem, 0.0])
        } else {
            ([pairs[0].0, pairs[1].0, 0, 0], [wa, wb, 0.0, 0.0])
        }
    };

    let outer_base = b.vertices.len() as u32;
    for r in 0..rows {
        let frac = r as f32 / (rows - 1) as f32;
        let y = 0.92 - frac * 0.38;
        let flare = 1.0 + frac * 0.16;
        let rx = rx_base * flare;
        let rz = rz_base * flare;
        for s in 0..=slices {
            let u = s as f32 / slices as f32;
            let a = u * PI * 2.0;
            let ca = a.cos();
            let sa = a.sin();
            let z_mod = if sa < 0.0 { 1.16 } else { 1.0 };
            let (joints, weights) = skin_wrap(frac, ca, sa);
            b.vertices.push(GlbVertex {
                pos: [ca * (rx + half_t), y, sa * (rz * z_mod + half_t)],
                uv: [u, frac],
                joints,
                weights,
                ..Default::default()
            });
        }
    }
    let inner_base = b.vertices.len() as u32;
    for r in 0..rows {
        let frac = r as f32 / (rows - 1) as f32;
        let y = 0.92 - frac * 0.38;
        let flare = 1.0 + frac * 0.16;
        let rx = rx_base * flare;
        let rz = rz_base * flare;
        for s in 0..=slices {
            let u = s as f32 / slices as f32;
            let a = u * PI * 2.0;
            let ca = a.cos();
            let sa = a.sin();
            let z_mod = if sa < 0.0 { 1.16 } else { 1.0 };
            let (joints, weights) = skin_wrap(frac, ca, sa);
            b.vertices.push(GlbVertex {
                pos: [ca * (rx - half_t), y, sa * (rz * z_mod - half_t)],
                uv: [u, frac],
                joints,
                weights,
                ..Default::default()
            });
        }
    }

    for r in 0..(rows - 1) {
        let y_mid = 0.92 - ((r as f32 + 0.5) / (rows - 1) as f32) * 0.38;
        let inside = [0.0, y_mid, 0.0];
        for s in 0..slices {
            let o0 = outer_base + (r * stride + s) as u32;
            let o1 = o0 + 1;
            let o2 = o0 + stride as u32;
            let o3 = o2 + 1;
            b.push_outward_tri(o0, o2, o1, inside);
            b.push_outward_tri(o1, o2, o3, inside);

            let i0 = inner_base + (r * stride + s) as u32;
            let i1 = i0 + 1;
            let i2 = i0 + stride as u32;
            let i3 = i2 + 1;
            // Inner shell faces inward toward the pelvis axis
            b.indices.extend_from_slice(&[i0, i1, i2, i1, i3, i2]);
        }
    }

    // Stitch top waist and bottom hem rims
    for s in 0..slices {
        let ot0 = outer_base + s as u32;
        let ot1 = ot0 + 1;
        let it0 = inner_base + s as u32;
        let it1 = it0 + 1;
        b.push_outward_tri(ot0, ot1, it1, [0.0, 0.85, 0.0]);
        b.push_outward_tri(ot0, it1, it0, [0.0, 0.85, 0.0]);

        let ob0 = outer_base + ((rows - 1) * stride + s) as u32;
        let ob1 = ob0 + 1;
        let ib0 = inner_base + ((rows - 1) * stride + s) as u32;
        let ib1 = ib0 + 1;
        b.push_outward_tri(ob0, ib1, ob1, [0.0, 0.62, 0.0]);
        b.push_outward_tri(ob0, ib0, ib1, [0.0, 0.62, 0.0]);
    }

    let mut mesh = b.build();
    for &(name, p) in male_physique_morph_specs()
        .iter()
        .chain(female_physique_morph_specs().iter().filter(|(n, _)| *n != "Regular"))
    {
        let pos_deltas = mesh
            .vertices
            .iter()
            .map(|v| {
                let [x, y, z] = v.pos;
                let hem_t = SculptBuf::smoothstep(0.88, 0.56, y);
                let rad_w = p.hip_w * (1.0 - 0.35 * hem_t) + p.thigh_rad * (0.35 * hem_t);
                let dx = x * (rad_w - 1.0);
                let mut dz = z * ((rad_w - 1.0) * 0.70);
                if z < 0.0 {
                    dz -= p.glute_proj
                        * 0.032
                        * SculptBuf::smoothstep(-0.02, -0.10, z)
                        * SculptBuf::smoothstep(0.55, 0.88, y);
                } else if z > 0.0 {
                    dz += p.belly_proj
                        * 0.022
                        * SculptBuf::smoothstep(0.02, 0.10, z)
                        * SculptBuf::smoothstep(0.75, 0.92, y);
                }
                [dx, 0.0, dz]
            })
            .collect();
        mesh.morph_targets.push(MorphTarget {
            name: name.to_string(),
            pos_deltas,
        });
    }
    mesh
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::skeleton::{BoneDef, SkeletonDef};

    #[test]
    fn actor_sculpt_meshes_have_outward_normals_and_valid_skinning() {
        for female in [true, false] {
            let body_bytes = gen_stylized_humanoid_body_glb(female, None).to_glb_bytes();
            let body = GlbMesh::from_glb_bytes(&body_bytes).unwrap();
            let thigh_out: Vec<_> = body
                .vertices
                .iter()
                .filter(|v| v.pos[1] > 0.55 && v.pos[1] < 0.69 && v.pos[0] > 0.14)
                .collect();
            assert!(!thigh_out.is_empty());
            assert!(
                thigh_out.iter().all(|v| v.norm[0] > 0.4),
                "Expected outward +X normals on left thigh (female={female})"
            );

            let head_bytes = gen_stylized_head_glb(female, None).to_glb_bytes();
            let head = GlbMesh::from_glb_bytes(&head_bytes).unwrap();
            let front_face: Vec<_> = head
                .vertices
                .iter()
                .filter(|v| v.pos[0].abs() < 0.03 && (v.pos[1] - 1.58).abs() < 0.04 && v.pos[2] > 0.06)
                .collect();
            assert!(!front_face.is_empty());
            assert!(
                front_face.iter().all(|v| v.norm[2] > 0.65),
                "Expected outward +Z normals on front face (female={female})"
            );
            let crown: Vec<_> = head.vertices.iter().filter(|v| v.pos[1] > 1.675).collect();
            assert!(!crown.is_empty());
            assert!(
                crown.iter().all(|v| v.norm[1] > 0.65),
                "Expected outward +Y normals on head crown (female={female})"
            );

            let eyes_bytes = gen_stylized_eyes_glb(female, None).to_glb_bytes();
            let eyes = GlbMesh::from_glb_bytes(&eyes_bytes).unwrap();
            assert!(eyes.vertices.iter().all(|v| v.norm[2] > 0.45));

            let brows_bytes = gen_stylized_brows_glb(female, None).to_glb_bytes();
            let brows = GlbMesh::from_glb_bytes(&brows_bytes).unwrap();
            assert!(brows.vertices.iter().all(|v| v.norm[2] > 0.45));

            let mouth_bytes = gen_stylized_mouth_glb(female, None).to_glb_bytes();
            let mouth = GlbMesh::from_glb_bytes(&mouth_bytes).unwrap();
            assert!(mouth.vertices.iter().all(|v| v.norm[2] > 0.45));
        }

        for hair in [
            gen_sebile_long_hair_glb(None),
            gen_visitor_asym_hair_glb(None),
            gen_visitor_chevron_goatee_glb(None),
            gen_silk_wrap_glb(false, None),
        ] {
            let parsed = GlbMesh::from_glb_bytes(&hair.to_glb_bytes()).unwrap();
            assert!(!parsed.vertices.is_empty());
            assert!(parsed.vertices.iter().all(|v| v.norm.iter().all(|x| x.is_finite())));
            assert!(parsed.vertices.iter().all(|v| {
                let s: f32 = v.weights.iter().sum();
                (s - 1.0).abs() < 1e-3
            }));
        }
    }

    #[test]
    fn male_genitals_are_a_separate_mesh_skinned_to_the_anatomy_chain() {
        let skeleton = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            retarget_aliases: Default::default(),
            sockets: Default::default(),
            bones: vec![
                BoneDef {
                    name: "Root".into(),
                    parent: None,
                    rest_pos: [0.0, 0.0, 0.0],
                },
                BoneDef {
                    name: "Pelvis".into(),
                    parent: Some("Root".into()),
                    rest_pos: [0.0, 0.9, 0.0],
                },
                BoneDef {
                    name: "Scrotum".into(),
                    parent: Some("Pelvis".into()),
                    rest_pos: [0.0, -0.08, 0.04],
                },
                BoneDef {
                    name: "Anatomy.1".into(),
                    parent: Some("Pelvis".into()),
                    rest_pos: [0.0, -0.04, 0.08],
                },
                BoneDef {
                    name: "Anatomy.2".into(),
                    parent: Some("Anatomy.1".into()),
                    rest_pos: [0.0, -0.02, 0.03],
                },
                BoneDef {
                    name: "Anatomy.3".into(),
                    parent: Some("Anatomy.2".into()),
                    rest_pos: [0.0, -0.02, 0.02],
                },
            ],
        })
        .unwrap();
        let body = GlbMesh::from_glb_bytes(
            &gen_stylized_humanoid_body_glb(false, Some(&skeleton)).to_glb_bytes(),
        )
        .unwrap();
        let genitals = GlbMesh::from_glb_bytes(
            &gen_stylized_humanoid_genitals_glb(Some(&skeleton)).to_glb_bytes(),
        )
        .unwrap();

        assert!(body.vertices.iter().all(|v| {
            !(0.76..=0.86).contains(&v.pos[1]) || v.pos[2] <= 0.11
        }));
        assert!(genitals.vertices.iter().any(|v| {
            (0.76..=0.86).contains(&v.pos[1]) && v.pos[2] > 0.11
        }));
        for bone_name in ["Scrotum", "Anatomy.1", "Anatomy.2", "Anatomy.3"] {
            let bone_index = skeleton.bone_index(bone_name).unwrap() as u16;
            assert!(genitals
                .vertices
                .iter()
                .any(|vertex| vertex.joints.contains(&bone_index)));
        }
        assert!(genitals.vertices.iter().all(|vertex| {
            (vertex.weights.iter().sum::<f32>() - 1.0).abs() < 1e-3
        }));
        assert_eq!(
            body.morph_targets
                .iter()
                .map(|target| &target.name)
                .collect::<Vec<_>>(),
            genitals
                .morph_targets
                .iter()
                .map(|target| &target.name)
                .collect::<Vec<_>>()
        );
        let morphed = genitals.evaluate_morph_weights(&std::collections::BTreeMap::from([("Muscular".to_string(), 0.6)]));
        assert!(morphed
            .iter()
            .zip(&genitals.vertices)
            .any(|(after, before)| (after.pos[0] - before.pos[0]).abs() > 1e-5
                || (after.pos[2] - before.pos[2]).abs() > 1e-5));
    }

    #[test]
    fn stylized_body_glutes_are_bilateral_smooth_and_feet_grounded() {
        for female in [true, false] {
            let mesh = GlbMesh::from_glb_bytes(&gen_stylized_humanoid_body_glb(female, None).to_glb_bytes()).unwrap();
            let morph_cases: Vec<(&str, std::collections::BTreeMap<String, f32>)> = if female {
                vec![
                    ("base", std::collections::BTreeMap::new()),
                    ("sebile_live", std::collections::BTreeMap::from([("Regular".to_string(), 1.0), ("Luscious".to_string(), 0.42)])),
                    ("sebile_base", std::collections::BTreeMap::from([("Athletic".to_string(), 0.65), ("Regular".to_string(), 0.35)])),
                ]
            } else {
                vec![
                    ("base", std::collections::BTreeMap::new()),
                    ("visitor_live", std::collections::BTreeMap::from([("Small".to_string(), 1.0), ("Heroic".to_string(), 0.3)])),
                    ("muscular", std::collections::BTreeMap::from([("Muscular".to_string(), 0.6), ("Regular".to_string(), 0.4)])),
                ]
            };

            for (label, morphs) in &morph_cases {
                let morphed = mesh.evaluate_morph_weights(morphs);
                let verts = if morphs.is_empty() { &mesh.vertices } else { &morphed };
                let min_y = verts.iter().map(|v| v.pos[1]).fold(f32::INFINITY, f32::min);
                assert!(
                    (-0.005..=0.005).contains(&min_y),
                    "feet must stay grounded (female={female}, {label}): min_y={min_y}"
                );

                // Bilateral cheek apex must protrude further back (-Z) than midline cleft without being overly harsh
                let cheek_min_z = verts
                    .iter()
                    .filter(|v| (0.83..=0.92).contains(&v.pos[1]) && (0.045..=0.095).contains(&v.pos[0].abs()) && v.pos[2] < -0.09)
                    .map(|v| v.pos[2])
                    .fold(f32::INFINITY, f32::min);
                let mid_min_z = verts
                    .iter()
                    .filter(|v| (0.83..=0.92).contains(&v.pos[1]) && v.pos[0].abs() < 0.025 && v.pos[2] < -0.08)
                    .map(|v| v.pos[2])
                    .fold(f32::INFINITY, f32::min);
                assert!(
                    mid_min_z > cheek_min_z + 0.003 && (mid_min_z - cheek_min_z) < 0.024,
                    "glute cheeks must round softly past midline without a central point or harsh cleft (female={female}, {label}): cheek_z={cheek_min_z:.4}, mid_z={mid_min_z:.4}"
                );

                // Lower/lumbar back above y=0.935 must stay convex across midline with zero vertical cleft grooves
                let back_mid_z = verts[..25 * 49]
                    .iter()
                    .filter(|v| (0.94..=1.08).contains(&v.pos[1]) && v.pos[0].abs() < 0.015 && v.pos[2] < -0.05)
                    .map(|v| v.pos[2])
                    .fold(f32::INFINITY, f32::min);
                let back_side_z = verts[..25 * 49]
                    .iter()
                    .filter(|v| (0.94..=1.08).contains(&v.pos[1]) && (0.030..=0.065).contains(&v.pos[0].abs()) && v.pos[2] < -0.05)
                    .map(|v| v.pos[2])
                    .fold(f32::INFINITY, f32::min);
                assert!(
                    back_mid_z <= back_side_z + 0.002,
                    "lumbar back must remain smooth without sacral cleft grooves (female={female}, {label}): mid={back_mid_z:.4}, side={back_side_z:.4}"
                );

                // Posterior vertical profile through torso glute rings (midline strip excludes thighs) must have no sharp shelf jumps
                let mut rings: std::collections::BTreeMap<i32, f32> = std::collections::BTreeMap::new();
                for v in verts[..25 * 49].iter().filter(|v| (0.80..=0.97).contains(&v.pos[1]) && v.pos[0].abs() < 0.012 && v.pos[2] < -0.05) {
                    let y_mm = (v.pos[1] * 1000.0).round() as i32;
                    rings
                        .entry(y_mm)
                        .and_modify(|z| *z = z.min(v.pos[2]))
                        .or_insert(v.pos[2]);
                }
                let zs: Vec<f32> = rings.values().copied().collect();
                assert!(zs.len() >= 6, "expected dense pelvis rings (female={female}, {label})");
                let max_step = zs.windows(2).map(|w| (w[1] - w[0]).abs()).fold(0.0f32, f32::max);
                assert!(
                    max_step <= 0.035,
                    "excessive posterior glute vertical step (female={female}, {label}): max_step={max_step:.4}"
                );

                let neck_drift = mesh
                    .vertices
                    .iter()
                    .zip(verts)
                    .filter(|(a, _)| a.pos[1] >= 1.41)
                    .map(|(a, b)| (a.pos[0] - b.pos[0]).hypot(a.pos[1] - b.pos[1]).hypot(a.pos[2] - b.pos[2]))
                    .fold(0.0f32, f32::max);
                assert!(neck_drift < 1e-4, "neck collar must remain invariant under morphs (female={female}, {label}): drift={neck_drift}");
            }
        }
    }

    #[test]
    fn stylized_body_has_consistent_outward_winding_and_monotonic_waist() {
        for female in [true, false] {
            let mesh = GlbMesh::from_glb_bytes(&gen_stylized_humanoid_body_glb(female, None).to_glb_bytes()).unwrap();
            let mut half_edges = std::collections::HashSet::with_capacity(mesh.indices.len());
            let mut signed_vol = 0.0f64;
            for tri in mesh.indices.chunks_exact(3) {
                let [a, b, c] = [tri[0], tri[1], tri[2]];
                for edge in [(a, b), (b, c), (c, a)] {
                    assert!(
                        half_edges.insert(edge),
                        "duplicate directed half-edge {edge:?} indicates inverted triangle winding (female={female})"
                    );
                }
                let p0 = mesh.vertices[a as usize].pos;
                let p1 = mesh.vertices[b as usize].pos;
                let p2 = mesh.vertices[c as usize].pos;
                let cross = cross3(p1, p2);
                signed_vol += (p0[0] * cross[0] + p0[1] * cross[1] + p0[2] * cross[2]) as f64;
            }
            assert!(signed_vol > 0.0, "expected positive enclosed mesh volume (female={female}): {signed_vol}");

            let morph_cases: Vec<std::collections::BTreeMap<String, f32>> = if female {
                vec![
                    std::collections::BTreeMap::new(),
                    std::collections::BTreeMap::from([("Regular".to_string(), 1.0), ("Luscious".to_string(), 0.42)]),
                ]
            } else {
                vec![
                    std::collections::BTreeMap::new(),
                    std::collections::BTreeMap::from([("Small".to_string(), 1.0), ("Heroic".to_string(), 0.3)]),
                    std::collections::BTreeMap::from([("Muscular".to_string(), 1.0)]),
                ]
            };
            for morphs in &morph_cases {
                let morphed = mesh.evaluate_morph_weights(morphs);
                let verts = if morphs.is_empty() { &mesh.vertices } else { &morphed };
                let rings: Vec<(f32, f32)> = (0..25)
                    .map(|ri| {
                        let ring = &verts[ri * 49..(ri + 1) * 49];
                        let y = ring[0].pos[1];
                        let max_x = ring.iter().map(|v| v.pos[0]).fold(0.0f32, f32::max);
                        (y, max_x)
                    })
                    .collect();

                let lower: Vec<f32> = rings.iter().filter(|(y, _)| (0.879..=1.046).contains(y)).map(|(_, w)| *w).collect();
                assert!(lower.windows(2).all(|w| w[1] <= w[0] + 0.001), "hip->waist width must decrease monotonically (female={female}): {lower:?}");

                let upper: Vec<f32> = rings.iter().filter(|(y, _)| (1.044..=1.275).contains(y)).map(|(_, w)| *w).collect();
                assert!(upper.windows(2).all(|w| w[1] >= w[0] - 0.001), "waist->chest width must increase monotonically (female={female}): {upper:?}");
            }
        }
    }

    #[test]
    fn silk_wrap_has_450_verts_morphs_and_clears_morphed_glutes() {
        let wrap = GlbMesh::from_glb_bytes(&gen_silk_wrap_glb(false, None).to_glb_bytes()).unwrap();
        assert_eq!(wrap.vertices.len(), 450);
        for name in ["Small", "Regular", "Muscular", "Large", "Toned", "Heroic", "Petite", "Athletic", "Chubby", "Lusty", "Luscious"] {
            assert!(
                wrap.morph_targets.iter().any(|t| t.name == name),
                "silk_wrap missing morph target {name}"
            );
        }

        let male = GlbMesh::from_glb_bytes(&gen_stylized_humanoid_body_glb(false, None).to_glb_bytes()).unwrap();
        let female = GlbMesh::from_glb_bytes(&gen_stylized_humanoid_body_glb(true, None).to_glb_bytes()).unwrap();
        let cases: Vec<(&GlbMesh, std::collections::BTreeMap<String, f32>, &str)> = vec![
            (&male, std::collections::BTreeMap::from([("Small".to_string(), 1.0), ("Heroic".to_string(), 0.3)]), "visitor_live"),
            (&male, std::collections::BTreeMap::from([("Muscular".to_string(), 1.0)]), "male_muscular"),
            (&male, std::collections::BTreeMap::from([("Heroic".to_string(), 1.0)]), "male_heroic"),
            (&female, std::collections::BTreeMap::from([("Regular".to_string(), 1.0), ("Luscious".to_string(), 0.42)]), "sebile_live"),
        ];
        for (body, morphs, label) in cases {
            let bw = body.evaluate_morph_weights(&morphs);
            let ww = wrap.evaluate_morph_weights(&morphs);
            let body_back_z = bw[..25 * 49]
                .iter()
                .filter(|v| (0.84..=0.92).contains(&v.pos[1]) && v.pos[0].abs() < 0.14 && v.pos[2] < -0.05)
                .map(|v| v.pos[2])
                .fold(f32::INFINITY, f32::min);
            let wrap_back_z = ww
                .iter()
                .filter(|v| (0.84..=0.92).contains(&v.pos[1]) && v.pos[0].abs() < 0.14 && v.pos[2] < -0.05)
                .map(|v| v.pos[2])
                .fold(f32::INFINITY, f32::min);
            assert!(
                wrap_back_z < body_back_z - 0.004,
                "wrap must clear morphed posterior glutes on {label}: wrap_z={wrap_back_z:.4}, body_z={body_back_z:.4}"
            );
        }
    }
}
