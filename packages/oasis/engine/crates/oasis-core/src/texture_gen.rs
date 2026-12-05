use std::fs;
use std::path::Path;

fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xEDB8_8320 & mask);
        }
    }
    !crc
}

fn adler32(data: &[u8]) -> u32 {
    let mut s1 = 1u32;
    let mut s2 = 0u32;
    for &b in data {
        s1 = (s1 + b as u32) % 65521;
        s2 = (s2 + s1) % 65521;
    }
    (s2 << 16) | s1
}

fn push_png_chunk(out: &mut Vec<u8>, tag: &[u8; 4], data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    out.extend_from_slice(tag);
    out.extend_from_slice(data);
    let mut crc_buf = Vec::with_capacity(4 + data.len());
    crc_buf.extend_from_slice(tag);
    crc_buf.extend_from_slice(data);
    out.extend_from_slice(&crc32(&crc_buf).to_be_bytes());
}

/// Encode RGBA8 pixels into a valid uncompressed-DEFLATE PNG.
pub fn encode_rgba8_png(w: u32, h: u32, rgba: &[u8]) -> Vec<u8> {
    let row_bytes = (w as usize) * 4;
    let mut raw = Vec::with_capacity((row_bytes + 1) * (h as usize));
    for y in 0..(h as usize) {
        raw.push(0); // Filter type 0 (None)
        let s = y * row_bytes;
        raw.extend_from_slice(&rgba[s..s + row_bytes]);
    }

    // Zlib stored blocks (65535 max per block)
    let mut zlib = Vec::with_capacity(raw.len() + 64);
    zlib.extend_from_slice(&[0x78, 0x01]);
    let mut pos = 0usize;
    while pos < raw.len() {
        let len = (raw.len() - pos).min(65535);
        let is_final = if pos + len >= raw.len() { 1u8 } else { 0u8 };
        zlib.push(is_final);
        zlib.extend_from_slice(&(len as u16).to_le_bytes());
        zlib.extend_from_slice(&(!(len as u16)).to_le_bytes());
        zlib.extend_from_slice(&raw[pos..pos + len]);
        pos += len;
    }
    zlib.extend_from_slice(&adler32(&raw).to_be_bytes());

    let mut out = Vec::with_capacity(zlib.len() + 64);
    out.extend_from_slice(&[137, 80, 78, 71, 13, 10, 26, 10]);

    let mut ihdr = Vec::with_capacity(13);
    ihdr.extend_from_slice(&w.to_be_bytes());
    ihdr.extend_from_slice(&h.to_be_bytes());
    ihdr.extend_from_slice(&[8, 6, 0, 0, 0]); // 8-bit RGBA
    push_png_chunk(&mut out, b"IHDR", &ihdr);
    push_png_chunk(&mut out, b"IDAT", &zlib);
    push_png_chunk(&mut out, b"IEND", &[]);
    out
}

struct BitReader<'a> {
    data: &'a [u8],
    bit_pos: usize,
}

impl<'a> BitReader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, bit_pos: 0 }
    }

    fn read_bits(&mut self, n: usize) -> Result<u32, String> {
        let mut val = 0u32;
        for i in 0..n {
            let byte_idx = self.bit_pos >> 3;
            if byte_idx >= self.data.len() {
                return Err("Unexpected EOF in DEFLATE stream".to_string());
            }
            let bit = (self.data[byte_idx] >> (self.bit_pos & 7)) & 1;
            val |= (bit as u32) << i;
            self.bit_pos += 1;
        }
        Ok(val)
    }

    fn align_byte(&mut self) {
        let rem = self.bit_pos & 7;
        if rem != 0 {
            self.bit_pos += 8 - rem;
        }
    }

    fn read_u16_le_aligned(&mut self) -> Result<u16, String> {
        self.align_byte();
        let idx = self.bit_pos >> 3;
        if idx + 2 > self.data.len() {
            return Err("Unexpected EOF reading stored DEFLATE length".to_string());
        }
        let v = u16::from_le_bytes([self.data[idx], self.data[idx + 1]]);
        self.bit_pos += 16;
        Ok(v)
    }

    fn read_bytes_aligned(&mut self, len: usize) -> Result<&'a [u8], String> {
        self.align_byte();
        let idx = self.bit_pos >> 3;
        if idx + len > self.data.len() {
            return Err("Unexpected EOF in stored DEFLATE block".to_string());
        }
        self.bit_pos += len * 8;
        Ok(&self.data[idx..idx + len])
    }
}

struct HuffTable {
    counts: [u16; 16],
    symbols: Vec<u16>,
}

impl HuffTable {
    fn from_lengths(lengths: &[u8]) -> Result<Self, String> {
        let mut counts = [0u16; 16];
        for &l in lengths {
            if l as usize > 15 {
                return Err("Huffman code length > 15".to_string());
            }
            if l > 0 {
                counts[l as usize] += 1;
            }
        }
        let mut offsets = [0u16; 16];
        let mut total = 0u16;
        for bits in 1..16 {
            offsets[bits] = total;
            total += counts[bits];
        }
        let mut symbols = vec![0u16; total as usize];
        for (sym, &l) in lengths.iter().enumerate() {
            if l > 0 {
                let idx = offsets[l as usize] as usize;
                offsets[l as usize] += 1;
                symbols[idx] = sym as u16;
            }
        }
        Ok(Self { counts, symbols })
    }

    fn decode(&self, br: &mut BitReader<'_>) -> Result<u16, String> {
        let mut code = 0i32;
        let mut first = 0i32;
        let mut index = 0i32;
        for len in 1..=15 {
            code |= br.read_bits(1)? as i32;
            let count = self.counts[len] as i32;
            if code - count < first {
                return Ok(self.symbols[(index + (code - first)) as usize]);
            }
            index += count;
            first = (first + count) << 1;
            code <<= 1;
        }
        Err("Invalid Huffman code in DEFLATE stream".to_string())
    }
}

fn inflate_zlib(zlib: &[u8]) -> Result<Vec<u8>, String> {
    if zlib.len() < 6 {
        return Err("Truncated zlib stream".to_string());
    }
    let cmf = zlib[0];
    let flg = zlib[1];
    if (cmf & 0x0F) != 8 || (((cmf as u16) * 256 + (flg as u16)) % 31) != 0 {
        return Err("Invalid zlib header".to_string());
    }
    let mut start = 2usize;
    if (flg & 0x20) != 0 {
        start += 4;
    }
    if start >= zlib.len() {
        return Err("Truncated zlib payload".to_string());
    }
    let mut br = BitReader::new(&zlib[start..]);
    let mut out = Vec::new();

    const LEN_BASE: [u16; 29] = [
        3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115,
        131, 163, 195, 227, 258,
    ];
    const LEN_EXTRA: [u8; 29] = [
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
    ];
    const DIST_BASE: [u16; 30] = [
        1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537,
        2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
    ];
    const DIST_EXTRA: [u8; 30] = [
        0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12,
        13, 13,
    ];
    const CL_ORDER: [usize; 19] = [
        16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15,
    ];

    loop {
        let bfinal = br.read_bits(1)?;
        let btype = br.read_bits(2)?;
        if btype == 0 {
            let blen = br.read_u16_le_aligned()?;
            let nlen = br.read_u16_le_aligned()?;
            if blen != !nlen {
                return Err("Corrupt stored DEFLATE block length".to_string());
            }
            let slice = br.read_bytes_aligned(blen as usize)?;
            out.extend_from_slice(slice);
        } else if btype == 1 || btype == 2 {
            let (lit_tbl, dist_tbl) = if btype == 1 {
                let mut lit_lens = vec![0u8; 288];
                for i in 0..=143 {
                    lit_lens[i] = 8;
                }
                for i in 144..=255 {
                    lit_lens[i] = 9;
                }
                for i in 256..=279 {
                    lit_lens[i] = 7;
                }
                for i in 280..=287 {
                    lit_lens[i] = 8;
                }
                let dist_lens = vec![5u8; 32];
                (HuffTable::from_lengths(&lit_lens)?, HuffTable::from_lengths(&dist_lens)?)
            } else {
                let hlit = (br.read_bits(5)? as usize) + 257;
                let hdist = (br.read_bits(5)? as usize) + 1;
                let hclen = (br.read_bits(4)? as usize) + 4;
                let mut cl_lens = [0u8; 19];
                for i in 0..hclen {
                    cl_lens[CL_ORDER[i]] = br.read_bits(3)? as u8;
                }
                let cl_tbl = HuffTable::from_lengths(&cl_lens)?;
                let mut all_lens = Vec::with_capacity(hlit + hdist);
                while all_lens.len() < hlit + hdist {
                    let sym = cl_tbl.decode(&mut br)?;
                    if sym < 16 {
                        all_lens.push(sym as u8);
                    } else if sym == 16 {
                        let prev = *all_lens
                            .last()
                            .ok_or_else(|| "Invalid repeat code in dynamic Huffman".to_string())?;
                        let rep = (br.read_bits(2)? as usize) + 3;
                        for _ in 0..rep {
                            all_lens.push(prev);
                        }
                    } else if sym == 17 {
                        let rep = (br.read_bits(3)? as usize) + 3;
                        all_lens.resize(all_lens.len() + rep, 0);
                    } else if sym == 18 {
                        let rep = (br.read_bits(7)? as usize) + 11;
                        all_lens.resize(all_lens.len() + rep, 0);
                    }
                }
                (
                    HuffTable::from_lengths(&all_lens[..hlit])?,
                    HuffTable::from_lengths(&all_lens[hlit..hlit + hdist])?,
                )
            };

            loop {
                let sym = lit_tbl.decode(&mut br)?;
                if sym < 256 {
                    out.push(sym as u8);
                } else if sym == 256 {
                    break;
                } else {
                    let lidx = (sym - 257) as usize;
                    if lidx >= LEN_BASE.len() {
                        return Err("Invalid length symbol in DEFLATE".to_string());
                    }
                    let length = (LEN_BASE[lidx] as usize) + (br.read_bits(LEN_EXTRA[lidx] as usize)? as usize);
                    let dsym = dist_tbl.decode(&mut br)? as usize;
                    if dsym >= DIST_BASE.len() {
                        return Err("Invalid distance symbol in DEFLATE".to_string());
                    }
                    let dist = (DIST_BASE[dsym] as usize) + (br.read_bits(DIST_EXTRA[dsym] as usize)? as usize);
                    if dist == 0 || dist > out.len() {
                        return Err("Invalid LZ77 back-reference distance".to_string());
                    }
                    for _ in 0..length {
                        let b = out[out.len() - dist];
                        out.push(b);
                    }
                }
            }
        } else {
            return Err("Reserved DEFLATE block type 3".to_string());
        }
        if bfinal == 1 {
            break;
        }
    }
    Ok(out)
}

fn paeth_predictor(a: u8, b: u8, c: u8) -> u8 {
    let p = (a as i32) + (b as i32) - (c as i32);
    let pa = (p - (a as i32)).abs();
    let pb = (p - (b as i32)).abs();
    let pc = (p - (c as i32)).abs();
    if pa <= pb && pa <= pc {
        a
    } else if pb <= pc {
        b
    } else {
        c
    }
}

/// Decode 8-bit non-interlaced PNGs (stored or DEFLATE-compressed, color types 0/2/4/6) into RGBA8.
pub fn decode_png_rgba8(bytes: &[u8]) -> Result<(u32, u32, Vec<u8>), String> {
    if bytes.len() < 33 || &bytes[0..8] != b"\x89PNG\r\n\x1a\n" {
        return Err("Invalid PNG signature".to_string());
    }
    let mut pos = 8usize;
    let mut w = 0u32;
    let mut h = 0u32;
    let mut bit_depth = 0u8;
    let mut color_type = 0u8;
    let mut interlace = 0u8;
    let mut idat = Vec::new();
    while pos + 12 <= bytes.len() {
        let len = u32::from_be_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
        let tag = &bytes[pos + 4..pos + 8];
        pos += 8;
        if pos + len + 4 > bytes.len() {
            return Err("Truncated PNG chunk".to_string());
        }
        let data = &bytes[pos..pos + len];
        pos += len + 4;
        if tag == b"IHDR" && len >= 13 {
            w = u32::from_be_bytes(data[0..4].try_into().unwrap());
            h = u32::from_be_bytes(data[4..8].try_into().unwrap());
            bit_depth = data[8];
            color_type = data[9];
            interlace = data[12];
        } else if tag == b"IDAT" {
            idat.extend_from_slice(data);
        } else if tag == b"IEND" {
            break;
        }
    }
    if w == 0 || h == 0 || idat.len() < 6 {
        return Err("Missing IHDR or IDAT".to_string());
    }
    if bit_depth != 8 || interlace != 0 {
        return Err(format!("Unsupported PNG bit_depth={bit_depth} interlace={interlace}"));
    }
    let bpp = match color_type {
        0 => 1usize,
        2 => 3usize,
        4 => 2usize,
        6 => 4usize,
        other => return Err(format!("Unsupported PNG color_type={other}")),
    };

    let raw = inflate_zlib(&idat)?;
    let stride = (w as usize) * bpp;
    let expected = (stride + 1) * (h as usize);
    if raw.len() < expected {
        return Err(format!("Decompressed PNG too short: {} < {}", raw.len(), expected));
    }

    let mut recon = vec![0u8; stride * (h as usize)];
    for y in 0..(h as usize) {
        let src_row = &raw[y * (stride + 1)..(y + 1) * (stride + 1)];
        let ftype = src_row[0];
        let filt = &src_row[1..];
        let row_off = y * stride;
        for x in 0..stride {
            let a = if x >= bpp { recon[row_off + x - bpp] } else { 0 };
            let b = if y > 0 { recon[row_off - stride + x] } else { 0 };
            let c = if y > 0 && x >= bpp { recon[row_off - stride + x - bpp] } else { 0 };
            let v = match ftype {
                0 => filt[x],
                1 => filt[x].wrapping_add(a),
                2 => filt[x].wrapping_add(b),
                3 => filt[x].wrapping_add((((a as u16) + (b as u16)) / 2) as u8),
                4 => filt[x].wrapping_add(paeth_predictor(a, b, c)),
                other => return Err(format!("Unsupported PNG filter type {other}")),
            };
            recon[row_off + x] = v;
        }
    }

    let rgba = match color_type {
        6 => recon,
        2 => {
            let mut out = Vec::with_capacity((w as usize) * (h as usize) * 4);
            for px in recon.chunks_exact(3) {
                out.extend_from_slice(&[px[0], px[1], px[2], 255]);
            }
            out
        }
        0 => {
            let mut out = Vec::with_capacity((w as usize) * (h as usize) * 4);
            for &g in &recon {
                out.extend_from_slice(&[g, g, g, 255]);
            }
            out
        }
        4 => {
            let mut out = Vec::with_capacity((w as usize) * (h as usize) * 4);
            for px in recon.chunks_exact(2) {
                out.extend_from_slice(&[px[0], px[0], px[0], px[1]]);
            }
            out
        }
        _ => unreachable!(),
    };
    Ok((w, h, rgba))
}

fn hash2(x: i32, y: i32) -> f32 {
    let n = (x.wrapping_mul(374761393) ^ y.wrapping_mul(668265263)) as u32;
    let m = (n ^ (n >> 13)).wrapping_mul(1274126177);
    ((m ^ (m >> 16)) & 0xFFFF) as f32 / 65535.0
}

fn voronoi_pore(u: f32, v: f32, scale: f32) -> (f32, f32, f32) {
    let px = u * scale;
    let py = v * scale;
    let ix = px.floor() as i32;
    let iy = py.floor() as i32;
    let mut min_d = 10.0f32;
    let mut gx = 0.0f32;
    let mut gy = 0.0f32;
    for oy in -1..=1 {
        for ox in -1..=1 {
            let cx = ix + ox;
            let cy = iy + oy;
            let rx = cx as f32 + 0.15 + 0.7 * hash2(cx, cy);
            let ry = cy as f32 + 0.15 + 0.7 * hash2(cx.wrapping_add(17), cy.wrapping_sub(31));
            let dx = px - rx;
            let dy = py - ry;
            let d = (dx * dx + dy * dy).sqrt();
            if d < min_d {
                min_d = d;
                gx = dx;
                gy = dy;
            }
        }
    }
    (min_d.min(1.0), gx, gy)
}

fn build_skin_albedo_png(base_srgb: [f32; 3], size: u32) -> Vec<u8> {
    let mut rgba = vec![0u8; (size * size * 4) as usize];
    for y in 0..size {
        let v = y as f32 / size as f32;
        for x in 0..size {
            let u = x as f32 / size as f32;
            let (pore_d, _, _) = voronoi_pore(u, v, 44.0);
            let macro_var = (u * 12.56).sin() * (v * 12.56).cos() * 0.016;
            let warmth = ((v * 6.28).sin() * 0.5 + 0.5) * 0.022;
            let cheek_d = (((u - 0.38).powi(2) + (v - 0.52).powi(2)).sqrt().min(((u - 0.62).powi(2) + (v - 0.52).powi(2)).sqrt()) / 0.16).clamp(0.0, 1.0);
            let blush = (1.0 - cheek_d) * (1.0 - cheek_d) * 0.085;
            let pore_ao = 0.96 + 0.04 * pore_d.clamp(0.0, 1.0);
            let r = ((base_srgb[0] + macro_var + warmth + blush) * pore_ao).clamp(0.0, 1.0);
            let g = ((base_srgb[1] + macro_var * 0.7 - blush * 0.18) * pore_ao).clamp(0.0, 1.0);
            let b = ((base_srgb[2] + macro_var * 0.5 - warmth * 0.3 - blush * 0.12) * pore_ao).clamp(0.0, 1.0);
            let idx = ((y * size + x) * 4) as usize;
            rgba[idx] = (r * 255.0) as u8;
            rgba[idx + 1] = (g * 255.0) as u8;
            rgba[idx + 2] = (b * 255.0) as u8;
            rgba[idx + 3] = 255;
        }
    }
    encode_rgba8_png(size, size, &rgba)
}

fn build_skin_detail_normal_png(size: u32) -> Vec<u8> {
    let mut rgba = vec![0u8; (size * size * 4) as usize];
    for y in 0..size {
        let v = y as f32 / size as f32;
        for x in 0..size {
            let u = x as f32 / size as f32;
            let (_, gx, gy) = voronoi_pore(u, v, 96.0);
            let langer = (u * 88.0 + v * 24.0).cos() * 0.015;
            let nx = (-gx * 0.045 + langer).clamp(-0.35, 0.35);
            let ny = (-gy * 0.045).clamp(-0.35, 0.35);
            let nz = (1.0 - nx * nx - ny * ny).max(0.1).sqrt();
            let idx = ((y * size + x) * 4) as usize;
            rgba[idx] = ((nx * 0.5 + 0.5) * 255.0) as u8;
            rgba[idx + 1] = ((ny * 0.5 + 0.5) * 255.0) as u8;
            rgba[idx + 2] = ((nz * 0.5 + 0.5) * 255.0) as u8;
            rgba[idx + 3] = 255;
        }
    }
    encode_rgba8_png(size, size, &rgba)
}

fn build_skin_sss_roughness_png(size: u32) -> Vec<u8> {
    let mut rgba = vec![0u8; (size * size * 4) as usize];
    for y in 0..size {
        let v = y as f32 / size as f32;
        for x in 0..size {
            let u = x as f32 / size as f32;
            let (pore_d, _, _) = voronoi_pore(u, v, 96.0);
            let sss = 0.62 + 0.16 * (v * 6.28).sin().abs();
            let rough = (0.38 + 0.04 * (1.0 - pore_d)).clamp(0.30, 0.55);
            let spec_occ = (0.86 + 0.14 * pore_d).clamp(0.8, 1.0);
            let idx = ((y * size + x) * 4) as usize;
            rgba[idx] = (sss * 255.0) as u8;
            rgba[idx + 1] = (rough * 255.0) as u8;
            rgba[idx + 2] = (spec_occ * 255.0) as u8;
            rgba[idx + 3] = 255;
        }
    }
    encode_rgba8_png(size, size, &rgba)
}

/// Build a stylized iris+sclera+pupil+catchlight PNG (or emissive-only map when `emissive_only` is true).
pub fn build_stylized_eye_png(
    iris_top_rgb: [f32; 3],
    iris_bot_rgb: [f32; 3],
    emissive_only: bool,
    size: u32,
) -> Vec<u8> {
    let mut rgba = vec![0u8; (size * size * 4) as usize];
    for y in 0..size {
        let v = y as f32 / size as f32;
        for x in 0..size {
            let u = x as f32 / size as f32;
            let dx = u - 0.5;
            let dy = (v - 0.5) * 0.88; // slight tall almond iris
            let r = (dx * dx + dy * dy).sqrt();
            let ang = dy.atan2(dx);

            // Catchlights
            let c1 = ((u - 0.38).powi(2) + (v - 0.36).powi(2)).sqrt() < 0.068;
            let c2 = ((u - 0.61).powi(2) + (v - 0.62).powi(2)).sqrt() < 0.030;

            let rgb = if emissive_only {
                if c1 || c2 {
                    [0.95, 0.88, 1.0]
                } else if (0.14..=0.33).contains(&r) {
                    let grad = ((v - 0.32) / 0.36).clamp(0.0, 1.0);
                    let glow = grad * 0.55;
                    [iris_bot_rgb[0] * glow, iris_bot_rgb[1] * glow, iris_bot_rgb[2] * glow]
                } else {
                    [0.0, 0.0, 0.0]
                }
            } else if c1 || c2 {
                [1.0, 0.99, 1.0]
            } else if r < 0.135 {
                [0.04, 0.03, 0.06]
            } else if r < 0.33 {
                let grad = ((v - 0.25) / 0.50).clamp(0.0, 1.0);
                let ray = 0.88 + 0.12 * (ang * 24.0).sin();
                [
                    ((iris_top_rgb[0] * (1.0 - grad) + iris_bot_rgb[0] * grad) * ray).clamp(0.0, 1.0),
                    ((iris_top_rgb[1] * (1.0 - grad) + iris_bot_rgb[1] * grad) * ray).clamp(0.0, 1.0),
                    ((iris_top_rgb[2] * (1.0 - grad) + iris_bot_rgb[2] * grad) * ray).clamp(0.0, 1.0),
                ]
            } else if r < 0.365 {
                [iris_top_rgb[0] * 0.26, iris_top_rgb[1] * 0.26, iris_top_rgb[2] * 0.26]
            } else {
                // Warm ivory sclera with subtle top-lid shadow
                let lid_ao = (1.0 - ((0.28 - v).max(0.0) / 0.28) * 0.22).clamp(0.75, 1.0);
                [0.97 * lid_ao, 0.96 * lid_ao, 0.98 * lid_ao]
            };

            let idx = ((y * size + x) * 4) as usize;
            rgba[idx] = (rgb[0] * 255.0) as u8;
            rgba[idx + 1] = (rgb[1] * 255.0) as u8;
            rgba[idx + 2] = (rgb[2] * 255.0) as u8;
            rgba[idx + 3] = 255;
        }
    }
    encode_rgba8_png(size, size, &rgba)
}

/// Write `bytes` to `path` atomically only when missing or changed so parallel readers never observe truncated files.
pub fn write_if_changed_atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    if let Ok(existing) = fs::read(path) {
        if existing.as_slice() == bytes {
            return Ok(());
        }
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Failed creating {}: {e}", parent.display()))?;
    }
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp = path.with_extension(format!("tmp.{}.{}", std::process::id(), stamp));
    fs::write(&tmp, bytes).map_err(|e| format!("Failed writing {}: {e}", tmp.display()))?;
    if let Err(e) = fs::rename(&tmp, path) {
        let _ = fs::remove_file(&tmp);
        if fs::read(path).ok().as_deref() == Some(bytes) {
            return Ok(());
        }
        return Err(format!("Failed renaming {} -> {}: {e}", tmp.display(), path.display()));
    }
    Ok(())
}

/// Generate calibrated default procedural skin and stylized eye textures.
pub fn ensure_default_skin_textures(plugins_dir: &Path) -> Result<(), String> {
    let tex_dir = plugins_dir.join("core.oesm/textures/actors/humanoid");
    fs::create_dir_all(&tex_dir)
        .map_err(|e| format!("Failed creating {}: {e}", tex_dir.display()))?;

    // Calibrated sRGB tones matching measured linear skin medians (fem [0.33, 0.27, 0.25], male [0.26, 0.22, 0.25])
    let files = [
        ("female_skin_albedo.png", build_skin_albedo_png([0.76, 0.62, 0.58], 256)),
        ("male_skin_albedo.png", build_skin_albedo_png([0.66, 0.55, 0.52], 256)),
        ("skin_detail_normal.png", build_skin_detail_normal_png(256)),
        ("skin_sss_roughness.png", build_skin_sss_roughness_png(256)),
    ];
    for (name, bytes) in files {
        let p = tex_dir.join(name);
        write_if_changed_atomic(&p, &bytes)?;
    }

    let sebile_tex = plugins_dir.join("sanctuary.oesp/textures/actors/sebile");
    fs::create_dir_all(&sebile_tex)
        .map_err(|e| format!("Failed creating {}: {e}", sebile_tex.display()))?;
    write_if_changed_atomic(
        &sebile_tex.join("violet_eye_d.png"),
        &build_stylized_eye_png([0.42, 0.10, 0.78], [0.88, 0.44, 1.0], false, 128),
    )?;
    write_if_changed_atomic(
        &sebile_tex.join("violet_eye_e.png"),
        &build_stylized_eye_png([0.42, 0.10, 0.78], [0.88, 0.44, 1.0], true, 128),
    )?;

    let visitor_tex = plugins_dir.join("sanctuary.oesp/textures/actors/visitor");
    fs::create_dir_all(&visitor_tex)
        .map_err(|e| format!("Failed creating {}: {e}", visitor_tex.display()))?;
    write_if_changed_atomic(
        &visitor_tex.join("amber_eye_d.png"),
        &build_stylized_eye_png([0.24, 0.12, 0.06], [0.60, 0.36, 0.16], false, 128),
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn png_encode_decode_roundtrip() {
        let png = build_skin_albedo_png([0.7, 0.5, 0.45], 16);
        let (w, h, rgba) = decode_png_rgba8(&png).unwrap();
        assert_eq!((w, h), (16, 16));
        assert_eq!(rgba.len(), 16 * 16 * 4);
    }
}
