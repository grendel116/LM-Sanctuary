use oasis_core::records::DialogueCameraConfig;

#[derive(Debug, Clone)]
pub struct DialogueCameraState {
    pub active: bool,
    pub target_head_world: Option<[f32; 3]>,
    pub saved_first_person: bool,
    pub saved_target_dist: f32,
    pub saved_over_shoulder_x: f32,
    pub dialogue_first_person: bool,
    pub dialogue_third_dist: f32,
    pub first_fov_offset_deg: f32,
    pub target_fov_deg: f32,
    pub last_measured_dist_m: f32,
    pub pov_key_held: bool,
    pub pov_key_scrolled: bool,
    pub exit_guard_s: f32,
    pub hide_menu_while_speaking: bool,
}

impl Default for DialogueCameraState {
    fn default() -> Self {
        Self {
            active: false,
            target_head_world: None,
            saved_first_person: false,
            saved_target_dist: 2.6,
            saved_over_shoulder_x: 0.0,
            dialogue_first_person: true,
            dialogue_third_dist: 2.4,
            first_fov_offset_deg: 0.0,
            target_fov_deg: 80.0,
            last_measured_dist_m: 0.0,
            pov_key_held: false,
            pov_key_scrolled: false,
            exit_guard_s: 0.0,
            hide_menu_while_speaking: true,
        }
    }
}

#[derive(Debug, Clone)]
pub struct SkyrimCamera {
    pub yaw: f32,
    pub pitch: f32,
    pub first_person: bool,
    pub third_person_dist: f32,
    pub target_dist: f32,
    pub fov_deg: f32,
    pub over_shoulder_x: f32,
    pub dialogue: DialogueCameraState,
}

impl Default for SkyrimCamera {
    fn default() -> Self {
        Self {
            yaw: std::f32::consts::PI, // Face -Z toward Sebile across the pool
            pitch: -0.10,
            first_person: false,
            third_person_dist: 2.6,
            target_dist: 2.6,
            fov_deg: 80.0,
            over_shoulder_x: 0.0,
            dialogue: DialogueCameraState::default(),
        }
    }
}

#[inline]
fn shortest_angle_diff_rad(from: f32, to: f32) -> f32 {
    let mut d = (to - from).rem_euclid(std::f32::consts::TAU);
    if d > std::f32::consts::PI {
        d -= std::f32::consts::TAU;
    }
    d
}

pub fn compute_dialogue_fov(
    dist_m: f32,
    first_person: bool,
    first_fov_offset_deg: f32,
    cfg: &DialogueCameraConfig,
) -> f32 {
    let dist_units = (dist_m * 70.0).max(35.0);
    let zoom_val = if first_person {
        cfg.first_person_zoom_units
    } else {
        cfg.third_person_zoom_units
    };
    let min_fov = if first_person { 15.0 } else { 30.0 };
    let max_fov = if first_person {
        cfg.default_first_fov_deg
    } else {
        cfg.default_world_fov_deg
    };
    let mut fov = ((zoom_val / dist_units).atan() * 2.0).to_degrees().round();
    if first_person {
        fov += first_fov_offset_deg;
    }
    fov.clamp(min_fov, max_fov)
}

impl SkyrimCamera {
    pub fn in_dialogue(&self) -> bool {
        self.dialogue.active
    }

    pub fn is_first_person_view(&self) -> bool {
        self.first_person || self.third_person_dist < 0.35
    }

    pub fn is_gameplay_input_locked(&self) -> bool {
        self.dialogue.active || self.dialogue.exit_guard_s > 0.0
    }

    pub fn toggle_pov(&mut self) {
        self.first_person = !self.first_person;
        if self.first_person {
            self.target_dist = 0.0;
            self.third_person_dist = 0.0;
        } else {
            self.target_dist = 2.6;
            self.third_person_dist = 0.85;
        }
    }

    pub fn apply_scroll(&mut self, delta: f32) {
        if delta.abs() < 0.001 {
            return;
        }
        if self.first_person {
            if delta < 0.0 {
                self.first_person = false;
                self.target_dist = (0.75 - delta * 0.35).clamp(0.85, 6.0);
                self.third_person_dist = 0.65;
            }
            return;
        }
        self.target_dist = (self.target_dist - delta * 0.45).clamp(0.0, 6.0);
        if self.target_dist < 0.55 {
            self.first_person = true;
            self.target_dist = 0.0;
            self.third_person_dist = 0.0;
        }
    }

    pub fn apply_mouse_look(&mut self, mouse_delta: [f32; 2]) {
        self.yaw -= mouse_delta[0] * 0.0024;
        self.pitch = (self.pitch - mouse_delta[1] * 0.0022).clamp(-1.35, 1.35);
    }

    pub fn update_zoom(&mut self, dt: f32) {
        self.third_person_dist += (self.target_dist - self.third_person_dist) * (dt * 12.0).min(1.0);
    }

    pub fn enter_dialogue(
        &mut self,
        head_world: [f32; 3],
        player_head_world: [f32; 3],
        room_half_extent: f32,
        cfg: &DialogueCameraConfig,
    ) {
        self.dialogue.saved_first_person = self.first_person;
        self.dialogue.saved_target_dist = if self.first_person {
            2.4
        } else {
            self.target_dist.max(1.2)
        };
        self.dialogue.saved_over_shoulder_x = self.over_shoulder_x;
        self.dialogue.dialogue_third_dist = self.dialogue.saved_target_dist;
        self.dialogue.first_fov_offset_deg = 0.0;
        self.dialogue.pov_key_held = false;
        self.dialogue.pov_key_scrolled = false;
        self.dialogue.target_head_world = Some(head_world);
        self.dialogue.hide_menu_while_speaking = cfg.hide_menu_while_speaking;
        self.dialogue.active = true;

        if cfg.force_first_person {
            self.first_person = true;
            self.target_dist = 0.0;
            self.third_person_dist = 0.0;
            self.dialogue.dialogue_first_person = true;
        } else {
            self.dialogue.dialogue_first_person = self.first_person;
            if !self.first_person {
                self.over_shoulder_x = cfg.over_shoulder_pos_m[0];
            }
        }

        let (eye, _) = self.compute_eye_and_target(player_head_world, room_half_extent);
        let dx = head_world[0] - eye[0];
        let dy = head_world[1] - eye[1];
        let dz = head_world[2] - eye[2];
        let dist_m = (dx * dx + dy * dy + dz * dz).sqrt().max(0.45);
        self.dialogue.last_measured_dist_m = dist_m;
        self.dialogue.target_fov_deg = compute_dialogue_fov(
            dist_m,
            self.dialogue.dialogue_first_person,
            0.0,
            cfg,
        );
    }

    pub fn exit_dialogue(&mut self, cfg: &DialogueCameraConfig) {
        if !self.dialogue.active {
            return;
        }
        self.dialogue.active = false;
        self.dialogue.target_head_world = None;
        self.dialogue.pov_key_held = false;
        self.dialogue.pov_key_scrolled = false;
        self.dialogue.first_fov_offset_deg = 0.0;
        self.dialogue.exit_guard_s = 0.25;
        self.over_shoulder_x = self.dialogue.saved_over_shoulder_x;
        if !self.dialogue.saved_first_person {
            self.first_person = false;
            self.target_dist = self.dialogue.saved_target_dist;
            if self.third_person_dist < 0.65 {
                self.third_person_dist = 0.65;
            }
        } else {
            self.first_person = true;
            self.target_dist = 0.0;
            self.third_person_dist = 0.0;
        }
        self.dialogue.target_fov_deg = if self.first_person {
            cfg.default_first_fov_deg
        } else {
            cfg.default_world_fov_deg
        };
    }

    pub fn set_dialogue_pov(
        &mut self,
        first_person: bool,
        player_head_world: [f32; 3],
        room_half_extent: f32,
        cfg: &DialogueCameraConfig,
    ) {
        if !self.dialogue.active {
            return;
        }
        self.dialogue.dialogue_first_person = first_person;
        self.first_person = first_person;
        if first_person {
            self.target_dist = 0.0;
            self.third_person_dist = 0.0;
        } else {
            self.over_shoulder_x = cfg.over_shoulder_pos_m[0];
            self.target_dist = self.dialogue.dialogue_third_dist.clamp(0.85, 4.5);
            self.third_person_dist = self.target_dist;
        }
        if let Some(head) = self.dialogue.target_head_world {
            let (eye, _) = self.compute_eye_and_target(player_head_world, room_half_extent);
            let dist_m = ((head[0] - eye[0]).powi(2)
                + (head[1] - eye[1]).powi(2)
                + (head[2] - eye[2]).powi(2))
            .sqrt()
            .max(0.45);
            self.dialogue.last_measured_dist_m = dist_m;
            self.dialogue.target_fov_deg = compute_dialogue_fov(
                dist_m,
                first_person,
                self.dialogue.first_fov_offset_deg,
                cfg,
            );
        }
    }

    pub fn on_dialogue_pov_key(
        &mut self,
        down: bool,
        player_head_world: [f32; 3],
        room_half_extent: f32,
        cfg: &DialogueCameraConfig,
    ) {
        if !self.dialogue.active {
            return;
        }
        if down {
            if !self.dialogue.pov_key_held {
                self.dialogue.pov_key_held = true;
                self.dialogue.pov_key_scrolled = false;
            }
        } else if self.dialogue.pov_key_held {
            if !self.dialogue.pov_key_scrolled {
                self.dialogue.first_fov_offset_deg = 0.0;
                let next_fp = !self.dialogue.dialogue_first_person;
                self.set_dialogue_pov(next_fp, player_head_world, room_half_extent, cfg);
            }
            self.dialogue.pov_key_held = false;
            self.dialogue.pov_key_scrolled = false;
        }
    }

    pub fn on_dialogue_scroll_zoom(
        &mut self,
        scroll_delta: f32,
        player_head_world: [f32; 3],
        room_half_extent: f32,
        cfg: &DialogueCameraConfig,
    ) {
        if !self.dialogue.active || scroll_delta.abs() < 0.01 {
            return;
        }
        self.dialogue.pov_key_scrolled = true;
        let dir = if scroll_delta > 0.0 { 1.0 } else { -1.0 };
        let Some(head) = self.dialogue.target_head_world else {
            return;
        };
        let (eye, _) = self.compute_eye_and_target(player_head_world, room_half_extent);
        let dist_m = ((head[0] - eye[0]).powi(2)
            + (head[1] - eye[1]).powi(2)
            + (head[2] - eye[2]).powi(2))
        .sqrt()
        .max(0.45);

        if self.dialogue.dialogue_first_person {
            let cur_fov = compute_dialogue_fov(
                dist_m,
                true,
                self.dialogue.first_fov_offset_deg,
                cfg,
            );
            if dir > 0.0 {
                if cur_fov > 15.0 {
                    self.dialogue.first_fov_offset_deg -= 8.0;
                    self.dialogue.target_fov_deg = compute_dialogue_fov(
                        dist_m,
                        true,
                        self.dialogue.first_fov_offset_deg,
                        cfg,
                    );
                }
            } else if cur_fov + 0.5 < cfg.default_first_fov_deg {
                self.dialogue.first_fov_offset_deg += 8.0;
                self.dialogue.target_fov_deg = compute_dialogue_fov(
                    dist_m,
                    true,
                    self.dialogue.first_fov_offset_deg,
                    cfg,
                );
            } else {
                self.dialogue.dialogue_third_dist = 1.1;
                self.set_dialogue_pov(false, player_head_world, room_half_extent, cfg);
            }
        } else if dir > 0.0 {
            if self.dialogue.dialogue_third_dist <= 0.90 {
                self.dialogue.first_fov_offset_deg = 0.0;
                self.set_dialogue_pov(true, player_head_world, room_half_extent, cfg);
            } else {
                self.dialogue.dialogue_third_dist =
                    (self.dialogue.dialogue_third_dist - 0.28).max(0.85);
                self.target_dist = self.dialogue.dialogue_third_dist;
            }
        } else {
            self.dialogue.dialogue_third_dist =
                (self.dialogue.dialogue_third_dist + 0.28).min(4.5);
            self.target_dist = self.dialogue.dialogue_third_dist;
        }
    }

    pub fn step_dialogue(
        &mut self,
        player_head_world: [f32; 3],
        player_sitting: bool,
        player_yaw_deg: &mut f32,
        room_half_extent: f32,
        cfg: &DialogueCameraConfig,
        dt: f32,
    ) {
        if self.dialogue.exit_guard_s > 0.0 {
            self.dialogue.exit_guard_s = (self.dialogue.exit_guard_s - dt).max(0.0);
        }

        let fov_rate = ((cfg.camera_speed / 42.0) * dt).clamp(0.05, 1.0);
        self.fov_deg += (self.dialogue.target_fov_deg - self.fov_deg) * fov_rate;

        if !self.dialogue.active {
            return;
        }

        self.first_person = self.dialogue.dialogue_first_person;
        self.target_dist = if self.dialogue.dialogue_first_person {
            0.0
        } else {
            self.dialogue.dialogue_third_dist
        };

        let Some(head) = self.dialogue.target_head_world else {
            return;
        };
        let aim = [
            head[0],
            head[1]
                + if self.dialogue.dialogue_first_person {
                    cfg.first_person_height_offset_m
                } else {
                    0.0
                },
            head[2],
        ];
        let (eye, _) = self.compute_eye_and_target(player_head_world, room_half_extent);
        let dx = aim[0] - eye[0];
        let dy = aim[1] - eye[1];
        let dz = aim[2] - eye[2];
        let dist_m = (dx * dx + dy * dy + dz * dz).sqrt().max(0.35);

        if (dist_m - self.dialogue.last_measured_dist_m).abs() >= 0.08 {
            self.dialogue.last_measured_dist_m = dist_m;
            self.dialogue.target_fov_deg = compute_dialogue_fov(
                dist_m,
                self.dialogue.dialogue_first_person,
                self.dialogue.first_fov_offset_deg,
                cfg,
            );
        }

        if cfg.lock_on {
            let horiz = (dx * dx + dz * dz).sqrt().max(0.05);
            let desired_yaw = dx.atan2(dz);
            let desired_pitch = dy.atan2(horiz).clamp(-1.1, 1.1);
            let rot_rate = ((cfg.camera_speed / 45.0) * dt).clamp(0.06, 1.0);

            let yaw_err = shortest_angle_diff_rad(self.yaw, desired_yaw);
            self.yaw += yaw_err * rot_rate;
            if player_sitting && self.dialogue.dialogue_first_person {
                let seat_yaw = player_yaw_deg.to_radians();
                let rel = shortest_angle_diff_rad(seat_yaw, self.yaw).clamp(-1.55, 1.55);
                self.yaw = seat_yaw + rel;
            } else {
                let py_rad = player_yaw_deg.to_radians();
                let p_err = shortest_angle_diff_rad(py_rad, desired_yaw);
                *player_yaw_deg = (py_rad + p_err * rot_rate).to_degrees();
            }
            self.pitch += (desired_pitch - self.pitch) * rot_rate;
        }
    }

    /// Replaces the hidden player head in 1st person by placing the camera lens slightly
    /// in front of the live animated `Head` bone (`player_head_world`), flexing forward on
    /// steep downward pitch so sneaking spines/collars never clip into the near plane.
    pub fn compute_eye_and_target(
        &self,
        player_head_world: [f32; 3],
        room_half_extent: f32,
    ) -> ([f32; 3], [f32; 3]) {
        self.compute_eye_and_target_in_bounds(
            player_head_world,
            [room_half_extent * 2.0, 5.78, room_half_extent * 2.0],
        )
    }

    pub fn compute_eye_and_target_in_bounds(
        &self,
        player_head_world: [f32; 3],
        bounds_m: [f32; 3],
    ) -> ([f32; 3], [f32; 3]) {
        let anchor = player_head_world;
        let hx = (bounds_m[0] * 0.5 - 0.25).max(0.5);
        let hz = (bounds_m[2] * 0.5 - 0.25).max(0.5);
        let max_y = (bounds_m[1] - 0.18).clamp(1.2, 5.6);

        let (sy, cy) = self.yaw.sin_cos();
        let (sp, cp) = self.pitch.sin_cos();
        let forward = [sy * cp, sp, cy * cp];

        if self.is_first_person_view() {
            let look_down = (-self.pitch).max(0.0);
            let lens_fwd = 0.22 + 0.09 * look_down.sin();
            let mut eye = [
                anchor[0] + sy * lens_fwd,
                anchor[1] + 0.015 - 0.025 * look_down.sin(),
                anchor[2] + cy * lens_fwd,
            ];
            if anchor[2] <= 7.0 {
                eye[1] = eye[1].clamp(0.25, max_y);
            }
            let target = [
                eye[0] + forward[0],
                eye[1] + forward[1],
                eye[2] + forward[2],
            ];
            return (eye, target);
        }

        let right = [-cy, 0.0, sy];
        let eye = if anchor[2] <= 7.0 {
            let origin = [
                (anchor[0] + right[0] * self.over_shoulder_x).clamp(-hx, hx),
                (anchor[1] + 0.18).clamp(0.25, max_y),
                (anchor[2] + right[2] * self.over_shoulder_x).clamp(-hz, hz),
            ];
            let desired_eye = [
                origin[0] - forward[0] * self.third_person_dist,
                origin[1] - forward[1] * self.third_person_dist,
                origin[2] - forward[2] * self.third_person_dist,
            ];
            let d = [
                desired_eye[0] - origin[0],
                desired_eye[1] - origin[1],
                desired_eye[2] - origin[2],
            ];
            let mut t = 1.0f32;
            for &(min_b, max_b, o, dir) in &[
                (-hx, hx, origin[0], d[0]),
                (0.25, max_y, origin[1], d[1]),
                (-hz, hz, origin[2], d[2]),
            ] {
                if dir > 1e-6 {
                    t = t.min((max_b - o) / dir);
                } else if dir < -1e-6 {
                    t = t.min((min_b - o) / dir);
                }
            }
            let t = t.clamp(0.0, 1.0);
            [
                (origin[0] + d[0] * t).clamp(-hx, hx),
                (origin[1] + d[1] * t).clamp(0.25, max_y),
                (origin[2] + d[2] * t).clamp(-hz, hz),
            ]
        } else {
            let raw_y = anchor[1] - forward[1] * self.third_person_dist + 0.18;
            [
                anchor[0] - forward[0] * self.third_person_dist + right[0] * self.over_shoulder_x,
                raw_y.max(anchor[1] - 1.35),
                anchor[2] - forward[2] * self.third_person_dist + right[2] * self.over_shoulder_x,
            ]
        };

        let look_at = [
            anchor[0] + forward[0] * 4.0 + right[0] * (self.over_shoulder_x * 0.4),
            anchor[1] + forward[1] * 4.0,
            anchor[2] + forward[2] * 4.0 + right[2] * (self.over_shoulder_x * 0.4),
        ];
        (eye, look_at)
    }

    pub fn sight_ray(
        &self,
        player_head_world: [f32; 3],
        room_half_extent: f32,
    ) -> ([f32; 3], [f32; 3]) {
        let (eye, look_at) = self.compute_eye_and_target(player_head_world, room_half_extent);
        let dx = look_at[0] - eye[0];
        let dy = look_at[1] - eye[1];
        let dz = look_at[2] - eye[2];
        let len = (dx * dx + dy * dy + dz * dz).sqrt().max(1e-5);
        (eye, [dx / len, dy / len, dz / len])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn simple_bethesda_camera_zooms_fov_forces_1st_person_and_restores_3rd_person_on_exit() {
        let cfg = DialogueCameraConfig::default();
        let mut cam = SkyrimCamera::default();
        assert!(!cam.first_person);
        assert!((cam.target_dist - 2.6).abs() < 1e-4);
        assert!((cam.fov_deg - 80.0).abs() < 1e-4);

        let player_head = [0.0, 1.57, -1.4];
        let sebile_head = [0.0, 1.35, -3.1];
        cam.enter_dialogue(sebile_head, player_head, 9.0, &cfg);
        assert!(cam.in_dialogue());
        assert!(cam.first_person, "bForceFirstPerson=true should enter 1st person");
        assert!(
            cam.dialogue.target_fov_deg >= 32.0 && cam.dialogue.target_fov_deg <= 46.0,
            "Expected ~37 deg optical portrait FOV, got {}",
            cam.dialogue.target_fov_deg
        );

        let mut player_yaw = 180.0;
        for _ in 0..30 {
            cam.step_dialogue(player_head, false, &mut player_yaw, 9.0, &cfg, 0.016);
        }
        assert!(cam.fov_deg < 48.0, "FOV should glide toward portrait zoom, got {}", cam.fov_deg);

        // Tap [V] -> switches to 3rd person over-shoulder dialogue POV
        cam.on_dialogue_pov_key(true, player_head, 9.0, &cfg);
        cam.on_dialogue_pov_key(false, player_head, 9.0, &cfg);
        assert!(!cam.dialogue.dialogue_first_person);
        assert!(!cam.first_person);

        // Exit dialogue -> restores 3rd person dist 2.6, 80 deg target FOV, and 0.25s click guard
        cam.exit_dialogue(&cfg);
        assert!(!cam.in_dialogue());
        assert!(cam.is_gameplay_input_locked());
        assert!(!cam.first_person);
        assert!((cam.target_dist - 2.6).abs() < 1e-4);
        assert!((cam.dialogue.target_fov_deg - 80.0).abs() < 1e-4);
    }

    #[test]
    fn third_person_camera_follows_player_into_inward_castle_and_courtyard() {
        let cam = SkyrimCamera::default();
        let anchor = [0.0, -1.43, 20.0];
        let (eye, _) = cam.compute_eye_and_target(anchor, 7.0);
        assert!(
            eye[2] > 15.0,
            "3rd-person camera must follow player into courtyard, got eye_z={}",
            eye[2]
        );
        assert!(
            eye[1] < 0.0,
            "3rd-person camera must descend into -3m courtyard, got eye_y={}",
            eye[1]
        );
    }

    #[test]
    fn third_person_camera_is_restrained_by_rectangular_walls_and_ceiling() {
        let mut cam = SkyrimCamera::default();
        cam.third_person_dist = 3.5;
        cam.yaw = 0.0; // Facing +Z, so camera orbits toward -Z
        cam.pitch = 0.85; // Looking steep up, so camera dips below; test -pitch next
        let bounds = [18.4, 3.80, 11.2];
        let max_y = bounds[1] - 0.18;
        let hz = bounds[2] * 0.5 - 0.25;

        // Backing toward North wall (-Z)
        let (eye_wall, _) = cam.compute_eye_and_target_in_bounds([0.0, 1.57, -4.5], bounds);
        assert!(
            eye_wall[2] >= -hz - 1e-4,
            "Camera eye Z must stay inside North wall (-{hz}), got {}",
            eye_wall[2]
        );

        // Looking steep down (-pitch) near South wall (+Z) lifts camera up toward ceiling
        cam.pitch = -1.1;
        let (eye_ceil, _) = cam.compute_eye_and_target_in_bounds([0.0, 2.8, 4.8], bounds);
        assert!(
            eye_ceil[1] <= max_y + 1e-4,
            "Camera eye Y must stay under ceiling ({max_y}), got {}",
            eye_ceil[1]
        );
        assert!(
            eye_ceil[2] <= hz + 1e-4,
            "Camera eye Z must stay inside South wall (+{hz}), got {}",
            eye_ceil[2]
        );
    }
}
