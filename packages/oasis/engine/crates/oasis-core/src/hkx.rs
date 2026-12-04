use crate::skeleton::{
    quat_between_vectors, quat_conj, quat_identity, quat_mul, quat_normalize, quat_rotate_vec3,
    AnimationClip, BoneKeyframe, CompiledSkeleton, Quat,
};
use std::collections::BTreeMap;

const HKX_MAGIC_0: u32 = 0x57E0_E057;
const HKX_MAGIC_1: u32 = 0x10C0_C010;

#[inline]
fn read_u8(b: &[u8], off: usize) -> Result<u8, String> {
    b.get(off).copied().ok_or_else(|| format!("HKX EOF at 0x{off:x}"))
}

#[inline]
fn read_u16(b: &[u8], off: usize) -> Result<u16, String> {
    let s = b.get(off..off + 2).ok_or_else(|| format!("HKX EOF u16 at 0x{off:x}"))?;
    Ok(u16::from_le_bytes([s[0], s[1]]))
}

#[inline]
fn read_i16(b: &[u8], off: usize) -> Result<i16, String> {
    Ok(read_u16(b, off)? as i16)
}

#[inline]
fn read_u32(b: &[u8], off: usize) -> Result<u32, String> {
    let s = b.get(off..off + 4).ok_or_else(|| format!("HKX EOF u32 at 0x{off:x}"))?;
    Ok(u32::from_le_bytes([s[0], s[1], s[2], s[3]]))
}

#[inline]
fn read_i32(b: &[u8], off: usize) -> Result<i32, String> {
    Ok(read_u32(b, off)? as i32)
}

#[inline]
fn read_f32(b: &[u8], off: usize) -> Result<f32, String> {
    let s = b.get(off..off + 4).ok_or_else(|| format!("HKX EOF f32 at 0x{off:x}"))?;
    Ok(f32::from_le_bytes([s[0], s[1], s[2], s[3]]))
}

#[inline]
fn align_up(v: usize, align: usize) -> usize {
    if align <= 1 {
        v
    } else {
        (v + align - 1) & !(align - 1)
    }
}

/// Parsed 64-bit Havok `hk_2010.2.0-r1` packfile.
pub struct HkxPackfile<'a> {
    bytes: &'a [u8],
    data_base: usize,
    local_fixups: BTreeMap<usize, usize>,
    #[allow(dead_code)]
    global_fixups: BTreeMap<usize, (usize, usize)>,
    objects: Vec<(usize, String)>,
}

impl<'a> HkxPackfile<'a> {
    pub fn parse(bytes: &'a [u8]) -> Result<Self, String> {
        if bytes.len() < 64 {
            return Err(format!("HKX too short ({} bytes)", bytes.len()));
        }
        let m0 = read_u32(bytes, 0)?;
        let m1 = read_u32(bytes, 4)?;
        if m0 != HKX_MAGIC_0 || m1 != HKX_MAGIC_1 {
            return Err(format!("Invalid HKX magic: 0x{m0:08X} 0x{m1:08X}"));
        }
        let file_ver = read_u32(bytes, 12)?;
        let ptr_size = read_u8(bytes, 16)?;
        let endian = read_u8(bytes, 17)?;
        let num_sections = read_i32(bytes, 20)?;
        if file_ver != 8 || ptr_size != 8 || endian != 1 {
            return Err(format!(
                "Unsupported HKX header: file_ver={file_ver} ptr_size={ptr_size} endian={endian}"
            ));
        }
        if num_sections <= 0 || 64 + (num_sections as usize) * 48 > bytes.len() {
            return Err(format!("Invalid HKX section count {num_sections}"));
        }

        let mut classnames_sec = None;
        let mut data_sec = None;
        for i in 0..num_sections as usize {
            let off = 64 + i * 48;
            let raw_name = &bytes[off..off + 19];
            let nul = raw_name.iter().position(|&c| c == 0).unwrap_or(raw_name.len());
            let name = std::str::from_utf8(&raw_name[..nul])
                .map_err(|e| format!("Invalid HKX section name: {e}"))?;
            let abs_start = read_u32(bytes, off + 20)? as usize;
            let loc = read_u32(bytes, off + 24)? as usize;
            let glob = read_u32(bytes, off + 28)? as usize;
            let virt = read_u32(bytes, off + 32)? as usize;
            let exp = read_u32(bytes, off + 36)? as usize;
            let tuple = (abs_start, loc, glob, virt, exp);
            match name {
                "__classnames__" => classnames_sec = Some(tuple),
                "__data__" => data_sec = Some(tuple),
                _ => {}
            }
        }

        let (cs_base, cs_len, _, _, _) =
            classnames_sec.ok_or("HKX missing __classnames__ section")?;
        let (dbase, loc_off, glob_off, virt_off, exp_off) =
            data_sec.ok_or("HKX missing __data__ section")?;

        // Parse __classnames__
        let mut cnames = BTreeMap::new();
        let mut pos = cs_base;
        let cs_end = (cs_base + cs_len).min(bytes.len());
        while pos + 5 < cs_end {
            if bytes[pos] == 0xFF {
                break;
            }
            let nstart = pos + 5;
            let Some(rel_end) = bytes[nstart..cs_end].iter().position(|&c| c == 0) else {
                break;
            };
            let nend = nstart + rel_end;
            if let Ok(cname) = std::str::from_utf8(&bytes[nstart..nend]) {
                cnames.insert(nstart - cs_base, cname.to_string());
            }
            pos = nend + 1;
        }

        // Local fixups
        let mut local_fixups = BTreeMap::new();
        let mut lp = dbase + loc_off;
        let l_end = (dbase + glob_off).min(bytes.len());
        while lp + 8 <= l_end {
            let src = read_i32(bytes, lp)?;
            let dst = read_i32(bytes, lp + 4)?;
            lp += 8;
            if src == -1 {
                break;
            }
            if src >= 0 && dst >= 0 {
                local_fixups.insert(src as usize, dst as usize);
            }
        }

        // Global fixups
        let mut global_fixups = BTreeMap::new();
        let mut gp = dbase + glob_off;
        let g_end = (dbase + virt_off).min(bytes.len());
        while gp + 12 <= g_end {
            let src = read_i32(bytes, gp)?;
            let dsec = read_i32(bytes, gp + 4)?;
            let dst = read_i32(bytes, gp + 8)?;
            gp += 12;
            if src == -1 {
                break;
            }
            if src >= 0 && dsec >= 0 && dst >= 0 {
                global_fixups.insert(src as usize, (dsec as usize, dst as usize));
            }
        }

        // Virtual fixups (object table)
        let mut objects = Vec::new();
        let mut vp = dbase + virt_off;
        let v_end = (dbase + exp_off).min(bytes.len());
        while vp + 12 <= v_end {
            let doff = read_i32(bytes, vp)?;
            let _sidx = read_i32(bytes, vp + 4)?;
            let cnoff = read_i32(bytes, vp + 8)?;
            vp += 12;
            if doff == -1 {
                break;
            }
            if doff >= 0 && cnoff >= 0 {
                let cname = cnames
                    .get(&(cnoff as usize))
                    .cloned()
                    .unwrap_or_else(|| format!("@0x{cnoff:x}"));
                objects.push((doff as usize, cname));
            }
        }

        Ok(Self {
            bytes,
            data_base: dbase,
            local_fixups,
            global_fixups,
            objects,
        })
    }

    fn read_cstr(&self, data_off: usize) -> Result<String, String> {
        let abs = self.data_base + data_off;
        if abs >= self.bytes.len() {
            return Err(format!("HKX string offset OOB: 0x{abs:x}"));
        }
        let end = self.bytes[abs..]
            .iter()
            .position(|&c| c == 0)
            .map(|rel| abs + rel)
            .unwrap_or(self.bytes.len());
        Ok(String::from_utf8_lossy(&self.bytes[abs..end]).to_string())
    }

    fn read_qstransform(&self, data_off: usize) -> Result<HkxQsTransform, String> {
        let abs = self.data_base + data_off;
        let pos = [
            read_f32(self.bytes, abs)?,
            read_f32(self.bytes, abs + 4)?,
            read_f32(self.bytes, abs + 8)?,
        ];
        let rot = quat_normalize([
            read_f32(self.bytes, abs + 16)?,
            read_f32(self.bytes, abs + 20)?,
            read_f32(self.bytes, abs + 24)?,
            read_f32(self.bytes, abs + 28)?,
        ]);
        let scale = [
            read_f32(self.bytes, abs + 32)?,
            read_f32(self.bytes, abs + 36)?,
            read_f32(self.bytes, abs + 40)?,
        ];
        Ok(HkxQsTransform { pos, rot, scale })
    }
}

#[derive(Debug, Clone, Copy)]
pub struct HkxQsTransform {
    pub pos: [f32; 3],
    pub rot: Quat,
    pub scale: [f32; 3],
}

impl Default for HkxQsTransform {
    fn default() -> Self {
        Self {
            pos: [0.0; 3],
            rot: quat_identity(),
            scale: [1.0, 1.0, 1.0],
        }
    }
}

#[derive(Debug, Clone)]
pub struct HkxSkeleton {
    pub name: String,
    pub bone_names: Vec<String>,
    pub parent_indices: Vec<i16>,
    pub ref_local: Vec<HkxQsTransform>,
    pub ref_world_pos: Vec<[f32; 3]>,
    pub ref_world_rot: Vec<Quat>,
    pub name_to_idx: BTreeMap<String, usize>,
}

impl HkxSkeleton {
    pub fn from_hkx_bytes(bytes: &[u8]) -> Result<Self, String> {
        let pack = HkxPackfile::parse(bytes)?;
        let mut best: Option<(usize, usize)> = None; // (obj_off, bone_count)
        for (off, cls) in &pack.objects {
            if cls == "hkaSkeleton" {
                let bcnt = read_i32(pack.bytes, pack.data_base + off + 56)? as usize;
                if best.map(|(_, c)| bcnt > c).unwrap_or(true) {
                    best = Some((*off, bcnt));
                }
            }
        }
        let (off, bone_cnt) = best.ok_or("HKX contains no hkaSkeleton")?;
        if bone_cnt == 0 {
            return Err("HKX hkaSkeleton has 0 bones".to_string());
        }

        let name = pack
            .local_fixups
            .get(&(off + 24))
            .and_then(|&no| pack.read_cstr(no).ok())
            .unwrap_or_else(|| "SkyrimSkeleton".to_string());

        let par_ptr = *pack
            .local_fixups
            .get(&(off + 32))
            .ok_or("hkaSkeleton missing m_parentIndices")?;
        let par_cnt = read_i32(pack.bytes, pack.data_base + off + 40)? as usize;
        let bone_ptr = *pack
            .local_fixups
            .get(&(off + 48))
            .ok_or("hkaSkeleton missing m_bones")?;
        let pose_ptr = *pack
            .local_fixups
            .get(&(off + 64))
            .ok_or("hkaSkeleton missing m_referencePose")?;
        let pose_cnt = read_i32(pack.bytes, pack.data_base + off + 72)? as usize;

        if par_cnt != bone_cnt || pose_cnt != bone_cnt {
            return Err(format!(
                "hkaSkeleton array mismatch: bones={bone_cnt} parents={par_cnt} pose={pose_cnt}"
            ));
        }

        let mut parent_indices = Vec::with_capacity(bone_cnt);
        let mut bone_names = Vec::with_capacity(bone_cnt);
        let mut ref_local = Vec::with_capacity(bone_cnt);
        let mut name_to_idx = BTreeMap::new();

        for i in 0..bone_cnt {
            let p = read_i16(pack.bytes, pack.data_base + par_ptr + i * 2)?;
            parent_indices.push(p);

            let bname_off = *pack
                .local_fixups
                .get(&(bone_ptr + i * 16))
                .ok_or_else(|| format!("hkaSkeleton bone[{i}] missing name fixup"))?;
            let bname = pack.read_cstr(bname_off)?;
            name_to_idx.insert(bname.to_ascii_lowercase(), i);
            bone_names.push(bname);

            ref_local.push(pack.read_qstransform(pose_ptr + i * 48)?);
        }

        let mut ref_world_pos = vec![[0.0f32; 3]; bone_cnt];
        let mut ref_world_rot = vec![quat_identity(); bone_cnt];
        for i in 0..bone_cnt {
            let p = parent_indices[i];
            if p >= 0 && (p as usize) < i {
                let pi = p as usize;
                ref_world_rot[i] = quat_normalize(quat_mul(ref_world_rot[pi], ref_local[i].rot));
                let rp = quat_rotate_vec3(ref_world_rot[pi], ref_local[i].pos);
                ref_world_pos[i] = [
                    ref_world_pos[pi][0] + rp[0],
                    ref_world_pos[pi][1] + rp[1],
                    ref_world_pos[pi][2] + rp[2],
                ];
            } else {
                ref_world_rot[i] = ref_local[i].rot;
                ref_world_pos[i] = ref_local[i].pos;
            }
        }

        Ok(Self {
            name,
            bone_names,
            parent_indices,
            ref_local,
            ref_world_pos,
            ref_world_rot,
            name_to_idx,
        })
    }
}

#[derive(Debug, Clone)]
pub struct HkxAnimation {
    pub duration_s: f32,
    pub num_tracks: usize,
    pub num_frames: usize,
    pub frame_duration_s: f32,
    pub blend_hint: u8,
    pub track_to_bone: Vec<i16>,
    pub annotation_track_names: Vec<String>,
    /// Row-major `[frame][track]`.
    pub frames: Vec<Vec<HkxQsTransform>>,
}

#[inline]
fn unpack_quat32(b: &[u8], off: usize) -> Result<Quat, String> {
    let v = read_u32(b, off)?;
    let x = ((v >> 21) & 0x7FF) as i32;
    let y = ((v >> 10) & 0x7FF) as i32;
    let z = (v & 0x3FF) as i32;
    let sx = if x >= 1024 { x - 2048 } else { x } as f32 / 1023.0;
    let sy = if y >= 1024 { y - 2048 } else { y } as f32 / 1023.0;
    let sz = if z >= 512 { z - 1024 } else { z } as f32 / 511.0;
    let w2 = (1.0 - sx * sx - sy * sy - sz * sz).max(0.0);
    Ok(quat_normalize([sx, sy, sz, w2.sqrt()]))
}

#[inline]
fn unpack_quat40(b: &[u8], off: usize) -> Result<Quat, String> {
    let s = b.get(off..off + 5).ok_or_else(|| format!("QUAT40 EOF at 0x{off:x}"))?;
    let val: u64 = (s[0] as u64)
        | ((s[1] as u64) << 8)
        | ((s[2] as u64) << 16)
        | ((s[3] as u64) << 24)
        | ((s[4] as u64) << 32);

    const SCALE: f32 = std::f32::consts::FRAC_1_SQRT_2 / 2047.0;
    let a = ((val & 0xFFF) as i32 - 2047) as f32 * SCALE;
    let b_c = (((val >> 12) & 0xFFF) as i32 - 2047) as f32 * SCALE;
    let c = (((val >> 24) & 0xFFF) as i32 - 2047) as f32 * SCALE;
    let shift = ((val >> 36) & 0x3) as usize;
    let neg = ((val >> 38) & 0x1) != 0;

    let sum2 = (a * a + b_c * b_c + c * c).min(1.0);
    let mut missing = (1.0 - sum2).sqrt();
    if neg {
        missing = -missing;
    }

    let q = match shift {
        0 => [missing, a, b_c, c],
        1 => [a, missing, b_c, c],
        2 => [a, b_c, missing, c],
        _ => [a, b_c, c, missing],
    };
    Ok(quat_normalize(q))
}

#[inline]
fn unpack_quat48(b: &[u8], off: usize) -> Result<Quat, String> {
    let u0 = read_u16(b, off)?;
    let u1 = read_u16(b, off + 2)?;
    let u2 = read_u16(b, off + 4)?;

    const SCALE: f32 = std::f32::consts::FRAC_1_SQRT_2 / 16383.0;
    let a = ((u0 & 0x7FFF) as i32 - 16383) as f32 * SCALE;
    let b_c = ((u1 & 0x7FFF) as i32 - 16383) as f32 * SCALE;
    let c = ((u2 & 0x7FFF) as i32 - 16383) as f32 * SCALE;

    let shift = (((u0 >> 15) & 1) as usize) | ((((u1 >> 15) & 1) as usize) << 1);
    let neg = ((u2 >> 15) & 1) != 0;

    let sum2 = (a * a + b_c * b_c + c * c).min(1.0);
    let mut missing = (1.0 - sum2).sqrt();
    if neg {
        missing = -missing;
    }

    let q = match shift {
        0 => [missing, a, b_c, c],
        1 => [a, missing, b_c, c],
        2 => [a, b_c, missing, c],
        _ => [a, b_c, c, missing],
    };
    Ok(quat_normalize(q))
}

#[inline]
fn unpack_quat_any(b: &[u8], cur: &mut usize, qtype: u8) -> Result<Quat, String> {
    match qtype {
        0 => {
            *cur = align_up(*cur, 4);
            let q = unpack_quat32(b, *cur)?;
            *cur += 4;
            Ok(q)
        }
        1 => {
            let q = unpack_quat40(b, *cur)?;
            *cur += 5;
            Ok(q)
        }
        2 => {
            *cur = align_up(*cur, 2);
            let q = unpack_quat48(b, *cur)?;
            *cur += 6;
            Ok(q)
        }
        3 => {
            // QUAT24 (3 bytes: 7+7+7+2+1)
            let s = b.get(*cur..*cur + 3).ok_or_else(|| format!("QUAT24 EOF at 0x{:x}", *cur))?;
            let val = (s[0] as u32) | ((s[1] as u32) << 8) | ((s[2] as u32) << 16);
            *cur += 3;
            const SCALE: f32 = std::f32::consts::FRAC_1_SQRT_2 / 63.0;
            let a = ((val & 0x7F) as i32 - 63) as f32 * SCALE;
            let bc = (((val >> 7) & 0x7F) as i32 - 63) as f32 * SCALE;
            let c = (((val >> 14) & 0x7F) as i32 - 63) as f32 * SCALE;
            let shift = ((val >> 21) & 0x3) as usize;
            let neg = ((val >> 23) & 1) != 0;
            let mut missing = (1.0 - (a * a + bc * bc + c * c).min(1.0)).sqrt();
            if neg {
                missing = -missing;
            }
            Ok(quat_normalize(match shift {
                0 => [missing, a, bc, c],
                1 => [a, missing, bc, c],
                2 => [a, bc, missing, c],
                _ => [a, bc, c, missing],
            }))
        }
        4 => {
            *cur = align_up(*cur, 2);
            let val = read_u16(b, *cur)?;
            *cur += 2;
            const SCALE: f32 = std::f32::consts::FRAC_1_SQRT_2 / 7.0;
            let a = ((val & 0xF) as i32 - 7) as f32 * SCALE;
            let bc = (((val >> 4) & 0xF) as i32 - 7) as f32 * SCALE;
            let c = (((val >> 8) & 0xF) as i32 - 7) as f32 * SCALE;
            let shift = ((val >> 12) & 0x3) as usize;
            let neg = ((val >> 14) & 1) != 0;
            let mut missing = (1.0 - (a * a + bc * bc + c * c).min(1.0)).sqrt();
            if neg {
                missing = -missing;
            }
            Ok(quat_normalize(match shift {
                0 => [missing, a, bc, c],
                1 => [a, missing, bc, c],
                2 => [a, bc, missing, c],
                _ => [a, bc, c, missing],
            }))
        }
        5 => {
            *cur = align_up(*cur, 4);
            let q = quat_normalize([
                read_f32(b, *cur)?,
                read_f32(b, *cur + 4)?,
                read_f32(b, *cur + 8)?,
                read_f32(b, *cur + 12)?,
            ]);
            *cur += 16;
            Ok(q)
        }
        other => Err(format!("Unsupported Havok quaternion quantization type {other}")),
    }
}

fn find_span(n_cp: usize, degree: usize, u: f32, knots: &[u8]) -> usize {
    let n = n_cp - 1;
    if u >= knots[n + 1] as f32 {
        return n;
    }
    if u <= knots[degree] as f32 {
        return degree;
    }
    let mut low = degree;
    let mut high = n + 1;
    let mut mid = (low + high) / 2;
    while u < knots[mid] as f32 || u >= knots[mid + 1] as f32 {
        if u < knots[mid] as f32 {
            high = mid;
        } else {
            low = mid;
        }
        mid = (low + high) / 2;
    }
    mid
}

fn basis_functions(span: usize, u: f32, degree: usize, knots: &[u8]) -> [f32; 8] {
    let mut n_out = [0.0f32; 8];
    let mut left = [0.0f32; 8];
    let mut right = [0.0f32; 8];
    n_out[0] = 1.0;
    for j in 1..=degree {
        left[j] = u - knots[span + 1 - j] as f32;
        right[j] = knots[span + j] as f32 - u;
        let mut saved = 0.0f32;
        for r in 0..j {
            let denom = right[r + 1] + left[j - r];
            let temp = if denom.abs() > 1e-6 {
                n_out[r] / denom
            } else {
                0.0
            };
            n_out[r] = saved + right[r + 1] * temp;
            saved = left[j - r] * temp;
        }
        n_out[j] = saved;
    }
    n_out
}

enum Vec3Track {
    Constant([f32; 3]),
    Spline {
        static_vals: [f32; 3],
        degree: usize,
        knots: Vec<u8>,
        control_points: Vec<[f32; 3]>,
    },
}

impl Vec3Track {
    fn eval(&self, u: f32) -> [f32; 3] {
        match self {
            Vec3Track::Constant(v) => *v,
            Vec3Track::Spline {
                static_vals,
                degree,
                knots,
                control_points,
            } => {
                if control_points.is_empty() {
                    return *static_vals;
                }
                let span = find_span(control_points.len(), *degree, u, knots);
                let weights = basis_functions(span, u, *degree, knots);
                let mut out = [0.0f32; 3];
                for i in 0..=*degree {
                    let cp = control_points[span - *degree + i];
                    let w = weights[i];
                    out[0] += cp[0] * w;
                    out[1] += cp[1] * w;
                    out[2] += cp[2] * w;
                }
                out
            }
        }
    }
}

enum QuatTrack {
    Constant(Quat),
    Spline {
        degree: usize,
        knots: Vec<u8>,
        control_points: Vec<Quat>,
    },
}

impl QuatTrack {
    fn eval(&self, u: f32) -> Quat {
        match self {
            QuatTrack::Constant(q) => *q,
            QuatTrack::Spline {
                degree,
                knots,
                control_points,
            } => {
                if control_points.is_empty() {
                    return quat_identity();
                }
                let span = find_span(control_points.len(), *degree, u, knots);
                let weights = basis_functions(span, u, *degree, knots);
                let ref_q = control_points[span - *degree];
                let mut acc = [0.0f32; 4];
                for i in 0..=*degree {
                    let mut cp = control_points[span - *degree + i];
                    let dot = ref_q[0] * cp[0]
                        + ref_q[1] * cp[1]
                        + ref_q[2] * cp[2]
                        + ref_q[3] * cp[3];
                    if dot < 0.0 {
                        cp = [-cp[0], -cp[1], -cp[2], -cp[3]];
                    }
                    let w = weights[i];
                    acc[0] += cp[0] * w;
                    acc[1] += cp[1] * w;
                    acc[2] += cp[2] * w;
                    acc[3] += cp[3] * w;
                }
                quat_normalize(acc)
            }
        }
    }
}

fn decode_vec3_track(
    data: &[u8],
    cur: &mut usize,
    mask: u8,
    quant_type: u8,
    default_val: [f32; 3],
) -> Result<Vec3Track, String> {
    let has_spline = (mask & 0xF0) != 0;
    let has_static = (mask & 0x0F) != 0;
    if !has_spline && !has_static {
        return Ok(Vec3Track::Constant(default_val));
    }

    if !has_spline {
        let mut vals = default_val;
        for c in 0..3 {
            if (mask & (1 << c)) != 0 {
                vals[c] = read_f32(data, *cur)?;
                *cur += 4;
            }
        }
        *cur = align_up(*cur, 4);
        return Ok(Vec3Track::Constant(vals));
    }

    let num_items = read_u16(data, *cur)? as usize;
    *cur += 2;
    let degree = read_u8(data, *cur)? as usize;
    *cur += 1;
    let n_cp = num_items + 1;
    let n_knots = num_items + degree + 2;
    let knots = data
        .get(*cur..*cur + n_knots)
        .ok_or_else(|| format!("HKX spline knots EOF at 0x{:x}", *cur))?
        .to_vec();
    *cur += n_knots;
    *cur = align_up(*cur, 4);

    let mut static_vals = default_val;
    let mut mins = [0.0f32; 3];
    let mut maxs = [0.0f32; 3];
    let mut spline_axes = [false; 3];

    for c in 0..3 {
        if (mask & (1 << (4 + c))) != 0 {
            spline_axes[c] = true;
            mins[c] = read_f32(data, *cur)?;
            maxs[c] = read_f32(data, *cur + 4)?;
            *cur += 8;
        } else if (mask & (1 << c)) != 0 {
            static_vals[c] = read_f32(data, *cur)?;
            *cur += 4;
        }
    }

    let mut control_points = vec![static_vals; n_cp];
    match quant_type {
        0 => {
            // 8-bit unsigned
            for cp in control_points.iter_mut() {
                for c in 0..3 {
                    if spline_axes[c] {
                        let q = read_u8(data, *cur)? as f32 / 255.0;
                        *cur += 1;
                        cp[c] = mins[c] + (maxs[c] - mins[c]) * q;
                    }
                }
            }
        }
        1 => {
            // 16-bit unsigned
            for cp in control_points.iter_mut() {
                for c in 0..3 {
                    if spline_axes[c] {
                        let q = read_u16(data, *cur)? as f32 / 65535.0;
                        *cur += 2;
                        cp[c] = mins[c] + (maxs[c] - mins[c]) * q;
                    }
                }
            }
        }
        other => return Err(format!("Unsupported scalar quantization type {other}")),
    }
    *cur = align_up(*cur, 4);

    Ok(Vec3Track::Spline {
        static_vals,
        degree,
        knots,
        control_points,
    })
}

fn decode_quat_track(
    data: &[u8],
    cur: &mut usize,
    mask: u8,
    quant_type: u8,
) -> Result<QuatTrack, String> {
    let has_spline = (mask & 0xF0) != 0;
    let has_static = (mask & 0x0F) != 0;
    if !has_spline && !has_static {
        return Ok(QuatTrack::Constant(quat_identity()));
    }

    if !has_spline {
        let q = unpack_quat_any(data, cur, quant_type)?;
        *cur = align_up(*cur, 4);
        return Ok(QuatTrack::Constant(q));
    }

    let num_items = read_u16(data, *cur)? as usize;
    *cur += 2;
    let degree = read_u8(data, *cur)? as usize;
    *cur += 1;
    let n_cp = num_items + 1;
    let n_knots = num_items + degree + 2;
    let knots = data
        .get(*cur..*cur + n_knots)
        .ok_or_else(|| format!("HKX quat knots EOF at 0x{:x}", *cur))?
        .to_vec();
    *cur += n_knots;

    let mut control_points = Vec::with_capacity(n_cp);
    for _ in 0..n_cp {
        control_points.push(unpack_quat_any(data, cur, quant_type)?);
    }
    *cur = align_up(*cur, 4);

    Ok(QuatTrack::Spline {
        degree,
        knots,
        control_points,
    })
}

impl HkxAnimation {
    pub fn from_hkx_bytes(bytes: &[u8]) -> Result<Self, String> {
        let pack = HkxPackfile::parse(bytes)?;

        // Optional hkaAnimationBinding
        let mut track_to_bone = Vec::new();
        let mut blend_hint = 0u8;
        if let Some((bind_off, _)) = pack
            .objects
            .iter()
            .find(|(_, c)| c == "hkaAnimationBinding")
        {
            let cnt = read_i32(pack.bytes, pack.data_base + bind_off + 40)? as usize;
            if cnt > 0 {
                if let Some(&ptr) = pack.local_fixups.get(&(bind_off + 32)) {
                    for i in 0..cnt {
                        track_to_bone.push(read_i16(pack.bytes, pack.data_base + ptr + i * 2)?);
                    }
                }
            }
            blend_hint = read_u8(pack.bytes, pack.data_base + bind_off + 64)?;
        }

        let (anim_off, anim_cls) = pack
            .objects
            .iter()
            .find(|(_, c)| {
                *c == "hkaSplineCompressedAnimation" || *c == "hkaInterleavedUncompressedAnimation"
            })
            .cloned()
            .ok_or("HKX contains no supported hkaAnimation")?;

        let anim_type = read_i32(pack.bytes, pack.data_base + anim_off + 16)?;
        let duration_s = read_f32(pack.bytes, pack.data_base + anim_off + 20)?;
        let num_tracks = read_i32(pack.bytes, pack.data_base + anim_off + 24)? as usize;
        let num_float_tracks = read_i32(pack.bytes, pack.data_base + anim_off + 28)? as usize;

        let mut annotation_track_names = Vec::new();
        let ann_cnt = read_i32(pack.bytes, pack.data_base + anim_off + 48)? as usize;
        if ann_cnt > 0 {
            if let Some(&ann_ptr) = pack.local_fixups.get(&(anim_off + 40)) {
                for i in 0..ann_cnt {
                    let name = pack
                        .local_fixups
                        .get(&(ann_ptr + i * 24))
                        .and_then(|&no| pack.read_cstr(no).ok())
                        .unwrap_or_default();
                    annotation_track_names.push(name);
                }
            }
        }

        if anim_cls == "hkaInterleavedUncompressedAnimation" || anim_type == 1 {
            let total_transforms = read_i32(pack.bytes, pack.data_base + anim_off + 64)? as usize;
            let tr_ptr = *pack
                .local_fixups
                .get(&(anim_off + 56))
                .ok_or("Interleaved HKX missing m_transforms")?;
            if num_tracks == 0 || total_transforms < num_tracks {
                return Err("Interleaved HKX has invalid track/transform counts".to_string());
            }
            let num_frames = total_transforms / num_tracks;
            let frame_duration_s = if num_frames > 1 {
                duration_s / (num_frames - 1) as f32
            } else {
                1.0 / 30.0
            };
            let mut frames = Vec::with_capacity(num_frames);
            for fi in 0..num_frames {
                let mut row = Vec::with_capacity(num_tracks);
                for ti in 0..num_tracks {
                    row.push(pack.read_qstransform(tr_ptr + (fi * num_tracks + ti) * 48)?);
                }
                frames.push(row);
            }
            return Ok(Self {
                duration_s,
                num_tracks,
                num_frames,
                frame_duration_s,
                blend_hint,
                track_to_bone,
                annotation_track_names,
                frames,
            });
        }

        // hkaSplineCompressedAnimation (anim_type == 5)
        let num_frames = read_i32(pack.bytes, pack.data_base + anim_off + 56)? as usize;
        let num_blocks = read_i32(pack.bytes, pack.data_base + anim_off + 60)? as usize;
        let max_frames_per_block = read_i32(pack.bytes, pack.data_base + anim_off + 64)? as usize;
        let mask_and_quant_size = read_i32(pack.bytes, pack.data_base + anim_off + 68)? as usize;
        let frame_duration_s = read_f32(pack.bytes, pack.data_base + anim_off + 80)?;
        let boff_ptr = *pack
            .local_fixups
            .get(&(anim_off + 88))
            .ok_or("Spline HKX missing m_blockOffsets")?;
        let data_ptr = *pack
            .local_fixups
            .get(&(anim_off + 152))
            .ok_or("Spline HKX missing m_data")?;
        let data_len = read_i32(pack.bytes, pack.data_base + anim_off + 160)? as usize;

        let m_data = pack
            .bytes
            .get(pack.data_base + data_ptr..pack.data_base + data_ptr + data_len)
            .ok_or("Spline HKX m_data OOB")?;

        let mut block_offsets = Vec::with_capacity(num_blocks);
        for bi in 0..num_blocks {
            block_offsets.push(read_u32(pack.bytes, pack.data_base + boff_ptr + bi * 4)? as usize);
        }

        let mut frames = Vec::with_capacity(num_frames);
        let mut remaining_frames = num_frames;

        for bi in 0..num_blocks {
            let b_start = block_offsets[bi];
            let b_end = if bi + 1 < num_blocks {
                block_offsets[bi + 1]
            } else {
                m_data.len()
            };
            if b_start > b_end || b_end > m_data.len() {
                return Err(format!("Spline HKX block[{bi}] bounds invalid"));
            }

            let block_slice = &m_data[b_start..b_end];
            let mut cur = 0usize;

            let mut masks = Vec::with_capacity(num_tracks);
            for _ in 0..num_tracks {
                let qt = read_u8(block_slice, cur)?;
                let pm = read_u8(block_slice, cur + 1)?;
                let rm = read_u8(block_slice, cur + 2)?;
                let sm = read_u8(block_slice, cur + 3)?;
                cur += 4;
                masks.push((qt, pm, rm, sm));
            }
            cur = cur.max(mask_and_quant_size);
            cur = align_up(cur, 4);

            let mut pos_tracks = Vec::with_capacity(num_tracks);
            let mut rot_tracks = Vec::with_capacity(num_tracks);
            let mut scl_tracks = Vec::with_capacity(num_tracks);

            for &(qt, pm, rm, sm) in &masks {
                let pos_q = qt & 0x03;
                let rot_q = (qt >> 2) & 0x0F;
                let scl_q = (qt >> 6) & 0x03;
                pos_tracks.push(decode_vec3_track(
                    block_slice,
                    &mut cur,
                    pm,
                    pos_q,
                    [0.0, 0.0, 0.0],
                )?);
                rot_tracks.push(decode_quat_track(block_slice, &mut cur, rm, rot_q)?);
                scl_tracks.push(decode_vec3_track(
                    block_slice,
                    &mut cur,
                    sm,
                    scl_q,
                    [1.0, 1.0, 1.0],
                )?);
            }

            let left_in_block = block_slice.len().saturating_sub(cur);
            if num_float_tracks == 0 && left_in_block > 16 {
                return Err(format!(
                    "Spline HKX block[{bi}] cursor desync: decoded {cur} of {} bytes",
                    block_slice.len()
                ));
            }

            let frames_this_block = if bi + 1 < num_blocks {
                (max_frames_per_block - 1).min(remaining_frames)
            } else {
                remaining_frames
            };

            for lf in 0..frames_this_block {
                let u = lf as f32;
                let mut row = Vec::with_capacity(num_tracks);
                for ti in 0..num_tracks {
                    row.push(HkxQsTransform {
                        pos: pos_tracks[ti].eval(u),
                        rot: rot_tracks[ti].eval(u),
                        scale: scl_tracks[ti].eval(u),
                    });
                }
                frames.push(row);
            }
            remaining_frames = remaining_frames.saturating_sub(frames_this_block);
        }

        Ok(Self {
            duration_s,
            num_tracks,
            num_frames: frames.len(),
            frame_duration_s,
            blend_hint,
            track_to_bone,
            annotation_track_names,
            frames,
        })
    }
}

const SKYRIM_TO_OASIS_BONES: &[(&str, &str)] = &[
    ("NPC Pelvis [Pelv]", "Pelvis"),
    ("NPC Spine [Spn0]", "Spine0"),
    ("NPC Spine1 [Spn1]", "Spine1"),
    ("NPC Spine2 [Spn2]", "Chest"),
    ("NPC Neck [Neck]", "Neck"),
    ("NPC Head [Head]", "Head"),
    ("NPC L Clavicle [LClv]", "Clavicle.L"),
    ("NPC L UpperArm [LUar]", "UpperArm.L"),
    ("NPC L Forearm [LLar]", "Forearm.L"),
    ("NPC L Hand [LHnd]", "Hand.L"),
    ("NPC R Clavicle [RClv]", "Clavicle.R"),
    ("NPC R UpperArm [RUar]", "UpperArm.R"),
    ("NPC R Forearm [RLar]", "Forearm.R"),
    ("NPC R Hand [RHnd]", "Hand.R"),
    ("Weapon", "WeaponHand.R"),
    ("NPC L Thigh [LThg]", "Thigh.L"),
    ("NPC L Calf [LClf]", "Calf.L"),
    ("NPC L Foot [Lft ]", "Foot.L"),
    ("NPC R Thigh [RThg]", "Thigh.R"),
    ("NPC R Calf [RClf]", "Calf.R"),
    ("NPC R Foot [Rft ]", "Foot.R"),
];

/// Convert Skyrim world-space quaternion (`+X right, +Y fwd, +Z up`) to Oasis world-space
/// (`+X left, +Y up, +Z fwd`) using proper orthogonal axis permutation `(-x, z, y)` (`det = +1`).
#[inline]
fn skyrim_quat_to_oasis(q: Quat) -> Quat {
    quat_normalize([-q[0], q[2], q[1], q[3]])
}

#[inline]
fn skyrim_vec_to_oasis(v: [f32; 3], scale: f32) -> [f32; 3] {
    [-v[0] * scale, v[2] * scale, v[1] * scale]
}

pub fn retarget_hkx_to_oasis(
    skyrim_skel: &HkxSkeleton,
    anim: &HkxAnimation,
    oasis_skel: &CompiledSkeleton,
    clip_name: &str,
    looping: bool,
    strip_root_xz: bool,
) -> Result<AnimationClip, String> {
    if anim.frames.is_empty() {
        return Err(format!("HKX animation '{clip_name}' has 0 frames"));
    }

    let n_sky = skyrim_skel.bone_names.len();
    // Map each Skyrim bone index -> animation track index
    let mut bone_to_track: Vec<Option<usize>> = vec![None; n_sky];
    if !anim.track_to_bone.is_empty() {
        for (ti, &bi) in anim.track_to_bone.iter().enumerate() {
            if bi >= 0 && (bi as usize) < n_sky && ti < anim.num_tracks {
                bone_to_track[bi as usize] = Some(ti);
            }
        }
    } else if anim.annotation_track_names.iter().any(|s| !s.is_empty()) {
        for (ti, tname) in anim.annotation_track_names.iter().enumerate() {
            if ti >= anim.num_tracks {
                break;
            }
            if let Some(&bi) = skyrim_skel.name_to_idx.get(&tname.to_ascii_lowercase()) {
                bone_to_track[bi] = Some(ti);
            }
        }
    } else {
        for bi in 0..n_sky.min(anim.num_tracks) {
            bone_to_track[bi] = Some(bi);
        }
    }

    // Build Oasis bone -> Skyrim bone index mapping
    let mut oasis_to_sky: Vec<Option<usize>> = vec![None; oasis_skel.names.len()];
    for &(sky_name, oasis_name) in SKYRIM_TO_OASIS_BONES {
        if let (Some(&si), Some(oi)) = (
            skyrim_skel.name_to_idx.get(&sky_name.to_ascii_lowercase()),
            oasis_skel.bone_index(oasis_name),
        ) {
            oasis_to_sky[oi] = Some(si);
        }
    }

    let pelvis_si = skyrim_skel
        .name_to_idx
        .get("npc pelvis [pelv]")
        .copied()
        .ok_or("Skyrim skeleton missing NPC Pelvis [Pelv]")?;
    let com_si = skyrim_skel
        .name_to_idx
        .get("npc com [com ]")
        .copied()
        .unwrap_or(pelvis_si);
    let oasis_pelvis_y = oasis_skel
        .bone_index("Pelvis")
        .map(|i| oasis_skel.rest_world_pos[i][1])
        .unwrap_or(0.90);
    let sky_pelvis_z = skyrim_skel.ref_world_pos[com_si][2].max(1.0);
    let pos_scale = oasis_pelvis_y / sky_pelvis_z;

    // Align Skyrim reference limb directions onto Oasis bind limb directions.
    let mut align = vec![quat_identity(); oasis_skel.names.len()];
    const LIMB_ALIGN: &[(&str, &str, &str, &str)] = &[
        ("UpperArm.L", "Forearm.L", "NPC L UpperArm [LUar]", "NPC L Forearm [LLar]"),
        ("Forearm.L", "Hand.L", "NPC L Forearm [LLar]", "NPC L Hand [LHnd]"),
        ("UpperArm.R", "Forearm.R", "NPC R UpperArm [RUar]", "NPC R Forearm [RLar]"),
        ("Forearm.R", "Hand.R", "NPC R Forearm [RLar]", "NPC R Hand [RHnd]"),
        ("Thigh.L", "Calf.L", "NPC L Thigh [LThg]", "NPC L Calf [LClf]"),
        ("Calf.L", "Foot.L", "NPC L Calf [LClf]", "NPC L Foot [Lft ]"),
        ("Thigh.R", "Calf.R", "NPC R Thigh [RThg]", "NPC R Calf [RClf]"),
        ("Calf.R", "Foot.R", "NPC R Calf [RClf]", "NPC R Foot [Rft ]"),
    ];
    for &(ob, oc, sb, sc) in LIMB_ALIGN {
        let obi = oasis_skel
            .bone_index(ob)
            .ok_or_else(|| format!("Oasis skeleton missing bone '{ob}'"))?;
        let oci = oasis_skel
            .bone_index(oc)
            .ok_or_else(|| format!("Oasis skeleton missing bone '{oc}'"))?;
        let sbi = *skyrim_skel
            .name_to_idx
            .get(&sb.to_ascii_lowercase())
            .ok_or_else(|| format!("Skyrim skeleton missing bone '{sb}'"))?;
        let sci = *skyrim_skel
            .name_to_idx
            .get(&sc.to_ascii_lowercase())
            .ok_or_else(|| format!("Skyrim skeleton missing bone '{sc}'"))?;

        let oasis_dir = oasis_skel.rest_local_pos[oci];
        let sky_diff = [
            skyrim_skel.ref_world_pos[sci][0] - skyrim_skel.ref_world_pos[sbi][0],
            skyrim_skel.ref_world_pos[sci][1] - skyrim_skel.ref_world_pos[sbi][1],
            skyrim_skel.ref_world_pos[sci][2] - skyrim_skel.ref_world_pos[sbi][2],
        ];
        let sky_dir = skyrim_vec_to_oasis(sky_diff, 1.0);
        align[obi] = quat_between_vectors(oasis_dir, sky_dir);
    }
    for &(dst, src) in &[
        ("Hand.L", "Forearm.L"),
        ("Hand.R", "Forearm.R"),
        ("WeaponHand.R", "Hand.R"),
        ("Foot.L", "Calf.L"),
        ("Foot.R", "Calf.R"),
    ] {
        let di = oasis_skel
            .bone_index(dst)
            .ok_or_else(|| format!("Oasis skeleton missing bone '{dst}'"))?;
        let si = oasis_skel
            .bone_index(src)
            .ok_or_else(|| format!("Oasis skeleton missing bone '{src}'"))?;
        align[di] = align[si];
    }

    let mut tracks: BTreeMap<String, Vec<BoneKeyframe>> = BTreeMap::new();
    for (oi, m) in oasis_to_sky.iter().enumerate() {
        if m.is_some() {
            tracks.insert(oasis_skel.names[oi].clone(), Vec::with_capacity(anim.frames.len()));
        }
    }

    let n_frames = anim.frames.len();
    let frame_dt = if n_frames > 1 {
        anim.duration_s / (n_frames - 1) as f32
    } else {
        0.0
    };

    let mut prev_local_rot = vec![quat_identity(); oasis_skel.names.len()];
    let mut raw_pelvis_offsets = Vec::with_capacity(n_frames);

    for (fi, frame) in anim.frames.iter().enumerate() {
        let t = (fi as f32 * frame_dt).min(anim.duration_s);

        let mut sky_world_pos = vec![[0.0f32; 3]; n_sky];
        let mut sky_world_rot = vec![quat_identity(); n_sky];

        for si in 0..n_sky {
            let local_tr = if let Some(ti) = bone_to_track[si] {
                let tr = frame[ti];
                if anim.blend_hint == 1 {
                    let rl = skyrim_skel.ref_local[si];
                    HkxQsTransform {
                        pos: [rl.pos[0] + tr.pos[0], rl.pos[1] + tr.pos[1], rl.pos[2] + tr.pos[2]],
                        rot: quat_normalize(quat_mul(rl.rot, tr.rot)),
                        scale: tr.scale,
                    }
                } else {
                    tr
                }
            } else {
                skyrim_skel.ref_local[si]
            };

            let p = skyrim_skel.parent_indices[si];
            if p >= 0 && (p as usize) < si {
                let pi = p as usize;
                sky_world_rot[si] = quat_normalize(quat_mul(sky_world_rot[pi], local_tr.rot));
                let rp = quat_rotate_vec3(sky_world_rot[pi], local_tr.pos);
                sky_world_pos[si] = [
                    sky_world_pos[pi][0] + rp[0],
                    sky_world_pos[pi][1] + rp[1],
                    sky_world_pos[pi][2] + rp[2],
                ];
            } else {
                sky_world_rot[si] = local_tr.rot;
                sky_world_pos[si] = local_tr.pos;
            }
        }

        let pelv_dp = [
            sky_world_pos[pelvis_si][0] - skyrim_skel.ref_world_pos[pelvis_si][0],
            sky_world_pos[pelvis_si][1] - skyrim_skel.ref_world_pos[pelvis_si][1],
            sky_world_pos[pelvis_si][2] - skyrim_skel.ref_world_pos[pelvis_si][2],
        ];
        raw_pelvis_offsets.push(skyrim_vec_to_oasis(pelv_dp, pos_scale));

        let mut oasis_world_rot = vec![quat_identity(); oasis_skel.names.len()];
        for oi in 0..oasis_skel.names.len() {
            let parent_world = oasis_skel.parent_indices[oi]
                .map(|pi| oasis_world_rot[pi])
                .unwrap_or_else(quat_identity);

            if let Some(si) = oasis_to_sky[oi] {
                let q_delta_sky = quat_normalize(quat_mul(
                    sky_world_rot[si],
                    quat_conj(skyrim_skel.ref_world_rot[si]),
                ));
                let ow = quat_normalize(quat_mul(skyrim_quat_to_oasis(q_delta_sky), align[oi]));
                oasis_world_rot[oi] = ow;

                let mut ol = quat_normalize(quat_mul(quat_conj(parent_world), ow));
                if fi > 0 {
                    let dot = ol[0] * prev_local_rot[oi][0]
                        + ol[1] * prev_local_rot[oi][1]
                        + ol[2] * prev_local_rot[oi][2]
                        + ol[3] * prev_local_rot[oi][3];
                    if dot < 0.0 {
                        ol = [-ol[0], -ol[1], -ol[2], -ol[3]];
                    }
                }
                prev_local_rot[oi] = ol;

                tracks.get_mut(&oasis_skel.names[oi]).unwrap().push(BoneKeyframe {
                    time_s: t,
                    rot_deg: [0.0, 0.0, 0.0],
                    rot_quat: Some(ol),
                    pos_offset: [0.0, 0.0, 0.0],
                });
            } else {
                oasis_world_rot[oi] = parent_world;
            }
        }
    }

    if let Some(pelv_keys) = tracks.get_mut("Pelvis") {
        let p0 = raw_pelvis_offsets.first().copied().unwrap_or([0.0; 3]);
        let p_last = raw_pelvis_offsets.last().copied().unwrap_or(p0);
        let denom = (n_frames.saturating_sub(1)).max(1) as f32;
        for (fi, k) in pelv_keys.iter_mut().enumerate() {
            let mut off = raw_pelvis_offsets[fi];
            if strip_root_xz {
                let alpha = fi as f32 / denom;
                let drift_x = p0[0] + (p_last[0] - p0[0]) * alpha;
                let drift_z = p0[2] + (p_last[2] - p0[2]) * alpha;
                off[0] -= drift_x;
                off[2] -= drift_z;
            }
            k.pos_offset = off;
        }
    }

    Ok(AnimationClip {
        schema_version: 1,
        name: clip_name.to_string(),
        duration_s: anim.duration_s.max(0.01),
        looping,
        tracks,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::skeleton::SkeletonDef;
    use std::path::Path;

    fn load_oasis_core_skeleton() -> CompiledSkeleton {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("plugins")
            .join("core.oesm")
            .join("meshes")
            .join("actors")
            .join("humanoid")
            .join("skeleton.yaml");
        let raw = std::fs::read_to_string(&root).expect("read skeleton.yaml");
        let def: SkeletonDef = serde_yaml::from_str(&raw).expect("parse skeleton.yaml");
        CompiledSkeleton::from_def(&def).expect("compile skeleton")
    }

    #[test]
    fn decodes_skyrim_skeleton_spline_and_interleaved_hkx_when_present() {
        let skel_path = Path::new(
            r"c:\Users\Davy\AppData\Local\ModOrganizer\Skyrim Special Edition\mods\Pandora Behaviour Engine Plus\Pandora_Engine\Skyrim\Template\actors\character\character assets\skeleton.hkx",
        );
        if !skel_path.is_file() {
            return;
        }
        let sky_skel =
            HkxSkeleton::from_hkx_bytes(&std::fs::read(skel_path).unwrap()).expect("HkxSkeleton");
        assert_eq!(sky_skel.bone_names.len(), 99);
        let oasis_skel = load_oasis_core_skeleton();

        // 1. Spline-compressed (Pristine Vanilla Movement)
        let walk_path = Path::new(
            r"c:\Users\Davy\AppData\Local\ModOrganizer\Skyrim Special Edition\mods\Pristine Vanilla Movement\meshes\actors\character\animations\male\mt_walkforward.hkx",
        );
        if walk_path.is_file() {
            let anim =
                HkxAnimation::from_hkx_bytes(&std::fs::read(walk_path).unwrap()).expect("walk");
            assert!(anim.num_frames >= 20);
            let clip =
                retarget_hkx_to_oasis(&sky_skel, &anim, &oasis_skel, "walk_forward", true, true)
                    .expect("retarget walk");
            assert!(clip.tracks.len() >= 18);
            let wm0 = oasis_skel.evaluate_world_positions(Some(&clip), 0.0);
            let head_y = wm0[oasis_skel.bone_index("Head").unwrap()][1];
            assert!(
                head_y > 1.2 && head_y < 1.8,
                "Retargeted standing head Y should be ~1.55m, got {head_y}"
            );
            let foot_l_y = wm0[oasis_skel.bone_index("Foot.L").unwrap()][1];
            assert!(
                foot_l_y.abs() < 0.25,
                "Retargeted Foot.L Y should be near 0m, got {foot_l_y}"
            );
            let hand_l_x = wm0[oasis_skel.bone_index("Hand.L").unwrap()][0];
            let hand_r_x = wm0[oasis_skel.bone_index("Hand.R").unwrap()][0];
            let upper_l_x = wm0[oasis_skel.bone_index("UpperArm.L").unwrap()][0];
            let forearm_l_x = wm0[oasis_skel.bone_index("Forearm.L").unwrap()][0];
            assert!(
                hand_l_x > 0.20,
                "Retargeted Hand.L X should hang outside hip (>0.20), got {hand_l_x}"
            );
            assert!(
                hand_r_x < -0.20,
                "Retargeted Hand.R X should hang outside hip (<-0.20), got {hand_r_x}"
            );
            assert!(
                forearm_l_x > upper_l_x + 0.05,
                "Retargeted Forearm.L X ({forearm_l_x}) should be outside UpperArm.L X ({upper_l_x}) + 0.05"
            );
        }

        // 2. Interleaved uncompressed (True Directional Movement)
        let tdm_path = Path::new(
            r"c:\Users\Davy\AppData\Local\ModOrganizer\Skyrim Special Edition\mods\True Directional Movement - Modernized Third Person Gameplay\meshes\actors\character\animations\NickNak\Hort_fwd.hkx",
        );
        if tdm_path.is_file() {
            let anim =
                HkxAnimation::from_hkx_bytes(&std::fs::read(tdm_path).unwrap()).expect("tdm");
            assert!(anim.num_frames >= 30);
            let clip =
                retarget_hkx_to_oasis(&sky_skel, &anim, &oasis_skel, "tdm_swim_fwd", true, true)
                    .expect("retarget tdm");
            assert!(clip.tracks.len() >= 18);
        }

        // 3. QUAT40 power attack (EVG)
        let evg_path = Path::new(
            r"c:\Users\Davy\AppData\Local\ModOrganizer\Skyrim Special Edition\mods\EVG conditionals extended\meshes\actors\character\animations\OpenAnimationReplacer\EVGConditionalsExtended\DoublePowerAttackFix\2hw_attackpower.hkx",
        );
        if evg_path.is_file() {
            let anim =
                HkxAnimation::from_hkx_bytes(&std::fs::read(evg_path).unwrap()).expect("evg");
            assert!(anim.num_frames >= 30);
            let clip = retarget_hkx_to_oasis(
                &sky_skel,
                &anim,
                &oasis_skel,
                "warhammer_swing_heavy",
                false,
                true,
            )
            .expect("retarget evg");
            assert!(clip.tracks.len() >= 18);
        }
    }
}
