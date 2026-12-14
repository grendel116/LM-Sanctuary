use crate::behavior::{compute_dialogue_menu_layout, BehaviorSystem};
use crate::camera::SkyrimCamera;
use crate::selection::SelectionState;
use oasis_core::records::SelectionConfig;
use oasis_sim::SimEntity;

pub const ATLAS_COLS: u32 = 16;
pub const ATLAS_ROWS: u32 = 6;
pub const CELL_W: u32 = 8;
pub const CELL_H: u32 = 12;
pub const ATLAS_W: u32 = ATLAS_COLS * CELL_W; // 128
pub const ATLAS_H: u32 = ATLAS_ROWS * CELL_H; // 72
pub const MAX_HUD_VERTS: usize = 65536;

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct HudVertex {
    pub pos_ndc: [f32; 2],
    pub uv: [f32; 2],
    pub color: [f32; 4],
    pub kind: f32,
    pub param: f32,
}

/// 5x7 crisp bitmap glyph rows (MSB = bit 4 left, LSB = bit 0 right) for ASCII 32..=126.
fn glyph_rows(ch: u8) -> [u8; 7] {
    match ch {
        b' ' => [0, 0, 0, 0, 0, 0, 0],
        b'!' => [0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04],
        b'"' => [0x0A, 0x0A, 0x00, 0x00, 0x00, 0x00, 0x00],
        b'#' => [0x0A, 0x1F, 0x0A, 0x0A, 0x1F, 0x0A, 0x00],
        b'$' => [0x04, 0x0F, 0x14, 0x0E, 0x05, 0x1E, 0x04],
        b'%' => [0x19, 0x1A, 0x04, 0x04, 0x0B, 0x13, 0x00],
        b'&' => [0x0C, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0D],
        b'\'' => [0x04, 0x04, 0x08, 0x00, 0x00, 0x00, 0x00],
        b'(' => [0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02],
        b')' => [0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08],
        b'*' => [0x00, 0x15, 0x0E, 0x1F, 0x0E, 0x15, 0x00],
        b'+' => [0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00],
        b',' => [0x00, 0x00, 0x00, 0x00, 0x04, 0x04, 0x08],
        b'-' => [0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00],
        b'.' => [0x00, 0x00, 0x00, 0x00, 0x00, 0x06, 0x06],
        b'/' => [0x01, 0x02, 0x02, 0x04, 0x08, 0x08, 0x10],
        b'0' => [0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E],
        b'1' => [0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E],
        b'2' => [0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F],
        b'3' => [0x1F, 0x02, 0x04, 0x06, 0x01, 0x11, 0x0E],
        b'4' => [0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02],
        b'5' => [0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E],
        b'6' => [0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E],
        b'7' => [0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08],
        b'8' => [0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E],
        b'9' => [0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C],
        b':' => [0x00, 0x06, 0x06, 0x00, 0x06, 0x06, 0x00],
        b';' => [0x00, 0x06, 0x06, 0x00, 0x06, 0x04, 0x08],
        b'<' => [0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02],
        b'=' => [0x00, 0x00, 0x1F, 0x00, 0x1F, 0x00, 0x00],
        b'>' => [0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08],
        b'?' => [0x0E, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04],
        b'@' => [0x0E, 0x11, 0x17, 0x15, 0x17, 0x10, 0x0E],
        b'A' => [0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11],
        b'B' => [0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E],
        b'C' => [0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E],
        b'D' => [0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E],
        b'E' => [0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F],
        b'F' => [0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10],
        b'G' => [0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F],
        b'H' => [0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11],
        b'I' => [0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E],
        b'J' => [0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C],
        b'K' => [0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11],
        b'L' => [0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F],
        b'M' => [0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11],
        b'N' => [0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11],
        b'O' => [0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E],
        b'P' => [0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10],
        b'Q' => [0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D],
        b'R' => [0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11],
        b'S' => [0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E],
        b'T' => [0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04],
        b'U' => [0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E],
        b'V' => [0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04],
        b'W' => [0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11],
        b'X' => [0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11],
        b'Y' => [0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04],
        b'Z' => [0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F],
        b'[' => [0x0E, 0x08, 0x08, 0x08, 0x08, 0x08, 0x0E],
        b'\\' => [0x10, 0x08, 0x08, 0x04, 0x02, 0x02, 0x01],
        b']' => [0x0E, 0x02, 0x02, 0x02, 0x02, 0x02, 0x0E],
        b'^' => [0x04, 0x0A, 0x11, 0x00, 0x00, 0x00, 0x00],
        b'_' => [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1F],
        b'`' => [0x08, 0x04, 0x02, 0x00, 0x00, 0x00, 0x00],
        b'a' => [0x00, 0x00, 0x0E, 0x01, 0x0F, 0x11, 0x0F],
        b'b' => [0x10, 0x10, 0x16, 0x19, 0x11, 0x11, 0x1E],
        b'c' => [0x00, 0x00, 0x0E, 0x11, 0x10, 0x11, 0x0E],
        b'd' => [0x01, 0x01, 0x0D, 0x13, 0x11, 0x11, 0x0F],
        b'e' => [0x00, 0x00, 0x0E, 0x11, 0x1F, 0x10, 0x0E],
        b'f' => [0x06, 0x09, 0x08, 0x1C, 0x08, 0x08, 0x08],
        b'g' => [0x00, 0x0F, 0x11, 0x11, 0x0F, 0x01, 0x0E],
        b'h' => [0x10, 0x10, 0x16, 0x19, 0x11, 0x11, 0x11],
        b'i' => [0x04, 0x00, 0x0C, 0x04, 0x04, 0x04, 0x0E],
        b'j' => [0x02, 0x00, 0x06, 0x02, 0x02, 0x12, 0x0C],
        b'k' => [0x10, 0x10, 0x12, 0x14, 0x18, 0x14, 0x12],
        b'l' => [0x0C, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E],
        b'm' => [0x00, 0x00, 0x1A, 0x15, 0x15, 0x15, 0x11],
        b'n' => [0x00, 0x00, 0x16, 0x19, 0x11, 0x11, 0x11],
        b'o' => [0x00, 0x00, 0x0E, 0x11, 0x11, 0x11, 0x0E],
        b'p' => [0x00, 0x00, 0x1E, 0x11, 0x1E, 0x10, 0x10],
        b'q' => [0x00, 0x00, 0x0F, 0x11, 0x0F, 0x01, 0x01],
        b'r' => [0x00, 0x00, 0x16, 0x19, 0x10, 0x10, 0x10],
        b's' => [0x00, 0x00, 0x0E, 0x10, 0x0E, 0x01, 0x1E],
        b't' => [0x08, 0x08, 0x1C, 0x08, 0x08, 0x09, 0x06],
        b'u' => [0x00, 0x00, 0x11, 0x11, 0x11, 0x13, 0x0D],
        b'v' => [0x00, 0x00, 0x11, 0x11, 0x11, 0x0A, 0x04],
        b'w' => [0x00, 0x00, 0x11, 0x11, 0x15, 0x15, 0x0A],
        b'x' => [0x00, 0x00, 0x11, 0x0A, 0x04, 0x0A, 0x11],
        b'y' => [0x00, 0x00, 0x11, 0x11, 0x0F, 0x01, 0x0E],
        b'z' => [0x00, 0x00, 0x1F, 0x02, 0x04, 0x08, 0x1F],
        b'{' => [0x02, 0x04, 0x04, 0x08, 0x04, 0x04, 0x02],
        b'|' => [0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04],
        b'}' => [0x08, 0x04, 0x04, 0x02, 0x04, 0x04, 0x08],
        b'~' => [0x00, 0x00, 0x08, 0x15, 0x02, 0x00, 0x00],
        _ => [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00],
    }
}

pub fn build_font_atlas_rgba8() -> Vec<u8> {
    let mut rgba = vec![0u8; (ATLAS_W * ATLAS_H * 4) as usize];
    for code in 32u8..=126u8 {
        let idx = (code - 32) as u32;
        let col = idx % ATLAS_COLS;
        let row = idx / ATLAS_COLS;
        let ox = col * CELL_W;
        let oy = row * CELL_H;
        let rows = glyph_rows(code);
        for gy in 0..7u32 {
            let bits = rows[gy as usize];
            for gx in 0..5u32 {
                if (bits & (1 << (4 - gx))) != 0 {
                    let px = ox + 1 + gx;
                    let py = oy + 2 + gy;
                    let p_idx = ((py * ATLAS_W + px) * 4) as usize;
                    rgba[p_idx] = 255;
                    rgba[p_idx + 1] = 255;
                    rgba[p_idx + 2] = 255;
                    rgba[p_idx + 3] = 255;
                }
            }
        }
    }
    rgba
}

pub(crate) fn push_quad(
    verts: &mut Vec<HudVertex>,
    x_px: f32,
    y_px: f32,
    w_px: f32,
    h_px: f32,
    uv0: [f32; 2],
    uv1: [f32; 2],
    color: [f32; 4],
    kind: f32,
    param: f32,
    sw: f32,
    sh: f32,
) {
    if verts.len() + 6 > MAX_HUD_VERTS {
        return;
    }
    let to_ndc = |x: f32, y: f32| -> [f32; 2] {
        [(x / sw) * 2.0 - 1.0, 1.0 - (y / sh) * 2.0]
    };
    let p00 = to_ndc(x_px, y_px);
    let p10 = to_ndc(x_px + w_px, y_px);
    let p11 = to_ndc(x_px + w_px, y_px + h_px);
    let p01 = to_ndc(x_px, y_px + h_px);

    verts.push(HudVertex { pos_ndc: p00, uv: [uv0[0], uv0[1]], color, kind, param });
    verts.push(HudVertex { pos_ndc: p10, uv: [uv1[0], uv0[1]], color, kind, param });
    verts.push(HudVertex { pos_ndc: p11, uv: [uv1[0], uv1[1]], color, kind, param });
    verts.push(HudVertex { pos_ndc: p00, uv: [uv0[0], uv0[1]], color, kind, param });
    verts.push(HudVertex { pos_ndc: p11, uv: [uv1[0], uv1[1]], color, kind, param });
    verts.push(HudVertex { pos_ndc: p01, uv: [uv0[0], uv1[1]], color, kind, param });
}

pub(crate) fn push_text(
    verts: &mut Vec<HudVertex>,
    text: &str,
    x_px: f32,
    y_px: f32,
    scale: f32,
    color: [f32; 4],
    sw: f32,
    sh: f32,
) {
    let adv = 7.0 * scale;
    let cw = CELL_W as f32 * scale;
    let ch = CELL_H as f32 * scale;
    let mut cx = x_px;
    let mut one = [0u8; 1];
    for c_in in text.chars() {
        let seq: &[u8] = match c_in {
            '\u{2018}' | '\u{2019}' | '\u{02BC}' => b"'",
            '\u{201C}' | '\u{201D}' => b"\"",
            '\u{2014}' | '\u{2013}' | '\u{2212}' => b"-",
            '\u{2026}' => b"...",
            '\u{00B7}' | '\u{2022}' => b".",
            c if c.is_ascii() && (32..=126).contains(&(c as u32)) => {
                one[0] = c as u8;
                &one
            }
            _ => b" ",
        };
        for &code in seq {
            let idx = (code - 32) as u32;
            let col = (idx % ATLAS_COLS) as f32;
            let row = (idx / ATLAS_COLS) as f32;
            let u0 = (col * CELL_W as f32) / ATLAS_W as f32;
            let v0 = (row * CELL_H as f32) / ATLAS_H as f32;
            let u1 = ((col + 1.0) * CELL_W as f32) / ATLAS_W as f32;
            let v1 = ((row + 1.0) * CELL_H as f32) / ATLAS_H as f32;
            push_quad(verts, cx, y_px, cw, ch, [u0, v0], [u1, v1], color, 0.0, 0.0, sw, sh);
            cx += adv;
        }
    }
}

fn project_world(wp: [f32; 3], vp: &[f32; 16], sw: f32, sh: f32) -> Option<(f32, f32, f32)> {
    let cx = vp[0] * wp[0] + vp[4] * wp[1] + vp[8] * wp[2] + vp[12];
    let cy = vp[1] * wp[0] + vp[5] * wp[1] + vp[9] * wp[2] + vp[13];
    let cw = vp[3] * wp[0] + vp[7] * wp[1] + vp[11] * wp[2] + vp[15];
    if cw <= 0.05 {
        return None;
    }
    let sx = (cx / cw * 0.5 + 0.5) * sw;
    let sy = (0.5 - cy / cw * 0.5) * sh;
    Some((sx, sy, cw))
}

fn wrap_lines(text: &str, max_chars: usize) -> Vec<String> {
    let mut out = Vec::new();
    let max_c = max_chars.max(12);
    for para in text.lines() {
        let mut line = String::new();
        for word in para.split_whitespace() {
            if line.is_empty() {
                line.push_str(word);
            } else if line.len() + 1 + word.len() <= max_c {
                line.push(' ');
                line.push_str(word);
            } else {
                out.push(line);
                line = word.to_string();
            }
        }
        if !line.is_empty() {
            out.push(line);
        }
    }
    out
}

#[allow(clippy::too_many_arguments)]
pub fn build_hud_vertices(
    selection: &SelectionState,
    cfg: &SelectionConfig,
    camera: &SkyrimCamera,
    behavior: Option<&BehaviorSystem>,
    entities: &[SimEntity],
    grab_target_world: Option<[f32; 3]>,
    status_flash: Option<&str>,
    vp: &[f32; 16],
    width: u32,
    height: u32,
) -> Vec<HudVertex> {
    let mut verts = Vec::with_capacity(512);
    let sw = width.max(1) as f32;
    let sh = height.max(1) as f32;

    // 1. Subtle 1st-person center dot reticle
    if camera.first_person && !camera.in_dialogue() {
        let dot_r = if selection.focused.is_some() { 5.5 } else { 4.0 };
        let dot_col = if selection.focused.is_some() {
            [0.98, 0.85, 0.56, 0.94]
        } else {
            [0.92, 0.90, 0.98, 0.62]
        };
        push_quad(
            &mut verts,
            sw * 0.5 - dot_r,
            sh * 0.5 - dot_r,
            dot_r * 2.0,
            dot_r * 2.0,
            [0.0, 0.0],
            [1.0, 1.0],
            dot_col,
            3.0,
            0.0,
            sw,
            sh,
        );
    }

    // 2. Grabbed object indicator
    if let Some(gt) = grab_target_world {
        if let Some((sx, sy, _)) = project_world(gt, vp, sw, sh) {
            let sx = sx.clamp(48.0, sw - 260.0);
            let sy = sy.clamp(48.0, sh - 64.0);
            push_quad(
                &mut verts,
                sx - 8.0,
                sy - 8.0,
                16.0,
                16.0,
                [0.0, 0.0],
                [1.0, 1.0],
                [0.68, 0.42, 0.98, 0.92],
                3.0,
                0.0,
                sw,
                sh,
            );
            let label = "[F] Drop  [Wheel] Dist";
            let text_w = label.len() as f32 * 7.0 * 1.15;
            let pill_w = text_w + 22.0;
            let pill_h = 26.0;
            push_quad(
                &mut verts,
                sx + 16.0,
                sy - pill_h * 0.5,
                pill_w,
                pill_h,
                [0.0, 0.0],
                [1.0, 1.0],
                [0.05, 0.04, 0.08, 0.84],
                1.0,
                pill_w / pill_h,
                sw,
                sh,
            );
            push_text(
                &mut verts,
                label,
                sx + 27.0,
                sy - 7.0,
                1.15,
                [0.95, 0.92, 0.98, 0.96],
                sw,
                sh,
            );
        }
    } else if selection.widget_alpha > 0.01 {
        let wcfg = &cfg.widget;
        let show_3d = if camera.first_person {
            wcfg.enabled_3d_first_person
        } else {
            wcfg.enabled_3d_third_person
        };
        if show_3d {
            if let Some(focused) = &selection.focused {
                if let Some((raw_x, raw_y, cw)) =
                    project_world(selection.display_widget_world, vp, sw, sh)
                {
                    let alpha = (selection.widget_alpha * wcfg.opacity.max(0.25)).clamp(0.0, 1.0);
                    let scale = (1.65 / cw.max(0.8)).clamp(wcfg.size_min, wcfg.size_max) * 1.2;
                    let sx = raw_x.clamp(56.0, (sw - 280.0).max(60.0));
                    let sy = raw_y.clamp(48.0, (sh - 68.0).max(52.0));

                    // Anchor diamond pip
                    let pip_s = 14.0 * scale;
                    push_quad(
                        &mut verts,
                        sx - pip_s * 0.5,
                        sy - pip_s * 0.5,
                        pip_s,
                        pip_s,
                        [0.0, 0.0],
                        [1.0, 1.0],
                        [0.96, 0.82, 0.54, alpha],
                        3.0,
                        0.0,
                        sw,
                        sh,
                    );

                    // Radial hold-to-lift progress ring
                    if selection.hold_progress > 0.01 {
                        let ring_s = 28.0 * scale;
                        push_quad(
                            &mut verts,
                            sx - ring_s * 0.5,
                            sy - ring_s * 0.5,
                            ring_s,
                            ring_s,
                            [0.0, 0.0],
                            [1.0, 1.0],
                            [0.68, 0.36, 0.98, 0.96],
                            2.0,
                            selection.hold_progress,
                            sw,
                            sh,
                        );
                    }

                    // Pill card beside the diamond pip
                    let primary = format!("{}  {}", focused.action_verb, focused.title);
                    let mut secondary = focused.item_info.clone().unwrap_or_default();
                    if selection.candidate_count > 1 {
                        let cyc = format!(
                            "{}/{} [Alt+Wheel]",
                            selection.candidate_index + 1,
                            selection.candidate_count
                        );
                        if secondary.is_empty() {
                            secondary = cyc;
                        } else {
                            secondary = format!("{secondary}  ·  {cyc}");
                        }
                    }

                    let font_s = 1.2 * scale;
                    let sub_s = 0.95 * scale;
                    let key_badge_w = if wcfg.show_activation_button {
                        (focused.key_hint.len() as f32 * 7.0 * font_s) + 14.0 * scale
                    } else {
                        0.0
                    };
                    let pri_w = primary.len() as f32 * 7.0 * font_s;
                    let sec_w = if secondary.is_empty() {
                        0.0
                    } else {
                        secondary.len() as f32 * 7.0 * sub_s
                    };
                    let content_w = (key_badge_w + 8.0 * scale + pri_w).max(sec_w);
                    let pill_w = content_w + 22.0 * scale;
                    let pill_h = if secondary.is_empty() {
                        28.0 * scale
                    } else {
                        44.0 * scale
                    };
                    let card_x = sx + 18.0 * scale;
                    let card_y = sy - pill_h * 0.5;

                    push_quad(
                        &mut verts,
                        card_x,
                        card_y,
                        pill_w,
                        pill_h,
                        [0.0, 0.0],
                        [1.0, 1.0],
                        [0.05, 0.04, 0.08, 0.84 * alpha],
                        1.0,
                        pill_w / pill_h.max(1.0),
                        sw,
                        sh,
                    );

                    let mut tx = card_x + 11.0 * scale;
                    let top_y = card_y + 7.0 * scale;
                    if wcfg.show_activation_button {
                        let bh = 16.0 * scale;
                        push_quad(
                            &mut verts,
                            tx,
                            top_y - 1.5 * scale,
                            key_badge_w,
                            bh,
                            [0.0, 0.0],
                            [1.0, 1.0],
                            [0.58, 0.30, 0.88, 0.90 * alpha],
                            1.0,
                            key_badge_w / bh.max(1.0),
                            sw,
                            sh,
                        );
                        push_text(
                            &mut verts,
                            &focused.key_hint,
                            tx + 6.0 * scale,
                            top_y,
                            font_s,
                            [0.98, 0.94, 0.86, alpha],
                            sw,
                            sh,
                        );
                        tx += key_badge_w + 8.0 * scale;
                    }
                    push_text(
                        &mut verts,
                        &primary,
                        tx,
                        top_y,
                        font_s,
                        [0.96, 0.94, 0.98, alpha],
                        sw,
                        sh,
                    );
                    if !secondary.is_empty() {
                        push_text(
                            &mut verts,
                            &secondary,
                            card_x + 11.0 * scale,
                            card_y + 24.0 * scale,
                            sub_s,
                            [0.78, 0.72, 0.88, 0.92 * alpha],
                            sw,
                            sh,
                        );
                    }
                }
            }
        }
    }

    // 3. Sanctuary-styled 3D Speech Bubbles & In-World Dialogue Composer
    if let Some(beh) = behavior {
        for (actor_id, marker) in &beh.thought_markers {
            let Some(ent) = entities.iter().find(|e| e.ref_id == *actor_id) else {
                continue;
            };
            let head_h = if ent.posture.starts_with("sitting") { 1.46 } else { 1.86 };
            let anchor = [ent.position[0], ent.position[1] + head_h + 0.28, ent.position[2]];
            let Some((sx, sy, _)) = project_world(anchor, vp, sw, sh) else {
                continue;
            };
            let fade = (marker.ttl_s / 1.6).clamp(0.0, 1.0);
            let cues = [
                (marker.curious, "?", [0.70, 0.82, 1.0, 0.98 * fade]),
                (marker.special, "!", [1.0, 0.78, 0.34, 0.98 * fade]),
            ];
            let cue_count = cues.iter().filter(|(active, _, _)| *active).count() as f32;
            let mut cue_index = 0.0;
            for (active, glyph, color) in cues {
                if !active {
                    continue;
                }
                let x = sx - cue_count * 19.0 + 2.0 + cue_index * 38.0;
                let y = sy - 18.0;
                push_quad(
                    &mut verts,
                    x,
                    y,
                    34.0,
                    36.0,
                    [0.0, 0.0],
                    [1.0, 1.0],
                    [0.07, 0.06, 0.10, 0.76 * fade],
                    1.0,
                    34.0 / 36.0,
                    sw,
                    sh,
                );
                push_text(&mut verts, glyph, x + 10.0, y + 5.0, 2.0, color, sw, sh);
                cue_index += 1.0;
            }
        }

        for (actor_id, bubble) in &beh.bubbles {
            if beh.dialogue.partner_ref_id.as_deref() == Some(actor_id.as_str()) {
                continue;
            }
            let Some(ent) = entities.iter().find(|e| e.ref_id == *actor_id) else {
                continue;
            };
            let head_h = if ent.posture.starts_with("sitting") { 1.46 } else { 1.86 };
            let anchor = [ent.position[0], ent.position[1] + head_h, ent.position[2]];
            let Some((raw_x, raw_y, _)) = project_world(anchor, vp, sw, sh) else {
                continue;
            };
            let fade = (bubble.ttl_s / 0.6).clamp(0.0, 1.0);
            let spk_lines = if bubble.speech.is_empty() {
                Vec::new()
            } else {
                wrap_lines(&bubble.speech, 44)
            };
            if spk_lines.is_empty() {
                continue;
            }

            let font_s = 1.15f32;
            let line_h = 16.0f32;
            let max_len = spk_lines
                .iter()
                .map(|l| l.len())
                .max()
                .unwrap_or(12)
                .max(bubble.speaker_name.len() + 4);
            let box_w = (max_len as f32 * 7.0 * font_s + 26.0).clamp(180.0, 420.0);
            let total_lines = spk_lines.len();
            let box_h = 28.0 + (total_lines as f32 * line_h) + 12.0;
            let bx = (raw_x - box_w * 0.5).clamp(24.0, (sw - box_w - 24.0).max(24.0));
            let by = (raw_y - box_h - 18.0).clamp(24.0, (sh - box_h - 96.0).max(24.0));

            // Bubble glass card (rgba(30, 27, 37, 0.88))
            push_quad(
                &mut verts,
                bx,
                by,
                box_w,
                box_h,
                [0.0, 0.0],
                [1.0, 1.0],
                [0.118, 0.106, 0.145, 0.90 * fade],
                1.0,
                box_w / box_h.max(1.0),
                sw,
                sh,
            );
            // Pointer diamond pip toward actor head
            push_quad(
                &mut verts,
                (bx + box_w * 0.5) - 6.0,
                by + box_h - 2.0,
                12.0,
                12.0,
                [0.0, 0.0],
                [1.0, 1.0],
                [bubble.accent_rgb[0], bubble.accent_rgb[1], bubble.accent_rgb[2], 0.92 * fade],
                3.0,
                0.0,
                sw,
                sh,
            );
            // Speaker name accent pill
            let hdr_w = bubble.speaker_name.len() as f32 * 7.0 * 1.05 + 14.0;
            push_quad(
                &mut verts,
                bx + 10.0,
                by + 6.0,
                hdr_w,
                18.0,
                [0.0, 0.0],
                [1.0, 1.0],
                [bubble.accent_rgb[0], bubble.accent_rgb[1], bubble.accent_rgb[2], 0.88 * fade],
                1.0,
                hdr_w / 18.0,
                sw,
                sh,
            );
            push_text(
                &mut verts,
                &bubble.speaker_name,
                bx + 17.0,
                by + 8.5,
                1.05,
                [1.0, 1.0, 1.0, fade],
                sw,
                sh,
            );

            let mut ly = by + 29.0;
            for sl in &spk_lines {
                push_text(
                    &mut verts,
                    sl,
                    bx + 13.0,
                    ly,
                    font_s,
                    [0.98, 0.97, 1.0, fade],
                    sw,
                    sh,
                );
                ly += line_h;
            }
        }

        if let Some(partner_id) = &beh.dialogue.partner_ref_id {
            let speaking = beh
                .dialogue
                .is_npc_speaking(camera.dialogue.hide_menu_while_speaking);
            let accent = beh.dialogue.partner_accent_rgb;
            let speaker = if beh.dialogue.partner_display_name.is_empty() {
                partner_id.as_str()
            } else {
                beh.dialogue.partner_display_name.as_str()
            };

            // Bottom-center spoken subtitle card (no narration, no floating plaque over face)
            if beh.dialogue.awaiting_slm
                || !beh.dialogue.active_speech.is_empty()
                || beh.dialogue.offline_notice.is_some()
            {
                let is_notice_only = !beh.dialogue.awaiting_slm
                    && beh.dialogue.active_speech.is_empty()
                    && beh.dialogue.offline_notice.is_some();
                let spk_lines = if beh.dialogue.awaiting_slm {
                    vec!["Thinking...".to_string()]
                } else if !beh.dialogue.active_speech.is_empty() {
                    wrap_lines(beh.dialogue.revealed_speech(), 68)
                } else if let Some(notice) = &beh.dialogue.offline_notice {
                    wrap_lines(notice, 68)
                } else {
                    vec![]
                };
                let sub_w = 680.0f32.min(sw - 64.0);
                let line_h = 17.0f32;
                let total_lines = spk_lines.len().max(1);
                let sub_h = 32.0 + total_lines as f32 * line_h + 14.0;
                let sub_x = (sw - sub_w) * 0.5;
                let sub_y = if speaking {
                    (sh - sub_h - 42.0).max(24.0)
                } else {
                    (sh - sub_h - 92.0).max(24.0)
                };
                push_quad(
                    &mut verts,
                    sub_x,
                    sub_y,
                    sub_w,
                    sub_h,
                    [0.0, 0.0],
                    [1.0, 1.0],
                    [0.075, 0.065, 0.102, 0.92],
                    4.0,
                    6.0,
                    sw,
                    sh,
                );
                push_text(
                    &mut verts,
                    speaker,
                    sub_x + 16.0,
                    sub_y + 9.0,
                    1.15,
                    [accent[0], accent[1], accent[2], 0.98],
                    sw,
                    sh,
                );
                if speaking && !beh.dialogue.awaiting_slm && beh.dialogue.speaking_elapsed_s >= 0.25
                {
                    let hint = "[Click / Space to continue]";
                    let hw = hint.len() as f32 * 7.0 * 0.95;
                    push_text(
                        &mut verts,
                        hint,
                        sub_x + sub_w - hw - 14.0,
                        sub_y + 10.0,
                        0.95,
                        [0.66, 0.62, 0.76, 0.80],
                        sw,
                        sh,
                    );
                }
                let text_col = if is_notice_only {
                    [0.98, 0.82, 0.54, 0.96]
                } else {
                    [0.98, 0.97, 1.0, 0.98]
                };
                let mut ly = sub_y + 30.0;
                for sl in &spk_lines {
                    push_text(
                        &mut verts,
                        sl,
                        sub_x + 16.0,
                        ly,
                        1.15,
                        text_col,
                        sw,
                        sh,
                    );
                    ly += line_h;
                }
            }

            // Phase 2: Pure-typing Sanctuary composer (no hardcoded topics)
            if !speaking {
                let layout = compute_dialogue_menu_layout(width, height);

                if let Some((umsg, rem)) = &beh.dialogue.user_last_bubble {
                    let ufade = (*rem / 0.5).clamp(0.0, 1.0);
                    let uw = (umsg.len() as f32 * 7.0 * 1.1 + 26.0).clamp(120.0, 560.0);
                    let uh = 26.0;
                    let ux = (layout.composer.x + layout.composer.w - uw).max(24.0);
                    let uy = (layout.composer.y - 36.0).max(24.0);
                    push_quad(
                        &mut verts,
                        ux,
                        uy,
                        uw,
                        uh,
                        [0.0, 0.0],
                        [1.0, 1.0],
                        [0.24, 0.16, 0.34, 0.88 * ufade],
                        4.0,
                        6.0,
                        sw,
                        sh,
                    );
                    push_text(
                        &mut verts,
                        umsg,
                        ux + 13.0,
                        uy + 6.0,
                        1.1,
                        [0.98, 0.96, 1.0, ufade],
                        sw,
                        sh,
                    );
                }

                push_quad(
                    &mut verts,
                    layout.composer.x,
                    layout.composer.y,
                    layout.composer.w,
                    layout.composer.h,
                    [0.0, 0.0],
                    [1.0, 1.0],
                    [0.086, 0.075, 0.114, 0.94],
                    4.0,
                    6.0,
                    sw,
                    sh,
                );

                let (display_txt, txt_col) = if beh.dialogue.input_buf.is_empty() {
                    (
                        format!("Say something to {speaker}... (Enter to send, Wheel to zoom, Esc to leave)"),
                        [0.62, 0.58, 0.72, 0.86],
                    )
                } else {
                    let tail: String = beh
                        .dialogue
                        .input_buf
                        .chars()
                        .rev()
                        .take(56)
                        .collect::<String>()
                        .chars()
                        .rev()
                        .collect();
                    (format!("{tail}|"), [0.98, 0.96, 1.0, 0.98])
                };
                push_text(
                    &mut verts,
                    &display_txt,
                    layout.composer.x + 16.0,
                    layout.composer.y + 15.0,
                    1.15,
                    txt_col,
                    sw,
                    sh,
                );

                push_quad(
                    &mut verts,
                    layout.send_btn.x,
                    layout.send_btn.y,
                    layout.send_btn.w,
                    layout.send_btn.h,
                    [0.0, 0.0],
                    [1.0, 1.0],
                    [accent[0], accent[1], accent[2], 0.92],
                    4.0,
                    5.0,
                    sw,
                    sh,
                );
                push_text(
                    &mut verts,
                    "Enter",
                    layout.send_btn.x + 24.0,
                    layout.send_btn.y + 7.0,
                    1.1,
                    [1.0, 1.0, 1.0, 0.98],
                    sw,
                    sh,
                );
            }
        }
    }

    // 4. Top-left transient tooltip pill
    if let Some(msg) = status_flash {
        let tw = msg.len() as f32 * 7.0 * 1.08;
        let pw = tw + 24.0;
        let ph = 26.0;
        let px = 20.0;
        let py = 18.0;
        push_quad(
            &mut verts,
            px,
            py,
            pw,
            ph,
            [0.0, 0.0],
            [1.0, 1.0],
            [0.07, 0.07, 0.12, 0.90],
            4.0,
            5.0,
            sw,
            sh,
        );
        push_text(
            &mut verts,
            msg,
            px + 12.0,
            py + 7.0,
            1.08,
            [0.98, 0.88, 0.64, 0.96],
            sw,
            sh,
        );
    }

    verts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_push_text_normalizes_unicode_quotes_and_dashes() {
        let mut uni_verts = Vec::new();
        let mut ascii_verts = Vec::new();
        let color = [1.0, 1.0, 1.0, 1.0];
        push_text(
            &mut uni_verts,
            "You\u{2019}re \u{201C}safe\u{201D}\u{2014}Let\u{2018}s go\u{2026}\u{00B7}",
            10.0,
            20.0,
            1.0,
            color,
            1280.0,
            720.0,
        );
        push_text(
            &mut ascii_verts,
            "You're \"safe\"-Let's go....",
            10.0,
            20.0,
            1.0,
            color,
            1280.0,
            720.0,
        );
        assert_eq!(uni_verts.len(), ascii_verts.len());
        for (a, b) in uni_verts.iter().zip(ascii_verts.iter()) {
            assert_eq!(a.pos_ndc, b.pos_ndc);
            assert_eq!(a.uv, b.uv);
        }
    }
}
