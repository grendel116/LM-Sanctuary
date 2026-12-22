mod audio;
mod behavior;
mod camera;
mod game_state;
mod hud_font;
mod input;
mod renderer;
mod roof_visibility;
mod selection;
mod tween_ui;

use crate::game_state::{run_headless_smoke, spawn_ipc_server, GameSession};
use crate::input::GameAction;
use crate::renderer::GameRenderer;
use forge_pack::build_opak;
use std::env;
use std::path::PathBuf;
use std::process;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use winit::application::ApplicationHandler;
use winit::dpi::LogicalSize;
use winit::event::{DeviceEvent, ElementState, MouseButton, MouseScrollDelta, WindowEvent};
use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop};
use winit::keyboard::{KeyCode, PhysicalKey};
use winit::window::{CursorGrabMode, Fullscreen, Window, WindowId};

struct OasisApp {
    session: Arc<Mutex<GameSession>>,
    window: Option<Arc<Window>>,
    renderer: Option<GameRenderer>,
    last_frame: Instant,
    next_redraw_at: Instant,
    window_focused: bool,
    uncapped_fps: bool,
    fast_frame_streak: u32,
    was_cursor_locked_before_dialogue: bool,
    last_window_title: String,
}

impl ApplicationHandler for OasisApp {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.window.is_some() {
            return;
        }
        let attrs = Window::default_attributes()
            .with_title("Oasis — The Sanctuary")
            .with_inner_size(LogicalSize::new(1600.0, 900.0))
            .with_visible(true);
        let win = Arc::new(event_loop.create_window(attrs).expect("create_window"));
        win.set_visible(true);
        win.focus_window();
        let rend = {
            let mut sess = self.session.lock().unwrap();
            let sz = win.inner_size();
            sess.viewport_size = [sz.width.max(1), sz.height.max(1)];
            GameRenderer::new(Arc::clone(&win), &mut sess).expect("GameRenderer::new")
        };
        win.request_redraw();
        self.window = Some(win);
        self.renderer = Some(rend);
        self.last_frame = Instant::now();
    }

    fn device_event(
        &mut self,
        _event_loop: &ActiveEventLoop,
        _device_id: winit::event::DeviceId,
        event: DeviceEvent,
    ) {
        if let DeviceEvent::MouseMotion { delta } = event {
            let mut sess = self.session.lock().unwrap();
            if sess.input.cursor_locked {
                sess.input.mouse_delta[0] += delta.0 as f32;
                sess.input.mouse_delta[1] += delta.1 as f32;
            }
        }
    }

    fn window_event(
        &mut self,
        event_loop: &ActiveEventLoop,
        _window_id: WindowId,
        event: WindowEvent,
    ) {
        match event {
            WindowEvent::CloseRequested => event_loop.exit(),
            WindowEvent::Focused(focused) => {
                self.window_focused = focused;
                if focused {
                    self.fast_frame_streak = 0;
                    self.next_redraw_at = Instant::now();
                    if let Some(win) = &self.window {
                        win.request_redraw();
                    }
                }
            }
            WindowEvent::Resized(sz) => {
                self.session.lock().unwrap().viewport_size = [sz.width.max(1), sz.height.max(1)];
                if let Some(r) = &mut self.renderer {
                    r.resize(sz.width, sz.height);
                }
            }
            WindowEvent::CursorMoved { position, .. } => {
                let mut sess = self.session.lock().unwrap();
                sess.input.cursor_pos = [position.x as f32, position.y as f32];
                sess.input.cursor_moved_this_frame = true;
            }
            WindowEvent::MouseInput {
                state,
                button: MouseButton::Left,
                ..
            } => {
                let down = state == ElementState::Pressed;
                let mut sess = self.session.lock().unwrap();
                if sess.camera.is_gameplay_input_locked() {
                    if down {
                        sess.on_dialogue_left_click();
                    }
                    return;
                }
                if sess.tween_ui.is_open() {
                    if down {
                        let cpos = sess.input.cursor_pos;
                        crate::tween_ui::handle_menu_click(&mut sess, cpos);
                    }
                    return;
                }
                if sess.input.cursor_locked {
                    sess.input.on_mouse_left(down);
                } else if down {
                    if let Some(win) = &self.window {
                        let _ = win
                            .set_cursor_grab(CursorGrabMode::Locked)
                            .or_else(|_| win.set_cursor_grab(CursorGrabMode::Confined));
                        win.set_cursor_visible(false);
                        sess.input.cursor_locked = true;
                    }
                }
            }
            WindowEvent::MouseInput {
                state,
                button: MouseButton::Right,
                ..
            } => {
                let down = state == ElementState::Pressed;
                let mut sess = self.session.lock().unwrap();
                if sess.camera.is_gameplay_input_locked() {
                    return;
                }
                if sess.tween_ui.is_open() {
                    if down {
                        let cpos = sess.input.cursor_pos;
                        crate::tween_ui::handle_menu_right_click(&mut sess, cpos);
                    }
                    return;
                }
                if sess.input.cursor_locked {
                    sess.input.on_mouse_right(down);
                }
            }
            WindowEvent::MouseWheel { delta, .. } => {
                let y = match delta {
                    MouseScrollDelta::LineDelta(_, lines) => lines,
                    MouseScrollDelta::PixelDelta(pos) => (pos.y / 32.0) as f32,
                };
                let mut sess = self.session.lock().unwrap();
                if sess.camera.in_dialogue() {
                    sess.on_dialogue_pov_scroll(y);
                } else if sess.tween_ui.is_open() {
                    crate::tween_ui::handle_menu_scroll(&mut sess, y);
                } else if !sess.camera.is_gameplay_input_locked() {
                    sess.input.scroll_delta += y;
                }
            }
            WindowEvent::KeyboardInput { event: kev, .. } => {
                if let PhysicalKey::Code(kc) = kev.physical_key {
                    let down = kev.state == ElementState::Pressed;
                    let allow_menu_repeat = matches!(
                        kc,
                        KeyCode::ArrowUp
                            | KeyCode::ArrowDown
                            | KeyCode::KeyW
                            | KeyCode::KeyS
                    );
                    if down && kev.repeat && !allow_menu_repeat {
                        return;
                    }
                    if down && kc == KeyCode::F11 {
                        if let Some(win) = &self.window {
                            if win.fullscreen().is_some() {
                                win.set_fullscreen(None);
                            } else {
                                win.set_fullscreen(Some(Fullscreen::Borderless(None)));
                            }
                        }
                        return;
                    }
                    // Phase 2: F10 toggles hiding planes above the player (debug).
                    if down && kc == KeyCode::F10 {
                        self.session.lock().unwrap().roofs_hidden.toggle();
                        return;
                    }
                    let mut sess_guard = self.session.lock().unwrap();
                    let sess = &mut *sess_guard;
                    if sess.camera.in_dialogue() {
                        if down {
                            let hide = sess.assets.dialogue_cam_cfg.hide_menu_while_speaking;
                            if sess.behavior.dialogue.is_npc_speaking(hide) {
                                match kc {
                                    KeyCode::Escape | KeyCode::Tab => {
                                        if sess.behavior.dialogue.awaiting_slm
                                            || !sess.behavior.dialogue.try_skip_speaking()
                                        {
                                            sess.close_dialogue_all();
                                        }
                                    }
                                    KeyCode::Space | KeyCode::Enter | KeyCode::NumpadEnter => {
                                        sess.behavior.dialogue.try_skip_speaking();
                                    }
                                    _ => {}
                                }
                            } else {
                                match kc {
                                    KeyCode::Escape | KeyCode::Tab => {
                                        sess.close_dialogue_all();
                                    }
                                    KeyCode::Enter | KeyCode::NumpadEnter => {
                                        if !sess.behavior.dialogue.input_buf.trim().is_empty() {
                                            let url = sess.sanctuary_url.clone();
                                            sess.behavior.submit_player_message(&mut sess.world, &url);
                                        }
                                    }
                                    KeyCode::Backspace => {
                                        sess.behavior.dialogue.input_buf.pop();
                                    }
                                    _ => {
                                        if let Some(txt) = kev.text.as_ref() {
                                            for ch in txt.chars() {
                                                if !ch.is_control()
                                                    && sess.behavior.dialogue.input_buf.len() < 180
                                                {
                                                    sess.behavior.dialogue.input_buf.push(ch);
                                                    sess.behavior.dialogue.composer_focused = true;
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        return;
                    }
                    if sess.tween_ui.is_open() {
                        if down && crate::tween_ui::handle_menu_key(sess, kc) {
                            return;
                        }
                        if !down && crate::tween_ui::handle_menu_key_release(sess, kc) {
                            return;
                        }
                    }
                    if down && kev.repeat {
                        return;
                    }
                    sess.input.on_key(kc, down);
                    if down && sess.input.take_pressed(GameAction::Quicksave) {
                        if let Err(err) = sess.quicksave("quicksave") {
                            eprintln!("[oasis-save] quicksave failed: {err}");
                            sess.status_flash = Some((format!("Quicksave failed: {err}"), 2.2));
                        }
                    }
                    if down && sess.input.take_pressed(GameAction::Quickload) {
                        if let Err(err) = sess.quickload("quicksave") {
                            eprintln!("[oasis-save] quickload failed: {err}");
                            sess.status_flash = Some((format!("Quickload failed: {err}"), 2.2));
                        }
                    }
                    if down && sess.input.take_pressed(GameAction::Pause) {
                        if sess.input.cursor_locked {
                            sess.input.cursor_locked = false;
                            if let Some(win) = &self.window {
                                let _ = win.set_cursor_grab(CursorGrabMode::None);
                                win.set_cursor_visible(true);
                            }
                        }
                    }
                }
            }
            WindowEvent::RedrawRequested => {
                let now = Instant::now();
                let dt = (now - self.last_frame).as_secs_f32();
                self.last_frame = now;

                let mut sess = self.session.lock().unwrap();
                sess.step_frame(dt);

                if let Some(win) = &self.window {
                    let ui_or_dialogue = sess.camera.in_dialogue() || sess.tween_ui.is_open();
                    if ui_or_dialogue && sess.input.cursor_locked {
                        self.was_cursor_locked_before_dialogue = true;
                        sess.input.cursor_locked = false;
                        let _ = win.set_cursor_grab(CursorGrabMode::None);
                        win.set_cursor_visible(true);
                    } else if !ui_or_dialogue && self.was_cursor_locked_before_dialogue {
                        self.was_cursor_locked_before_dialogue = false;
                        sess.input.cursor_locked = true;
                        let _ = win
                            .set_cursor_grab(CursorGrabMode::Locked)
                            .or_else(|_| win.set_cursor_grab(CursorGrabMode::Confined));
                        win.set_cursor_visible(false);
                    }

                    let pov = if sess.camera.first_person { "1st" } else { "3rd" };
                    let new_title = if sess.camera.in_dialogue() {
                        "Oasis — The Sanctuary [Dialogue] — Type & Enter to Speak | Wheel Zoom/POV | Esc Leave".to_string()
                    } else if sess.tween_ui.is_open() {
                        "Oasis — The Sanctuary [Menu] — Click or Press [C/B/P/O/M/Q] | [Esc] Resume".to_string()
                    } else if sess.selection.focused.is_some() || sess.grab_latched {
                        format!("Oasis — The Sanctuary [{pov}]")
                    } else {
                        let hint = sess
                            .active_prompt
                            .as_deref()
                            .unwrap_or("WASD Move | F Activate | Alt+Wheel Cycle | V/Wheel POV | Tab Sneak");
                        format!("Oasis — The Sanctuary [{pov}] — {hint}")
                    };
                    if new_title != self.last_window_title {
                        win.set_title(&new_title);
                        self.last_window_title = new_title;
                    }
                }
                if let Some(r) = &mut self.renderer {
                    match r.render(&mut sess) {
                        Ok(()) => {}
                        Err(wgpu::SurfaceError::Lost) => {
                            if let Some(win) = &self.window {
                                let sz = win.inner_size();
                                r.resize(sz.width, sz.height);
                            }
                        }
                        Err(wgpu::SurfaceError::OutOfMemory) => event_loop.exit(),
                        Err(_) => {}
                    }
                }
                if !self.uncapped_fps && dt < 0.0025 {
                    self.fast_frame_streak = self.fast_frame_streak.saturating_add(1);
                } else {
                    self.fast_frame_streak = 0;
                }
                let pace_ms: u64 = if !self.window_focused {
                    33
                } else if !self.uncapped_fps && self.fast_frame_streak >= 3 {
                    16
                } else {
                    0
                };
                if pace_ms > 0 {
                    self.next_redraw_at = Instant::now() + Duration::from_millis(pace_ms);
                    event_loop.set_control_flow(ControlFlow::WaitUntil(self.next_redraw_at));
                } else {
                    self.next_redraw_at = Instant::now();
                    event_loop.set_control_flow(ControlFlow::Wait);
                    if let Some(win) = &self.window {
                        win.request_redraw();
                    }
                }
            }
            _ => {}
        }
    }

    fn about_to_wait(&mut self, event_loop: &ActiveEventLoop) {
        if let Some(win) = &self.window {
            let now = Instant::now();
            if now >= self.next_redraw_at {
                win.request_redraw();
            } else {
                event_loop.set_control_flow(ControlFlow::WaitUntil(self.next_redraw_at));
            }
        }
    }
}

fn flag_val(args: &[String], flag: &str) -> Option<String> {
    args.iter()
        .position(|a| a == flag)
        .and_then(|i| args.get(i + 1))
        .cloned()
}

fn notify_slm_startup_async(sanctuary_url: String) {
    std::thread::spawn(move || {
        use std::io::Write;
        use std::net::TcpStream;
        use std::time::Duration;
        let trimmed = sanctuary_url
            .trim_start_matches("http://")
            .trim_start_matches("https://");
        let host_port = trimmed.split('/').next().unwrap_or("127.0.0.1:5000");
        let Ok(mut stream) = TcpStream::connect(host_port) else {
            return;
        };
        let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
        let req = format!(
            "POST /api/oasis/slm/ensure_started HTTP/1.1\r\nHost: {host_port}\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
        );
        let _ = stream.write_all(req.as_bytes());
    });
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let plugins_dir = if let Some(explicit) = flag_val(&args, "--plugins") {
        PathBuf::from(explicit)
    } else if std::path::Path::new("data/oasis/plugins/loadorder.yaml").is_file() {
        PathBuf::from("data/oasis/plugins")
    } else {
        PathBuf::from("packages/oasis/plugins")
    };
    let loadorder_path = plugins_dir.join("loadorder.yaml");
    let opak_path = PathBuf::from(
        flag_val(&args, "--opak").unwrap_or_else(|| "data/oasis/world.opak".to_string()),
    );
    let cell_id =
        flag_val(&args, "--cell").unwrap_or_else(|| "sanctuary:cell_sanctuary_pool".to_string());
    let sanctuary_url =
        flag_val(&args, "--sanctuary-url").unwrap_or_else(|| "http://127.0.0.1:5000".to_string());
    let ipc_port: u16 = flag_val(&args, "--ipc-port")
        .and_then(|s| s.parse().ok())
        .unwrap_or(5191);

    let opak_mtime = std::fs::metadata(&opak_path).and_then(|m| m.modified()).ok();
    let needs_rebuild = opak_mtime.is_none() || oasis_core::vfs::resolve_plugin_roots(&loadorder_path).iter().any(|r| {
        fn newest(dir: &std::path::Path) -> Option<std::time::SystemTime> {
            let mut max_t = std::fs::metadata(dir).and_then(|m| m.modified()).ok();
            if let Ok(rd) = std::fs::read_dir(dir) {
                for ent in rd.flatten() {
                    let pt = ent.path();
                    let t = if pt.is_dir() { newest(&pt) } else { std::fs::metadata(&pt).and_then(|m| m.modified()).ok() };
                    if let Some(t) = t { max_t = Some(max_t.map_or(t, |cur| cur.max(t))); }
                }
            }
            max_t
        }
        newest(r).zip(opak_mtime).map(|(src_t, op_t)| src_t > op_t).unwrap_or(false)
    });
    if needs_rebuild {
        let rep = build_opak(&loadorder_path, &opak_path);
        if !rep.ok {
            eprintln!("Failed to compile .opak: {:?}", rep.validation.errors);
            process::exit(1);
        }
    }

    if let Some(frames_str) = flag_val(&args, "--headless-smoke") {
        let frames: u64 = frames_str.parse().unwrap_or(120);
        if let Err(e) = run_headless_smoke(&opak_path, &loadorder_path, &cell_id, frames) {
            eprintln!("Headless smoke failed: {e}");
            process::exit(1);
        }
        return;
    }

    let session = GameSession::new_with_audio(
        &opak_path,
        &loadorder_path,
        &cell_id,
        sanctuary_url.clone(),
        true,
    )
    .unwrap_or_else(|e| {
            eprintln!("Failed to start Oasis game: {e}");
            process::exit(1);
        });
    notify_slm_startup_async(sanctuary_url);
    let shared = Arc::new(Mutex::new(session));
    spawn_ipc_server(Arc::clone(&shared), ipc_port);

    let event_loop = EventLoop::new().expect("EventLoop::new");
    event_loop.set_control_flow(ControlFlow::Wait);
    let now = Instant::now();
    let mut app = OasisApp {
        session: shared,
        window: None,
        renderer: None,
        last_frame: now,
        next_redraw_at: now,
        window_focused: true,
        uncapped_fps: env::var("OASIS_UNCAPPED_FPS").ok().as_deref() == Some("1"),
        fast_frame_streak: 0,
        was_cursor_locked_before_dialogue: false,
        last_window_title: String::new(),
    };
    event_loop.run_app(&mut app).expect("run_app");
}
