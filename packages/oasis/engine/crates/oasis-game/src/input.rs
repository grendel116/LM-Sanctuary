use oasis_core::records::ControlScheme;
use std::collections::{BTreeMap, HashSet};
use winit::keyboard::KeyCode;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum GameAction {
    Forward,
    Back,
    StrafeLeft,
    StrafeRight,
    Activate,
    Siphon,
    ReadyWeapon,
    TweenMenu,
    Bag,
    Synthesis,
    Social,
    WorldMap,
    Favorites,
    Quick1,
    Quick2,
    Quick3,
    Quick4,
    TogglePov,
    Jump,
    Sprint,
    Sneak,
    WalkHold,
    ToggleAlwaysRun,
    AutoMove,
    Groove,
    Pause,
}

pub struct InputState {
    pub key_to_action: BTreeMap<KeyCode, GameAction>,
    pub held_actions: HashSet<GameAction>,
    pub pressed_actions: HashSet<GameAction>,
    pub held_keys: HashSet<KeyCode>,
    pub always_run: bool,
    pub auto_move: bool,
    pub sneaking: bool,
    pub cursor_locked: bool,
    pub mouse_delta: [f32; 2],
    pub cursor_pos: [f32; 2],
    pub cursor_moved_this_frame: bool,
    pub scroll_delta: f32,
    pub lmb_held: bool,
    pub lmb_pressed: bool,
    pub lmb_released: bool,
    pub rmb_held: bool,
    pub rmb_pressed: bool,
    pub rmb_released: bool,
}

fn parse_keycode(name: &str) -> Option<KeyCode> {
    match name.trim() {
        "KeyW" => Some(KeyCode::KeyW),
        "KeyS" => Some(KeyCode::KeyS),
        "KeyA" => Some(KeyCode::KeyA),
        "KeyD" => Some(KeyCode::KeyD),
        "KeyF" => Some(KeyCode::KeyF),
        "KeyG" => Some(KeyCode::KeyG),
        "KeyZ" => Some(KeyCode::KeyZ),
        "KeyC" => Some(KeyCode::KeyC),
        "KeyV" => Some(KeyCode::KeyV),
        "KeyE" => Some(KeyCode::KeyE),
        "KeyQ" => Some(KeyCode::KeyQ),
        "KeyT" => Some(KeyCode::KeyT),
        "KeyJ" => Some(KeyCode::KeyJ),
        "KeyB" => Some(KeyCode::KeyB),
        "KeyP" => Some(KeyCode::KeyP),
        "KeyO" => Some(KeyCode::KeyO),
        "KeyI" => Some(KeyCode::KeyI),
        "KeyM" => Some(KeyCode::KeyM),
        "Digit1" => Some(KeyCode::Digit1),
        "Digit2" => Some(KeyCode::Digit2),
        "Digit3" => Some(KeyCode::Digit3),
        "Digit4" => Some(KeyCode::Digit4),
        "Space" => Some(KeyCode::Space),
        "ShiftLeft" => Some(KeyCode::ShiftLeft),
        "Tab" => Some(KeyCode::Tab),
        "AltLeft" => Some(KeyCode::AltLeft),
        "ControlLeft" => Some(KeyCode::ControlLeft),
        "CapsLock" => Some(KeyCode::CapsLock),
        "Escape" => Some(KeyCode::Escape),
        _ => None,
    }
}

impl InputState {
    pub fn from_control_scheme(scheme: Option<&ControlScheme>) -> Self {
        let mut map = BTreeMap::new();
        let defaults = [
            ("forward", KeyCode::KeyW, GameAction::Forward),
            ("back", KeyCode::KeyS, GameAction::Back),
            ("strafe_left", KeyCode::KeyA, GameAction::StrafeLeft),
            ("strafe_right", KeyCode::KeyD, GameAction::StrafeRight),
            ("activate", KeyCode::KeyF, GameAction::Activate),
            ("siphon", KeyCode::KeyE, GameAction::Siphon),
            ("ready_weapon", KeyCode::KeyZ, GameAction::ReadyWeapon),
            ("tween_menu", KeyCode::KeyC, GameAction::TweenMenu),
            ("inventory", KeyCode::KeyB, GameAction::Bag),
            ("magic", KeyCode::KeyP, GameAction::Synthesis),
            ("social", KeyCode::KeyO, GameAction::Social),
            ("map", KeyCode::KeyM, GameAction::WorldMap),
            ("favorites", KeyCode::KeyQ, GameAction::Favorites),
            ("quick_1", KeyCode::Digit1, GameAction::Quick1),
            ("quick_2", KeyCode::Digit2, GameAction::Quick2),
            ("quick_3", KeyCode::Digit3, GameAction::Quick3),
            ("quick_4", KeyCode::Digit4, GameAction::Quick4),
            ("toggle_pov", KeyCode::KeyV, GameAction::TogglePov),
            ("jump", KeyCode::Space, GameAction::Jump),
            ("sprint", KeyCode::ShiftLeft, GameAction::Sprint),
            ("sneak", KeyCode::Tab, GameAction::Sneak),
            ("walk_hold", KeyCode::AltLeft, GameAction::WalkHold),
            ("toggle_always_run", KeyCode::ControlLeft, GameAction::ToggleAlwaysRun),
            ("auto_move", KeyCode::CapsLock, GameAction::AutoMove),
            ("groove", KeyCode::KeyG, GameAction::Groove),
            ("pause", KeyCode::Escape, GameAction::Pause),
        ];

        for (name, fallback_kc, action) in defaults {
            let kc = scheme
                .and_then(|s| s.bindings.get(name))
                .and_then(|k| parse_keycode(k))
                .unwrap_or(fallback_kc);
            map.insert(kc, action);
        }

        Self {
            key_to_action: map,
            held_actions: HashSet::new(),
            pressed_actions: HashSet::new(),
            held_keys: HashSet::new(),
            always_run: true,
            auto_move: false,
            sneaking: false,
            cursor_locked: false,
            mouse_delta: [0.0, 0.0],
            cursor_pos: [0.0, 0.0],
            cursor_moved_this_frame: false,
            scroll_delta: 0.0,
            lmb_held: false,
            lmb_pressed: false,
            lmb_released: false,
            rmb_held: false,
            rmb_pressed: false,
            rmb_released: false,
        }
    }

    pub fn on_key(&mut self, kc: KeyCode, down: bool) {
        if down {
            self.held_keys.insert(kc);
        } else {
            self.held_keys.remove(&kc);
        }
        if let Some(&act) = self.key_to_action.get(&kc) {
            if down {
                if !self.held_actions.contains(&act) {
                    self.pressed_actions.insert(act);
                    match act {
                        GameAction::ToggleAlwaysRun => self.always_run = !self.always_run,
                        GameAction::AutoMove => self.auto_move = !self.auto_move,
                        GameAction::Sneak => self.sneaking = !self.sneaking,
                        _ => {}
                    }
                }
                self.held_actions.insert(act);
            } else {
                self.held_actions.remove(&act);
            }
        }
    }

    pub fn is_key_name_held(&self, name: &str) -> bool {
        parse_keycode(name).is_some_and(|kc| self.held_keys.contains(&kc))
    }

    pub fn take_pressed(&mut self, act: GameAction) -> bool {
        self.pressed_actions.remove(&act)
    }

    pub fn is_held(&self, act: GameAction) -> bool {
        self.held_actions.contains(&act)
    }

    pub fn on_mouse_left(&mut self, down: bool) {
        if down {
            if !self.lmb_held {
                self.lmb_pressed = true;
            }
            self.lmb_held = true;
        } else {
            if self.lmb_held {
                self.lmb_released = true;
            }
            self.lmb_held = false;
        }
    }

    pub fn on_mouse_right(&mut self, down: bool) {
        if down {
            if !self.rmb_held {
                self.rmb_pressed = true;
            }
            self.rmb_held = true;
        } else {
            if self.rmb_held {
                self.rmb_released = true;
            }
            self.rmb_held = false;
        }
    }

    pub fn clear_frame_deltas(&mut self) {
        self.pressed_actions.clear();
        self.mouse_delta = [0.0, 0.0];
        self.cursor_moved_this_frame = false;
        self.scroll_delta = 0.0;
        self.lmb_pressed = false;
        self.lmb_released = false;
        self.rmb_pressed = false;
        self.rmb_released = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_controls_match_skyrim_control_map() {
        let inp = InputState::from_control_scheme(None);
        assert_eq!(inp.key_to_action.get(&KeyCode::KeyF), Some(&GameAction::Activate));
        assert_eq!(inp.key_to_action.get(&KeyCode::Tab), Some(&GameAction::Sneak));
        assert_eq!(inp.key_to_action.get(&KeyCode::ShiftLeft), Some(&GameAction::Sprint));
        assert_eq!(inp.key_to_action.get(&KeyCode::AltLeft), Some(&GameAction::WalkHold));
        assert_eq!(inp.key_to_action.get(&KeyCode::ControlLeft), Some(&GameAction::ToggleAlwaysRun));
        assert_eq!(inp.key_to_action.get(&KeyCode::CapsLock), Some(&GameAction::AutoMove));
        assert_eq!(inp.key_to_action.get(&KeyCode::KeyV), Some(&GameAction::TogglePov));
        assert_eq!(inp.key_to_action.get(&KeyCode::KeyZ), Some(&GameAction::ReadyWeapon));
        assert_eq!(inp.key_to_action.get(&KeyCode::KeyG), Some(&GameAction::Groove));
    }
}
