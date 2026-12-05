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

    /// Integrated seamless torso loft with continuous anatomical bust/pectoral and glute contours.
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

                // Continuous C-infinity anatomical modulation + regional CBPC soft-tissue skinning
                if sa > 0.05 {
                    let ang_from_front = a - PI * 0.5;
                    let ang_l = (ang_from_front + 0.50) / 0.40;
                    let ang_r = (ang_from_front - 0.50) / 0.40;
                    let lobe_l = (-ang_l * ang_l).exp();
                    let lobe_r = (-ang_r * ang_r).exp();
                    if female {
                        let dy = (y - 1.248) / 0.054;
                        let vy = (-dy * dy).exp();
                        let bust = vy * (lobe_l + lobe_r);
                        z += bust * 0.048;
                        x += vy * (lobe_r - lobe_l) * 0.008;
                        let bw = (vy * (if x >= 0.0 { lobe_l } else { lobe_r }) * 0.84).clamp(0.0, 0.84);
                        if bw > soft_w {
                            soft_w = bw;
                            soft_j = if x >= 0.0 { j_bl } else { j_br };
                        }
                    } else {
                        let dy = (y - 1.278) / 0.048;
                        let vy = (-dy * dy).exp();
                        let pec = vy * (lobe_l + lobe_r);
                        z += pec * 0.022;
                        let bw = (vy * (if x >= 0.0 { lobe_l } else { lobe_r }) * 0.58).clamp(0.0, 0.58);
                        if bw > soft_w {
                            soft_w = bw;
                            soft_j = if x >= 0.0 { j_bl } else { j_br };
                        }
                    }
                    let belly_w = ((-((y - 1.01) / 0.075).powi(2)).exp()
                        * (-(ang_from_front / 0.58).powi(2)).exp()
                        * 0.70)
                        .clamp(0.0, 0.70);
                    if belly_w > soft_w {
                        soft_w = belly_w;
                        soft_j = j_belly;
                    }
                } else if sa < -0.05 {
                    let ang_from_back = a - PI * 1.5;
                    let ang_l = (ang_from_back + 0.44) / 0.44;
                    let ang_r = (ang_from_back - 0.44) / 0.44;
                    let dy = (y - 0.885) / 0.058;
                    let gl_l = (-ang_l * ang_l).exp();
                    let gl_r = (-ang_r * ang_r).exp();
                    let vy = (-dy * dy).exp();
                    let glute = vy * (gl_l + gl_r);
                    z -= glute * (if female { 0.032 } else { 0.022 });
                    let gw = (vy * (if x >= 0.0 { gl_l } else { gl_r }) * 0.78).clamp(0.0, 0.78);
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
                self.push_outward_tri(a, c, b, center);
                self.push_outward_tri(a, d, c, center);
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
            let p_a = nodes[ni].0;
            let p_b = nodes[ni + 1].0;
            let inside = [
                (p_a[0] + p_b[0]) * 0.5,
                (p_a[1] + p_b[1]) * 0.5,
                (p_a[2] + p_b[2]) * 0.5,
            ];
            for si in 0..radial_segs {
                let i0 = base + (ni * stride + si) as u32;
                let i1 = i0 + 1;
                let i2 = i0 + stride as u32;
                let i3 = i2 + 1;
                self.push_outward_tri(i0, i1, i2, inside);
                self.push_outward_tri(i1, i3, i2, inside);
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
            let p_a = nodes[ni].0;
            let p_b = nodes[ni + 1].0;
            let inside = [
                (p_a[0] + p_b[0]) * 0.5,
                (p_a[1] + p_b[1]) * 0.5,
                (p_a[2] + p_b[2]) * 0.5,
            ];
            for si in 0..radial_segs {
                let i0 = base + (ni * stride + si) as u32;
                let i1 = i0 + 1;
                let i2 = i0 + stride as u32;
                let i3 = i2 + 1;
                self.push_outward_tri(i0, i1, i2, inside);
                self.push_outward_tri(i1, i3, i2, inside);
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
    let rx = if female { 0.092 } else { 0.096 };
    let ry = if female { 0.116 } else { 0.122 };
    let rz = if female { 0.102 } else { 0.106 };
    (rx, ry, rz, 1.578)
}

fn eval_head_point(female: bool, ny: f32, nx: f32, nz: f32) -> [f32; 3] {
    let (rx_base, ry_base, rz_base, center_y) = head_dims(female);
    let jaw_t = ((-ny).max(0.0)).powf(1.25);
    let width_scale = 1.0 - jaw_t * (if female { 0.36 } else { 0.28 });
    let depth_scale = 1.0 - jaw_t * 0.16;

    let mut x = nx * rx_base * width_scale;
    let mut y = center_y + ny * ry_base;
    let mut z = nz * rz_base * depth_scale;

    if nz > 0.22 {
        let cheek_w = (-(ny + 0.18).powi(2) / 0.05).exp() * (-(nx.abs() - 0.52).powi(2) / 0.06).exp();
        z += cheek_w * 0.010;
        let eye_w = (-(ny - 0.06).powi(2) / 0.025).exp() * (-(nx.abs() - 0.36).powi(2) / 0.04).exp();
        z -= eye_w * 0.006;
        let nose_w = (-(ny + 0.12).powi(2) / 0.018).exp() * (-(nx).powi(2) / 0.015).exp();
        z += nose_w * 0.018;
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
    let width_scale = 1.0 - jaw_t * (if female { 0.36 } else { 0.28 });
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

/// Smooth C2 anatomical regional weight morphing (3BA / GT / HIMBO style):
/// scales limbs radially around their own skeleton bone axes so hands and feet stay
/// locked to `Hand.L/R` and `Foot.L/R`, while sculpting natural bust/pec projection & sag,
/// glute shelf fullness, waist taper, and lower-belly contour.
fn build_physique_morph_delta(
    verts: &[GlbVertex],
    female: bool,
    p: PhysiqueMorphParams,
) -> Vec<[f32; 3]> {
    let sh_x = if female { 0.158f32 } else { 0.188f32 };
    let hip_x = if female { 0.095f32 } else { 0.092f32 };
    let gauss = |y: f32, center: f32, sigma: f32| -> f32 {
        let d = (y - center) / sigma;
        (-d * d).exp()
    };
    let smooth = |e0: f32, e1: f32, x: f32| -> f32 {
        let t = ((x - e0) / (e1 - e0)).clamp(0.0, 1.0);
        t * t * (3.0 - 2.0 * t)
    };

    verts
        .iter()
        .map(|v| {
            let [x, y, z] = v.pos;
            let ax = x.abs();
            let sx = if x >= 0.0 { 1.0f32 } else { -1.0f32 };

            // 1. Arms: radial thickening around arm bone axis, tapering to 0 at wrist (y <= 0.84)
            let arm_mask = smooth(0.142, 0.168, ax) * smooth(0.83, 0.92, y) * (1.0 - smooth(1.33, 1.38, y));
            if arm_mask > 0.5 && ax > sh_x - 0.015 {
                let arm_cx = sx * (sh_x + 0.028);
                let arm_cz = 0.006;
                let k = (p.arm_rad - 1.0) * arm_mask;
                return [(x - arm_cx) * k, 0.0, (z - arm_cz) * k];
            }

            // 2. Legs: radial thickening around leg bone axis, tapering to 0 at ankle (y <= 0.15)
            if y < 0.825 {
                let ankle_fade = smooth(0.13, 0.28, y);
                let upper_thigh_boost = gauss(y, 0.74, 0.12);
                let calf_boost = gauss(y, 0.36, 0.09) * 0.55;
                let k_rad = (p.thigh_rad - 1.0) * ankle_fade * (0.65 + 0.55 * upper_thigh_boost + calf_boost);
                let leg_cx = sx * hip_x;
                let mut dx = (x - leg_cx) * k_rad;
                let mut dz = z * k_rad;
                // Posterior hamstring/lower-glute fullness & soft inner thigh contour
                if z < 0.0 {
                    dz += -p.glute_proj * 0.018 * gauss(y, 0.79, 0.07) * ((-z / 0.08).clamp(0.0, 1.0));
                }
                if ax < hip_x {
                    dx *= 0.72; // Prevent excessive inner-thigh clipping while keeping fullness
                }
                return [dx, 0.0, dz];
            }

            // 3. Torso (0.80..1.42): smooth C2 hip, glute, waist, belly, and bust/pectoral envelopes
            let neck_guard = 1.0 - smooth(1.35, 1.42, y);
            if neck_guard <= 1e-4 {
                return [0.0, 0.0, 0.0];
            }

            let hip_env = gauss(y, 0.89, 0.075);
            let waist_env = gauss(y, 1.045, 0.075);
            let chest_env = gauss(y, 1.255, 0.085);
            let w_sum = (hip_env + waist_env + chest_env).max(1e-4);
            let lat_scale = (hip_env * p.hip_w + waist_env * p.waist_w + chest_env * p.chest_w) / w_sum
                + (1.0 - w_sum.min(1.0)) * 0.0;

            let mut dx = x * (lat_scale - 1.0) * neck_guard;
            let mut dy = 0.0f32;
            let mut dz = z * ((lat_scale - 1.0) * 0.65) * neck_guard;

            // Posterior glute shelf & fullness (-Z)
            if z < -0.005 {
                let glute_y = gauss(y, 0.88, 0.062);
                let cheek_x = gauss(ax, if female { 0.072 } else { 0.066 }, 0.058);
                let back_fac = ((-z - 0.005) / 0.095).clamp(0.0, 1.0);
                let g_amt = p.glute_proj * glute_y * (0.45 + 0.55 * cheek_x) * back_fac * neck_guard;
                dz -= g_amt * 0.036;
                dy -= g_amt.max(0.0) * 0.009 * smooth(0.89, 0.83, y);
                dx += sx * g_amt * 0.012 * cheek_x;
            }

            // Anterior lower-abdomen / belly curve (+Z)
            if z > 0.008 {
                let belly_y = gauss(y, 0.995, 0.072);
                let mid_x = gauss(ax, 0.0, 0.095);
                let front_fac = ((z - 0.008) / 0.085).clamp(0.0, 1.0);
                let b_amt = p.belly_proj * belly_y * mid_x * front_fac * neck_guard;
                dz += b_amt * 0.032;
                dy -= b_amt.max(0.0) * 0.006;
            }

            // Bust / Pectoral dual-lobe forward projection, lateral swell, and natural gravity sag
            if z > 0.010 {
                let bust_center_y = if female { 1.245 } else { 1.265 };
                let bust_lobe_x = if female { 0.068 } else { 0.076 };
                let bust_y = gauss(y, bust_center_y, if female { 0.058 } else { 0.052 });
                let lobe_x = gauss(ax, bust_lobe_x, if female { 0.054 } else { 0.062 });
                let front_fac = ((z - 0.010) / 0.090).clamp(0.0, 1.0);
                let lobe_w = bust_y * (0.30 + 0.70 * lobe_x) * front_fac * neck_guard;
                dz += p.bust_proj * lobe_w * (if female { 0.046 } else { 0.026 });
                dx += sx * p.bust_proj * lobe_w * (if female { 0.015 } else { 0.010 }) * lobe_x;
                // Gravity-driven natural lower-pole fullness & drop at higher bust mass
                let lower_pole = smooth(bust_center_y + 0.03, bust_center_y - 0.05, y);
                dy -= p.bust_sag * lobe_w * (0.45 + 0.55 * lower_pole) * 0.024;
            }

            [dx, dy, dz]
        })
        .collect()
}

fn male_physique_morph_specs(
) -> &'static [(&'static str, PhysiqueMorphParams, PhysiqueMorphParams)] {
    &[
        (
            "Zero",
            PhysiqueMorphParams { hip_w: 1.0, glute_proj: 0.0, waist_w: 1.0, belly_proj: 0.0, chest_w: 1.0, bust_proj: 0.0, bust_sag: 0.0, thigh_rad: 1.0, arm_rad: 1.0 },
            PhysiqueMorphParams { hip_w: 1.0, glute_proj: 0.0, waist_w: 1.0, belly_proj: 0.0, chest_w: 1.0, bust_proj: 0.0, bust_sag: 0.0, thigh_rad: 1.0, arm_rad: 1.0 },
        ),
        (
            "Small - Regular",
            PhysiqueMorphParams { hip_w: 0.93, glute_proj: -0.15, waist_w: 0.91, belly_proj: -0.10, chest_w: 0.93, bust_proj: -0.15, bust_sag: 0.0, thigh_rad: 0.91, arm_rad: 0.90 },
            PhysiqueMorphParams { hip_w: 1.00, glute_proj: 0.20, waist_w: 0.97, belly_proj: 0.08, chest_w: 1.03, bust_proj: 0.25, bust_sag: 0.04, thigh_rad: 1.00, arm_rad: 1.00 },
        ),
        (
            "Regular - Muscular",
            PhysiqueMorphParams { hip_w: 0.99, glute_proj: 0.25, waist_w: 0.95, belly_proj: -0.10, chest_w: 1.06, bust_proj: 0.42, bust_sag: 0.05, thigh_rad: 1.05, arm_rad: 1.06 },
            PhysiqueMorphParams { hip_w: 1.05, glute_proj: 0.62, waist_w: 1.00, belly_proj: 0.0, chest_w: 1.18, bust_proj: 0.92, bust_sag: 0.14, thigh_rad: 1.18, arm_rad: 1.20 },
        ),
        (
            "Regular - Large",
            PhysiqueMorphParams { hip_w: 1.04, glute_proj: 0.35, waist_w: 1.05, belly_proj: 0.45, chest_w: 1.07, bust_proj: 0.38, bust_sag: 0.15, thigh_rad: 1.07, arm_rad: 1.06 },
            PhysiqueMorphParams { hip_w: 1.14, glute_proj: 0.82, waist_w: 1.18, belly_proj: 1.15, chest_w: 1.19, bust_proj: 0.85, bust_sag: 0.42, thigh_rad: 1.20, arm_rad: 1.18 },
        ),
        (
            "Toned - Heroic",
            PhysiqueMorphParams { hip_w: 1.02, glute_proj: 0.42, waist_w: 0.95, belly_proj: -0.05, chest_w: 1.10, bust_proj: 0.55, bust_sag: 0.08, thigh_rad: 1.08, arm_rad: 1.08 },
            PhysiqueMorphParams { hip_w: 1.09, glute_proj: 0.88, waist_w: 0.98, belly_proj: 0.08, chest_w: 1.24, bust_proj: 1.15, bust_sag: 0.20, thigh_rad: 1.22, arm_rad: 1.24 },
        ),
    ]
}

/// Clean-room Pokemon-stylized smooth humanoid body (`female` or naked `male` with sculpted anatomy).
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

    // Seamless sculpted torso with integrated bust/pectorals and glutes
    b.add_sculpted_torso(
        &[
            ([0.0, 0.81, 0.0], 0.072, 0.062, 1.0, 1.1, j_pelv, j_pelv, 0.0),
            ([0.0, 0.86, -0.004], hip_w * 0.96, 0.108, 0.95, 1.16, j_pelv, j_pelv, 0.0),
            ([0.0, 0.90, -0.005], hip_w, 0.112, 0.95, 1.18, j_pelv, j_pelv, 0.0),
            ([0.0, 0.96, 0.0], hip_w * 0.86, 0.100, 0.95, 1.12, j_pelv, j_sp0, 0.4),
            ([0.0, 1.04, 0.004], waist_w, 0.088, 0.96, 1.02, j_sp0, j_sp1, 0.35),
            ([0.0, 1.12, 0.004], waist_w * 1.10, 0.094, 0.98, 1.03, j_sp1, j_chest, 0.4),
            ([0.0, 1.19, 0.003], chest_w * 0.88, chest_d * 0.94, 1.04, 1.02, j_chest, j_chest, 0.0),
            ([0.0, 1.25, 0.002], chest_w * 0.98, chest_d, 1.08, 1.02, j_chest, j_chest, 0.0),
            ([0.0, 1.31, 0.0], chest_w, chest_d * 0.96, 1.04, 1.00, j_chest, j_chest, 0.0),
            ([0.0, 1.36, -0.004], chest_w * 0.88, 0.092, 0.98, 1.00, j_chest, j_neck, 0.25),
            ([0.0, 1.41, 0.0], 0.060, 0.056, 1.0, 1.0, j_neck, j_neck, 0.0),
            ([0.0, 1.48, 0.004], 0.048, 0.048, 1.0, 1.0, j_neck, j_neck, 0.0),
        ],
        36,
        female,
        skel,
    );

    // Welded continuous arms with sculpted hands & thumbs
    for (side, sx) in [("L", 1.0f32), ("R", -1.0f32)] {
        let j_clav = jidx(skel, &format!("Clavicle.{side}"));
        let j_ua = jidx(skel, &format!("UpperArm.{side}"));
        let j_fa = jidx(skel, &format!("Forearm.{side}"));
        let j_hd = jidx(skel, &format!("Hand.{side}"));
        let sh_x = if female { 0.158 } else { 0.188 };
        let r_arm = if female { 1.0 } else { 1.14 };

        b.add_skinned_loft(
            &[
                ([sx * (sh_x - 0.032), 1.335, -0.004], 0.048 * r_arm, 0.048 * r_arm, 1.0, 1.0, j_chest, j_clav, 0.5),
                ([sx * (sh_x + 0.004), 1.330, 0.0], 0.048 * r_arm, 0.048 * r_arm, 1.0, 1.0, j_clav, j_ua, 0.55),
                ([sx * (sh_x + 0.022), 1.295, 0.0], 0.044 * r_arm, 0.044 * r_arm, 1.0, 1.0, j_ua, j_ua, 0.0),
                ([sx * (sh_x + 0.026), 1.18, 0.0], 0.039 * r_arm, 0.039 * r_arm, 1.0, 1.0, j_ua, j_ua, 0.0),
                ([sx * (sh_x + 0.028), 1.07, 0.005], 0.035 * r_arm, 0.035 * r_arm, 1.0, 1.0, j_ua, j_fa, 0.5),
                ([sx * (sh_x + 0.032), 0.95, 0.015], 0.034 * r_arm, 0.034 * r_arm, 1.0, 1.0, j_fa, j_fa, 0.0),
                ([sx * (sh_x + 0.035), 0.84, 0.022], 0.024 * r_arm, 0.022 * r_arm, 1.0, 1.0, j_fa, j_hd, 0.55),
                ([sx * (sh_x + 0.035), 0.78, 0.026], 0.022 * r_arm, 0.032 * r_arm, 1.0, 1.0, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.032), 0.72, 0.028], 0.014 * r_arm, 0.024 * r_arm, 1.0, 1.0, j_hd, j_hd, 0.0),
            ],
            16,
            true,
        );
        b.add_skinned_strand(
            &[
                ([sx * (sh_x + 0.026), 0.785, 0.044], 0.011, 0.011, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.018), 0.755, 0.058], 0.009, 0.009, j_hd, j_hd, 0.0),
                ([sx * (sh_x + 0.014), 0.738, 0.064], 0.005, 0.005, j_hd, j_hd, 0.0),
            ],
            8,
        );
    }

    // Welded continuous legs & contoured feet (`y = 0.0..0.88`)
    for (side, sx) in [("L", 1.0f32), ("R", -1.0f32)] {
        let j_th = jidx(skel, &format!("Thigh.{side}"));
        let j_cf = jidx(skel, &format!("Calf.{side}"));
        let j_ft = jidx(skel, &format!("Foot.{side}"));
        let hip_x = if female { 0.095 } else { 0.092 };
        let th_r = if female { 0.082 } else { 0.078 };

        let leg_start = b.vertices.len();
        b.add_skinned_loft(
            &[
                ([sx * hip_x, 0.88, 0.0], th_r, th_r * 1.02, 1.0, 1.05, j_pelv, j_th, 0.65),
                ([sx * hip_x, 0.68, 0.005], th_r * 0.86, th_r * 0.88, 1.0, 1.0, j_th, j_th, 0.0),
                ([sx * hip_x, 0.49, 0.005], 0.052, 0.052, 1.0, 1.0, j_th, j_cf, 0.5),
                ([sx * hip_x, 0.35, -0.006], 0.053, 0.056, 0.95, 1.15, j_cf, j_cf, 0.0),
                ([sx * hip_x, 0.14, -0.004], 0.036, 0.038, 1.0, 1.0, j_cf, j_ft, 0.45),
                ([sx * hip_x, 0.06, 0.006], 0.035, 0.044, 1.0, 1.0, j_ft, j_ft, 0.0),
                ([sx * hip_x, 0.005, 0.035], 0.042, 0.085, 1.25, 0.75, j_ft, j_ft, 0.0),
            ],
            16,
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
        b.add_skinned_ellipsoid([sx * hip_x, 0.024, 0.078], [0.042, 0.024, 0.068], 6, 12, j_ft);
    }

    let mut mesh = b.build();
    let specs: &[(&str, PhysiqueMorphParams, PhysiqueMorphParams)] = if female {
        &[
            (
                "Zero",
                PhysiqueMorphParams { hip_w: 1.0, glute_proj: 0.0, waist_w: 1.0, belly_proj: 0.0, chest_w: 1.0, bust_proj: 0.0, bust_sag: 0.0, thigh_rad: 1.0, arm_rad: 1.0 },
                PhysiqueMorphParams { hip_w: 1.0, glute_proj: 0.0, waist_w: 1.0, belly_proj: 0.0, chest_w: 1.0, bust_proj: 0.0, bust_sag: 0.0, thigh_rad: 1.0, arm_rad: 1.0 },
            ),
            (
                "Petite - Regular",
                PhysiqueMorphParams { hip_w: 0.91, glute_proj: -0.25, waist_w: 0.89, belly_proj: -0.15, chest_w: 0.92, bust_proj: -0.35, bust_sag: 0.0, thigh_rad: 0.90, arm_rad: 0.90 },
                PhysiqueMorphParams { hip_w: 0.99, glute_proj: 0.22, waist_w: 0.95, belly_proj: 0.08, chest_w: 1.01, bust_proj: 0.25, bust_sag: 0.12, thigh_rad: 0.99, arm_rad: 0.97 },
            ),
            (
                "Regular - Athletic",
                PhysiqueMorphParams { hip_w: 0.97, glute_proj: 0.18, waist_w: 0.93, belly_proj: -0.12, chest_w: 1.01, bust_proj: 0.10, bust_sag: 0.05, thigh_rad: 1.00, arm_rad: 0.99 },
                PhysiqueMorphParams { hip_w: 1.06, glute_proj: 0.58, waist_w: 0.98, belly_proj: 0.04, chest_w: 1.08, bust_proj: 0.52, bust_sag: 0.28, thigh_rad: 1.10, arm_rad: 1.07 },
            ),
            (
                "Regular - Chubby",
                PhysiqueMorphParams { hip_w: 1.05, glute_proj: 0.45, waist_w: 1.06, belly_proj: 0.48, chest_w: 1.05, bust_proj: 0.45, bust_sag: 0.30, thigh_rad: 1.08, arm_rad: 1.06 },
                PhysiqueMorphParams { hip_w: 1.18, glute_proj: 1.05, waist_w: 1.18, belly_proj: 1.10, chest_w: 1.15, bust_proj: 1.05, bust_sag: 0.78, thigh_rad: 1.22, arm_rad: 1.18 },
            ),
            (
                "Lusty - Luscious",
                PhysiqueMorphParams { hip_w: 1.04, glute_proj: 0.55, waist_w: 0.93, belly_proj: 0.05, chest_w: 1.04, bust_proj: 0.62, bust_sag: 0.32, thigh_rad: 1.05, arm_rad: 0.98 },
                PhysiqueMorphParams { hip_w: 1.17, glute_proj: 1.25, waist_w: 0.95, belly_proj: 0.22, chest_w: 1.14, bust_proj: 1.35, bust_sag: 0.92, thigh_rad: 1.18, arm_rad: 1.05 },
            ),
        ]
    } else {
        male_physique_morph_specs()
    };

    for &(name, lo, hi) in specs {
        mesh.morph_targets.push(MorphTarget {
            name: format!("{name}_low"),
            pos_deltas: build_physique_morph_delta(&mesh.vertices, female, lo),
        });
        mesh.morph_targets.push(MorphTarget {
            name: format!("{name}_high"),
            pos_deltas: build_physique_morph_delta(&mesh.vertices, female, hi),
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
    for &(name, lo, hi) in male_physique_morph_specs() {
        mesh.morph_targets.push(MorphTarget {
            name: format!("{name}_low"),
            pos_deltas: mesh
                .vertices
                .iter()
                .map(|v| [v.pos[0] * (lo.hip_w - 1.0), 0.0, v.pos[2] * (lo.hip_w - 1.0) * 0.65])
                .collect(),
        });
        mesh.morph_targets.push(MorphTarget {
            name: format!("{name}_high"),
            pos_deltas: mesh
                .vertices
                .iter()
                .map(|v| [v.pos[0] * (hi.hip_w - 1.0), 0.0, v.pos[2] * (hi.hip_w - 1.0) * 0.65])
                .collect(),
        });
    }
    mesh
}

/// Smooth stylized anime/Pokemon head with outward winding, tapered jaw, nose tip, and male ears.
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

    if !female {
        for sx in [-1.0f32, 1.0] {
            b.add_skinned_ellipsoid([sx * 0.094, 1.572, -0.006], [0.012, 0.026, 0.016], 6, 10, j_head);
        }
    }

    b.build()
}

/// Large expressive stylized almond eye patches conformed flush to the head surface.
pub fn gen_stylized_eyes_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let eye_w = if female { 0.023 } else { 0.020 };
    let eye_h = if female { 0.017 } else { 0.0135 };
    let eye_y = if female { 1.584 } else { 1.588 };
    let eye_x = if female { 0.035 } else { 0.034 };

    let gx = 12usize;
    let gy = 10usize;
    for sx in [-1.0f32, 1.0] {
        let base = b.vertices.len() as u32;
        for iy in 0..=gy {
            let v_grid = iy as f32 / gy as f32;
            let dy = (0.5 - v_grid) * 2.0;
            for ix in 0..=gx {
                let u_grid = ix as f32 / gx as f32;
                let dx = (u_grid - 0.5) * 2.0;
                let arch = (1.0 - 0.92 * dx * dx).max(0.0).powf(0.65);
                let cat_tilt = (if female { 0.0030 } else { 0.0010 }) * sx * dx;
                let x = sx * eye_x + dx * eye_w;
                let y = eye_y + dy * eye_h * arch + cat_tilt;
                let bulge = (1.0 - (dx * dx + dy * dy).min(1.0)) * 0.0020;
                let z = head_front_z(female, x, y) + 0.0022 + bulge;
                b.vertices.push(GlbVertex {
                    pos: [x, y, z],
                    uv: [0.5 + dx * 0.44, 0.5 - dy * arch * 0.45],
                    joints: [j_head, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                    ..Default::default()
                });
            }
        }
        let stride = gx + 1;
        let inside = [sx * eye_x, eye_y, 0.02];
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

pub fn gen_stylized_brows_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let thick = if female { 0.0030 } else { 0.0052 };
    let y0 = if female { 1.615 } else { 1.614 };
    for sx in [-1.0f32, 1.0] {
        let pts_xy = [
            (sx * 0.015, y0, 1.0f32),
            (sx * 0.032, y0 + 0.006, 1.05),
            (sx * 0.049, y0 + 0.004, 0.75),
            (sx * 0.060, y0 - 0.002, 0.32),
        ];
        let nodes: Vec<_> = pts_xy
            .iter()
            .map(|&(x, y, sc)| {
                let z = head_front_z(female, x, y) + 0.0030;
                ([x, y, z], thick * sc, thick * 0.65 * sc, j_head, j_head, 0.0)
            })
            .collect();
        b.add_skinned_strand(&nodes, 6);
    }
    b.build()
}

pub fn gen_stylized_mouth_glb(female: bool, skel: Option<&CompiledSkeleton>) -> GlbMesh {
    let mut b = SculptBuf::new();
    let j_head = jidx(skel, "Head");
    let full = if female { 0.0048 } else { 0.0034 };
    let pts_xy = [
        (-0.018f32, 1.525f32, 0.45f32),
        (-0.008, 1.523, 0.95),
        (0.0, 1.522, 1.05),
        (0.008, 1.523, 0.95),
        (0.018, 1.525, 0.45),
    ];
    let nodes: Vec<_> = pts_xy
        .iter()
        .map(|&(x, y, sc)| {
            let z = head_front_z(female, x, y) + 0.0025;
            ([x, y, z], full * sc, full * 0.78 * sc, j_head, j_head, 0.0)
        })
        .collect();
    b.add_skinned_strand(&nodes, 8);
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
    let rx_base = if female { 0.178 } else { 0.164 };
    let rz_base = if female { 0.128 } else { 0.122 };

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
            let (joints, weights) = skin_wrap(frac, ca, sa);
            b.vertices.push(GlbVertex {
                pos: [ca * (rx + half_t), y, sa * (rz + half_t)],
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
            let (joints, weights) = skin_wrap(frac, ca, sa);
            b.vertices.push(GlbVertex {
                pos: [ca * (rx - half_t), y, sa * (rz - half_t)],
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

    b.build()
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
            assert!(eyes.vertices.iter().all(|v| v.norm[2] > 0.6));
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
        let morphed = genitals.evaluate_morphed_vertices(Some("Regular - Muscular"), 0.6);
        assert!(morphed
            .iter()
            .zip(&genitals.vertices)
            .any(|(after, before)| (after.pos[0] - before.pos[0]).abs() > 1e-5
                || (after.pos[2] - before.pos[2]).abs() > 1e-5));
    }
}
