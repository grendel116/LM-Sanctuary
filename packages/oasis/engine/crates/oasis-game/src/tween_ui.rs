use crate::game_state::{EquipHand, EquippedWeapon, GameSession, HandItem};
use crate::hud_font::{push_quad, push_text, HudVertex};
use oasis_core::records::WeaponClass;
use winit::keyboard::KeyCode;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MenuScreen {
    Closed,
    TweenHub,
    Bag,
    WorldInfo,
    Social,
    WorldMap,
    QuickFavorites,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum QuickBinding {
    SpellForcePulse { hand: EquipHand },
    Weapon {
        ref_id: String,
        label: String,
        hand: EquipHand,
    },
    Consumable { item_id: String, label: String },
}

#[derive(Debug, Clone)]
pub struct UiClickRegion {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
    pub action: UiClickAction,
}

#[derive(Debug, Clone)]
pub enum UiClickAction {
    CloseMenu,
    OpenScreen(MenuScreen),
    BagGearRow(usize),
    EquipGearHand { idx: usize, hand: EquipHand },
    ToggleWearable,
    DropGear(usize),
    BindQuickSlot { slot: usize, binding: QuickBinding },
    BeckonActor(String),
    CyclePartyCompanion(usize),
    ActivateQuickSlot(usize),
    UseConsumable(String),
    OpenCodex(String),
    CloseCodex,
}

pub struct TweenUiState {
    pub screen: MenuScreen,
    pub selected_idx: usize,
    pub quick_slots: [Option<QuickBinding>; 4],
    pub active_quick_slot: Option<usize>,
    pub click_regions: Vec<UiClickRegion>,
    pub hovered_hub_screen: Option<MenuScreen>,
    pub key_selected_hub_screen: Option<MenuScreen>,
    pub active_codex_id: Option<String>,
}

impl Default for TweenUiState {
    fn default() -> Self {
        Self {
            screen: MenuScreen::Closed,
            selected_idx: 0,
            quick_slots: [None, None, None, None],
            active_quick_slot: None,
            click_regions: Vec::new(),
            hovered_hub_screen: None,
            key_selected_hub_screen: None,
            active_codex_id: None,
        }
    }
}

impl TweenUiState {
    pub fn is_open(&self) -> bool {
        self.screen != MenuScreen::Closed
    }

    pub fn open_or_toggle(&mut self, target: MenuScreen) {
        self.hovered_hub_screen = None;
        self.key_selected_hub_screen = None;
        self.active_codex_id = None;
        if self.screen == target {
            self.screen = MenuScreen::Closed;
        } else {
            self.screen = target;
            self.selected_idx = 0;
        }
    }

    pub fn close(&mut self) {
        self.hovered_hub_screen = None;
        self.key_selected_hub_screen = None;
        self.active_codex_id = None;
        self.screen = MenuScreen::Closed;
    }

    pub fn bind_slot(&mut self, slot: usize, binding: QuickBinding) {
        if slot < 4 {
            self.quick_slots[slot] = Some(binding);
        }
    }
}

pub fn weapon_display_name(base_editor_id: &str, ref_id: &str) -> String {
    match base_editor_id {
        "core:item_runed_warhammer" => "Runed Warhammer".to_string(),
        "core:item_short_sword" => "Sanctuary Short Sword".to_string(),
        "core:item_recurve_bow" => "Sanctuary Recurve Bow".to_string(),
        "core:item_aegis_shield" => "Sanctuary Aegis Shield".to_string(),
        "sanctuary:item_silk_sanctuary_wrap" => "Silk Sanctuary Wrap".to_string(),
        _ => ref_id.to_string(),
    }
}

fn weapon_class_label(c: WeaponClass) -> &'static str {
    match c {
        WeaponClass::Short => "Shortblade",
        WeaponClass::Long => "Greatweapon",
        WeaponClass::Bow => "Bow",
        WeaponClass::Shield => "Shield",
    }
}

fn friendly_activity(posture: &str) -> &'static str {
    match posture {
        "sitting_lounge" => "Resting on the velvet lounge",
        "sitting_poolside" => "Sitting by the pool",
        "wading" => "Wading in the pool",
        "warming_hands" => "Warming by the brazier",
        "grooving" => "Grooving",
        "walking" | "running" => "Walking nearby",
        "dialogue" => "Speaking with you",
        _ => "Relaxing in The Sanctuary",
    }
}

fn point_in(x: f32, y: f32, r: &UiClickRegion) -> bool {
    x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h
}

fn active_list_len(sess: &GameSession) -> usize {
    match sess.tween_ui.screen {
        MenuScreen::Bag => collect_gear_entries(sess).len(),
        MenuScreen::Social => 1,
        _ => 0,
    }
}

pub fn handle_menu_scroll(sess: &mut GameSession, delta_y: f32) -> bool {
    if !sess.tween_ui.is_open() || delta_y.abs() < 0.05 {
        return false;
    }
    let len = active_list_len(sess);
    if len == 0 {
        return true;
    }
    if delta_y > 0.0 {
        sess.tween_ui.selected_idx = sess.tween_ui.selected_idx.saturating_sub(1);
    } else {
        sess.tween_ui.selected_idx = (sess.tween_ui.selected_idx + 1).min(len - 1);
    }
    true
}

fn hub_direction_target(kc: KeyCode) -> Option<MenuScreen> {
    match kc {
        KeyCode::KeyW | KeyCode::ArrowUp => Some(MenuScreen::WorldInfo),
        KeyCode::KeyA | KeyCode::ArrowLeft => Some(MenuScreen::Bag),
        KeyCode::KeyD | KeyCode::ArrowRight => Some(MenuScreen::Social),
        KeyCode::KeyS | KeyCode::ArrowDown => Some(MenuScreen::WorldMap),
        _ => None,
    }
}

fn play_ui_sfx(sess: &GameSession, category: &str) {
    let pos = sess.current_player_pos();
    let _ = sess.audio.play_category(category, pos, pos);
}

fn toggle_menu_sfx(sess: &mut GameSession, target: MenuScreen) {
    sess.tween_ui.open_or_toggle(target);
    play_ui_sfx(
        sess,
        if sess.tween_ui.is_open() {
            "ui_open"
        } else {
            "ui_close"
        },
    );
}

pub fn handle_menu_key_release(sess: &mut GameSession, kc: KeyCode) -> bool {
    if sess.tween_ui.screen != MenuScreen::TweenHub {
        return false;
    }
    if kc == KeyCode::KeyC {
        if let Some(target) = sess
            .tween_ui
            .hovered_hub_screen
            .take()
            .or_else(|| sess.tween_ui.key_selected_hub_screen.take())
        {
            toggle_menu_sfx(sess, target);
            return true;
        }
        return false;
    }
    if let Some(target) = hub_direction_target(kc) {
        if sess.tween_ui.key_selected_hub_screen == Some(target) {
            sess.tween_ui.key_selected_hub_screen = None;
            toggle_menu_sfx(sess, target);
            return true;
        }
    }
    false
}

pub fn handle_menu_key(sess: &mut GameSession, kc: KeyCode) -> bool {
    if !sess.tween_ui.is_open() {
        return false;
    }
    match kc {
        KeyCode::Escape | KeyCode::Tab => {
            if sess.tween_ui.active_codex_id.is_some() {
                sess.tween_ui.active_codex_id = None;
                play_ui_sfx(sess, "ui_close");
                return true;
            }
            sess.tween_ui.close();
            play_ui_sfx(sess, "ui_close");
            true
        }
        KeyCode::KeyC => {
            toggle_menu_sfx(sess, MenuScreen::TweenHub);
            true
        }
        KeyCode::KeyB => {
            toggle_menu_sfx(sess, MenuScreen::Bag);
            true
        }
        KeyCode::KeyI => {
            toggle_menu_sfx(sess, MenuScreen::WorldInfo);
            true
        }
        KeyCode::KeyO => {
            toggle_menu_sfx(sess, MenuScreen::Social);
            true
        }
        KeyCode::KeyM => {
            toggle_menu_sfx(sess, MenuScreen::WorldMap);
            true
        }
        KeyCode::KeyQ => {
            toggle_menu_sfx(sess, MenuScreen::QuickFavorites);
            true
        }
        KeyCode::KeyW | KeyCode::ArrowUp if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.key_selected_hub_screen = Some(MenuScreen::WorldInfo);
            play_ui_sfx(sess, "ui_select");
            true
        }
        KeyCode::KeyA | KeyCode::ArrowLeft if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.key_selected_hub_screen = Some(MenuScreen::Bag);
            play_ui_sfx(sess, "ui_select");
            true
        }
        KeyCode::KeyD | KeyCode::ArrowRight if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.key_selected_hub_screen = Some(MenuScreen::Social);
            play_ui_sfx(sess, "ui_select");
            true
        }
        KeyCode::KeyS | KeyCode::ArrowDown if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.key_selected_hub_screen = Some(MenuScreen::WorldMap);
            play_ui_sfx(sess, "ui_select");
            true
        }
        KeyCode::ArrowUp | KeyCode::KeyW => {
            let len = active_list_len(sess);
            if len > 0 {
                let prev = sess.tween_ui.selected_idx;
                sess.tween_ui.selected_idx = prev.saturating_sub(1);
                if sess.tween_ui.selected_idx != prev {
                    play_ui_sfx(sess, "ui_select");
                }
            }
            true
        }
        KeyCode::ArrowDown | KeyCode::KeyS => {
            let len = active_list_len(sess);
            if len > 0 {
                let prev = sess.tween_ui.selected_idx;
                sess.tween_ui.selected_idx = (prev + 1).min(len - 1);
                if sess.tween_ui.selected_idx != prev {
                    play_ui_sfx(sess, "ui_select");
                }
            }
            true
        }
        KeyCode::KeyF | KeyCode::Enter | KeyCode::NumpadEnter => {
            match sess.tween_ui.screen {
                MenuScreen::Bag => {
                    select_gear_with_f_key(sess, sess.tween_ui.selected_idx);
                }
                MenuScreen::Social => {
                    if let Some(target_id) = sess
                        .world
                        .entities
                        .iter()
                        .find(|e| e.kind == "Actor" && e.ref_id != "visitor_01")
                        .map(|e| (e.ref_id.clone(), e.display_name.clone()))
                    {
                        sess.behavior
                            .beckon_actor(&mut sess.world, &target_id.0, &sess.sanctuary_url);
                        sess.status_flash = Some((format!("Called {} over", target_id.1), 1.6));
                        sess.tween_ui.close();
                    }
                }
                _ => {}
            }
            true
        }
        KeyCode::KeyX | KeyCode::KeyR => {
            if sess.tween_ui.screen == MenuScreen::Bag {
                drop_gear_at(sess, sess.tween_ui.selected_idx);
            }
            true
        }
        KeyCode::Digit1 | KeyCode::Digit2 | KeyCode::Digit3 | KeyCode::Digit4 => {
            let slot = match kc {
                KeyCode::Digit1 => 0,
                KeyCode::Digit2 => 1,
                KeyCode::Digit3 => 2,
                _ => 3,
            };
            if sess.tween_ui.screen == MenuScreen::QuickFavorites {
                activate_quick_slot(sess, slot);
                sess.tween_ui.close();
            } else if sess.tween_ui.screen == MenuScreen::Bag {
                if let Some(qb) = selected_gear_quick_binding(sess) {
                    sess.tween_ui.bind_slot(slot, qb);
                    sess.status_flash =
                        Some((format!("Bound to Quick Slot [{}]", slot + 1), 1.4));
                }
            }
            true
        }
        _ => true,
    }
}

pub fn handle_menu_click(sess: &mut GameSession, cursor_pos: [f32; 2]) -> bool {
    if !sess.tween_ui.is_open() {
        return false;
    }
    let hit = sess
        .tween_ui
        .click_regions
        .iter()
        .rev()
        .find(|r| point_in(cursor_pos[0], cursor_pos[1], r))
        .map(|r| r.action.clone());

    let Some(action) = hit else {
        return true;
    };

    match action {
        UiClickAction::CloseMenu => {
            sess.tween_ui.close();
            play_ui_sfx(sess, "ui_close");
        }
        UiClickAction::OpenScreen(s) => toggle_menu_sfx(sess, s),
        UiClickAction::BagGearRow(idx) => {
            // Clicking a consumable or ammo row only selects it; use requires [F] or the Use button.
            sess.tween_ui.selected_idx = idx;
            let is_select_only = matches!(
                collect_gear_entries(sess).get(idx).map(|e| &e.kind),
                Some(GearKind::Consumable(_, _))
                    | Some(GearKind::Ammo(_, _))
                    | Some(GearKind::CodexBook { .. })
            );
            if is_select_only {
                play_ui_sfx(sess, "ui_select");
            } else {
                equip_or_toggle_gear_at(sess, idx, EquipHand::Right);
                play_ui_sfx(sess, "equip");
            }
        }
        UiClickAction::EquipGearHand { idx, hand } => {
            sess.tween_ui.selected_idx = idx;
            equip_or_toggle_gear_at(sess, idx, hand);
            play_ui_sfx(sess, "equip");
        }
        UiClickAction::ToggleWearable => {
            sess.player_wearing_wrap = !sess.player_wearing_wrap;
            sess.spawn_pop_burst(sess.last_player_heart_world, sess.player_wearing_wrap, 0.78);
            play_ui_sfx(sess, "equip");
            let verb = if sess.player_wearing_wrap {
                "Wore"
            } else {
                "Stored"
            };
            sess.status_flash = Some((format!("{verb} Silk Sanctuary Wrap"), 1.3));
        }
        UiClickAction::DropGear(idx) => {
            drop_gear_at(sess, idx);
        }
        UiClickAction::BindQuickSlot { slot, binding } => {
            sess.tween_ui.bind_slot(slot, binding);
            play_ui_sfx(sess, "ui_select");
            sess.status_flash = Some((format!("Bound to Quick Slot [{}]", slot + 1), 1.4));
        }
        UiClickAction::BeckonActor(ref_id) => {
            let disp = sess
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == ref_id)
                .map(|e| e.display_name.clone())
                .unwrap_or_else(|| ref_id.clone());
            sess.behavior
                .beckon_actor(&mut sess.world, &ref_id, &sess.sanctuary_url);
            sess.status_flash = Some((format!("Called {disp} over"), 1.6));
            sess.tween_ui.close();
            play_ui_sfx(sess, "ui_close");
        }
        UiClickAction::CyclePartyCompanion(slot_idx) => {
            if let Ok(msg) = sess.world.cycle_party_companion_state(slot_idx) {
                sess.status_flash = Some((msg, 1.8));
                play_ui_sfx(sess, "ui_select");
            }
        }
        UiClickAction::ActivateQuickSlot(slot) => {
            activate_quick_slot_with_hand(sess, slot, Some(EquipHand::Right));
        }
        UiClickAction::UseConsumable(item_id) => {
            match sess.use_consumable_on_player(&item_id) {
                Ok(msg) | Err(msg) => sess.status_flash = Some((msg, 1.6)),
            }
        }
        UiClickAction::OpenCodex(codex_id) => {
            sess.tween_ui.active_codex_id = Some(codex_id);
            play_ui_sfx(sess, "ui_select");
        }
        UiClickAction::CloseCodex => {
            sess.tween_ui.active_codex_id = None;
            play_ui_sfx(sess, "ui_close");
        }
    }
    true
}

pub fn handle_menu_right_click(sess: &mut GameSession, cursor_pos: [f32; 2]) -> bool {
    if !sess.tween_ui.is_open() {
        return false;
    }
    let hit = sess
        .tween_ui
        .click_regions
        .iter()
        .rev()
        .find(|r| point_in(cursor_pos[0], cursor_pos[1], r))
        .map(|r| r.action.clone());
    match hit {
        Some(UiClickAction::ActivateQuickSlot(slot)) => {
            // Right-Click on QuickMenu slot = assign/toggle Left Hand (RMB off-hand)
            activate_quick_slot_with_hand(sess, slot, Some(EquipHand::Left));
        }
        Some(UiClickAction::BagGearRow(idx)) => {
            if sess.tween_ui.screen == MenuScreen::Bag
                || sess.tween_ui.screen == MenuScreen::QuickFavorites
            {
                // SkyUI Right-Click on item row = assign/toggle Left Hand (Right-Click offhand / shield)
                sess.tween_ui.selected_idx = idx;
                equip_or_toggle_gear_at(sess, idx, EquipHand::Left);
            }
        }
        _ => {}
    }
    true
}

pub fn activate_quick_slot(sess: &mut GameSession, slot: usize) {
    activate_quick_slot_with_hand(sess, slot, None);
}

pub fn activate_quick_slot_with_hand(
    sess: &mut GameSession,
    slot: usize,
    hand_override: Option<EquipHand>,
) {
    let Some(binding) = sess.tween_ui.quick_slots.get(slot).and_then(|b| b.clone()) else {
        sess.status_flash = Some((
            format!("Quick Slot [{}] is empty - bind items in Bag [B]", slot + 1),
            1.5,
        ));
        return;
    };
    sess.tween_ui.active_quick_slot = Some(slot);
    match binding {
        QuickBinding::SpellForcePulse { hand } => {
            let chosen = hand_override.unwrap_or(hand);
            let h = if chosen == EquipHand::Left {
                EquipHand::Left
            } else {
                EquipHand::Right
            };
            sess.tween_ui.quick_slots[slot] = Some(QuickBinding::SpellForcePulse { hand: h });
            let hl = if h == EquipHand::Left { "LH" } else { "RH" };
            let now_eq = sess.hands.toggle_spell_in_hand(h);
            sess.spawn_hand_pop(h, now_eq, 0.90);
            let verb = if now_eq { "Equipped" } else { "Unequipped" };
            sess.status_flash = Some((format!("{verb} Force Pulse [{hl}]"), 1.2));
        }
        QuickBinding::Weapon {
            ref_id,
            label,
            hand,
        } => {
            if let Some(w) = sess
                .inventory_weapons
                .iter()
                .find(|w| w.ref_id == ref_id)
                .cloned()
            {
                let chosen = hand_override.unwrap_or(hand);
                let h = if w.is_shield() {
                    EquipHand::Left
                } else if w.requires_two_hands() {
                    EquipHand::TwoHand
                } else if chosen == EquipHand::Left {
                    EquipHand::Left
                } else {
                    EquipHand::Right
                };
                sess.tween_ui.quick_slots[slot] = Some(QuickBinding::Weapon {
                    ref_id: ref_id.clone(),
                    label: label.clone(),
                    hand: h,
                });
                let hl = match h {
                    EquipHand::Left => "LH",
                    EquipHand::Right => "RH",
                    EquipHand::TwoHand => "2H",
                };
                let now_eq = sess.hands.toggle_weapon_in_hand(w, h);
                sess.spawn_hand_pop(h, now_eq, 0.90);
                let verb = if now_eq { "Equipped" } else { "Unequipped" };
                sess.status_flash = Some((format!("{verb} {label} [{hl}]"), 1.2));
            } else {
                sess.status_flash = Some((format!("{label} is not in Inventory"), 1.5));
            }
        }
        QuickBinding::Consumable { item_id, .. } => {
            match sess.use_consumable_on_player(&item_id) {
                Ok(msg) | Err(msg) => sess.status_flash = Some((msg, 1.6)),
            }
        }
    }
}

#[derive(Clone)]
struct GearEntry {
    label: String,
    subtitle: String,
    slot_tag: Option<&'static str>,
    equipped: bool,
    kind: GearKind,
}

#[derive(Clone)]
enum GearKind {
    SpellForcePulse,
    Weapon(EquippedWeapon),
    SilkWrap,
    Ammo(String, u32),
    Consumable(String, u32),
    CodexBook { item_id: String, codex_id: String },
}

fn hand_tag_for_spell(sess: &GameSession) -> Option<&'static str> {
    if sess.hands.sheathed {
        return None;
    }
    let in_l = matches!(sess.hands.left, Some(HandItem::SpellForcePulse));
    let in_r = matches!(sess.hands.right, Some(HandItem::SpellForcePulse));
    match (in_l, in_r) {
        (true, true) => Some("LH+RH"),
        (true, false) => Some("LH"),
        (false, true) => Some("RH"),
        (false, false) => None,
    }
}

fn hand_tag_for_weapon(sess: &GameSession, ref_id: &str) -> Option<&'static str> {
    if sess.hands.sheathed {
        return None;
    }
    if sess.hands.two_handed.as_ref().is_some_and(|w| w.ref_id == ref_id) {
        return Some("2H");
    }
    let in_l = matches!(&sess.hands.left, Some(HandItem::Weapon(w)) if w.ref_id == ref_id);
    let in_r = matches!(&sess.hands.right, Some(HandItem::Weapon(w)) if w.ref_id == ref_id);
    match (in_l, in_r) {
        (true, true) => Some("LH+RH"),
        (true, false) => Some("LH"),
        (false, true) => Some("RH"),
        (false, false) => None,
    }
}

fn collect_gear_entries(sess: &GameSession) -> Vec<GearEntry> {
    let mut list = Vec::new();
    if sess
        .known_spells
        .iter()
        .any(|s| s == crate::game_state::FORCE_PULSE_SPELL_ID)
    {
        let spell_tag = hand_tag_for_spell(sess);
        list.push(GearEntry {
            label: "Force Pulse".to_string(),
            subtitle: "Spell (1H) · 14 MP · Kinetic Shockwave".to_string(),
            slot_tag: spell_tag,
            equipped: spell_tag.is_some(),
            kind: GearKind::SpellForcePulse,
        });
    }
    for w in &sess.inventory_weapons {
        let hand_kind = if w.is_shield() {
            "LH Shield · RMB Block"
        } else if w.class == WeaponClass::Bow {
            "2H Bow · Hold LMB"
        } else if w.requires_two_hands() {
            "2H · LMB Atk / RMB Block"
        } else {
            "1H · LMB=RH / RMB=LH"
        };
        let w_tag = hand_tag_for_weapon(sess, &w.ref_id);
        list.push(GearEntry {
            label: weapon_display_name(&w.base_editor_id, &w.ref_id),
            subtitle: format!("{:.1} kg · {} ({hand_kind})", w.mass_kg, weapon_class_label(w.class)),
            slot_tag: w_tag,
            equipped: w_tag.is_some(),
            kind: GearKind::Weapon(w.clone()),
        });
    }
    if sess.picked_up_items.contains("silk_wrap_01") || sess.player_wearing_wrap {
        list.push(GearEntry {
            label: "Silk Sanctuary Wrap".to_string(),
            subtitle: "0.2 kg · Apparel · Drapes over body".to_string(),
            slot_tag: if sess.player_wearing_wrap {
                Some("WORN")
            } else {
                None
            },
            equipped: sess.player_wearing_wrap,
            kind: GearKind::SilkWrap,
        });
    }
    for (proj_id, count) in &sess.ammo_inventory {
        let label = if proj_id == "core:proj_wooden_arrow" {
            "Wooden Arrows".to_string()
        } else {
            proj_id.clone()
        };
        list.push(GearEntry {
            label: format!("{label} (x{count})"),
            subtitle: "Ammo · Used by Bow · 10% Sticky Recovery".to_string(),
            slot_tag: Some("AMMO"),
            equipped: false,
            kind: GearKind::Ammo(proj_id.clone(), *count),
        });
    }
    for (item_id, count) in &sess.consumable_inventory {
        if *count == 0 {
            continue;
        }
        let Some(asset) = sess.assets.consumables.get(item_id) else {
            continue;
        };
        let kind_label = match asset.spec.kind {
            oasis_core::records::ConsumableKind::Potion => "Potion · [F] Drink",
            oasis_core::records::ConsumableKind::SpellBook => "Spell Book · [F] Learn (Destroys)",
            oasis_core::records::ConsumableKind::Poison => "Poison · [F] Coat Weapon",
        };
        list.push(GearEntry {
            label: format!("{} (x{count})", asset.display_name),
            subtitle: kind_label.to_string(),
            slot_tag: Some("USE"),
            equipped: false,
            kind: GearKind::Consumable(item_id.clone(), *count),
        });
    }
    for ref_id in &sess.picked_up_items {
        let Some(ent) = sess.world.entities.iter().find(|e| e.ref_id == *ref_id) else {
            continue;
        };
        if sess.consumable_inventory.contains_key(&ent.base_editor_id) {
            continue;
        }
        if let Some(codex_id) = sess.assets.item_codex_ids.get(&ent.base_editor_id) {
            list.push(GearEntry {
                label: ent.display_name.clone(),
                subtitle: "Book · [F] Read Codex".to_string(),
                slot_tag: Some("READ"),
                equipped: false,
                kind: GearKind::CodexBook {
                    item_id: ent.base_editor_id.clone(),
                    codex_id: codex_id.clone(),
                },
            });
        }
    }
    list
}

fn selected_gear_quick_binding(sess: &GameSession) -> Option<QuickBinding> {
    let entries = collect_gear_entries(sess);
    let sel = entries.get(sess.tween_ui.selected_idx)?;
    match &sel.kind {
        GearKind::SpellForcePulse => {
            let h = if matches!(sess.hands.left, Some(HandItem::SpellForcePulse))
                && !matches!(sess.hands.right, Some(HandItem::SpellForcePulse))
            {
                EquipHand::Left
            } else {
                EquipHand::Right
            };
            Some(QuickBinding::SpellForcePulse { hand: h })
        }
        GearKind::Weapon(w) => {
            let h = if w.is_shield() {
                EquipHand::Left
            } else if w.requires_two_hands() {
                EquipHand::TwoHand
            } else if matches!(&sess.hands.left, Some(HandItem::Weapon(lw)) if lw.ref_id == w.ref_id)
            {
                EquipHand::Left
            } else {
                EquipHand::Right
            };
            Some(QuickBinding::Weapon {
                ref_id: w.ref_id.clone(),
                label: sel.label.clone(),
                hand: h,
            })
        }
        GearKind::SilkWrap => None,
        GearKind::Ammo(_, _) => None,
        GearKind::CodexBook { .. } => None,
        GearKind::Consumable(item_id, _) => {
            let label = sess
                .assets
                .consumables
                .get(item_id)
                .map(|a| a.display_name.clone())
                .unwrap_or_else(|| sel.label.clone());
            Some(QuickBinding::Consumable {
                item_id: item_id.clone(),
                label,
            })
        }
    }
}

fn equip_or_toggle_gear_at(sess: &mut GameSession, idx: usize, requested_hand: EquipHand) {
    let entries = collect_gear_entries(sess);
    let Some(entry) = entries.get(idx).cloned() else {
        return;
    };
    match entry.kind {
        GearKind::SpellForcePulse => {
            let h = if requested_hand == EquipHand::Left {
                EquipHand::Left
            } else {
                EquipHand::Right
            };
            let hl = if h == EquipHand::Left { "LH" } else { "RH" };
            let now_eq = sess.hands.toggle_spell_in_hand(h);
            sess.spawn_hand_pop(h, now_eq, 0.90);
            let verb = if now_eq { "Equipped" } else { "Unequipped" };
            sess.status_flash = Some((format!("{verb} Force Pulse [{hl}]"), 1.3));
        }
        GearKind::Weapon(w) => {
            let h = if w.is_shield() {
                EquipHand::Left
            } else if w.requires_two_hands() {
                EquipHand::TwoHand
            } else if requested_hand == EquipHand::Left {
                EquipHand::Left
            } else {
                EquipHand::Right
            };
            let hl = match h {
                EquipHand::Left => "LH",
                EquipHand::Right => "RH",
                EquipHand::TwoHand => "2H",
            };
            let now_eq = sess.hands.toggle_weapon_in_hand(w, h);
            sess.spawn_hand_pop(h, now_eq, 0.92);
            let verb = if now_eq { "Equipped" } else { "Unequipped" };
            sess.status_flash = Some((format!("{verb} {} [{hl}]", entry.label), 1.3));
        }
        GearKind::SilkWrap => {
            sess.player_wearing_wrap = !sess.player_wearing_wrap;
            sess.spawn_pop_burst(sess.last_player_heart_world, sess.player_wearing_wrap, 0.78);
            let verb = if sess.player_wearing_wrap {
                "Wore"
            } else {
                "Stored"
            };
            sess.status_flash = Some((format!("{verb} Silk Sanctuary Wrap"), 1.3));
        }
        GearKind::Ammo(_, _) => {
            sess.status_flash = Some(("Arrows are loosed automatically with a Bow".to_string(), 1.4));
        }
        GearKind::Consumable(item_id, _) => {
            match sess.use_consumable_on_player(&item_id) {
                Ok(msg) | Err(msg) => sess.status_flash = Some((msg, 1.6)),
            }
        }
        GearKind::CodexBook { codex_id, .. } => {
            sess.tween_ui.active_codex_id = Some(codex_id);
            play_ui_sfx(sess, "ui_select");
        }
    }
}

fn select_gear_with_f_key(sess: &mut GameSession, idx: usize) {
    let entries = collect_gear_entries(sess);
    let Some(entry) = entries.get(idx).cloned() else {
        return;
    };
    match entry.kind {
        GearKind::SpellForcePulse => {
            let (pop_hand, now_eq) = sess.hands.press_f_on_spell();
            sess.spawn_hand_pop(pop_hand, now_eq, 0.90);
            play_ui_sfx(sess, "equip");
            let tag = hand_tag_for_spell(sess).unwrap_or("Off");
            let msg = if now_eq {
                format!("Equipped Force Pulse [{tag}]")
            } else {
                "Unequipped Force Pulse".to_string()
            };
            sess.status_flash = Some((msg, 1.3));
        }
        GearKind::Weapon(w) => {
            let ref_id = w.ref_id.clone();
            let (pop_hand, now_eq) = sess.hands.press_f_on_weapon(w);
            sess.spawn_hand_pop(pop_hand, now_eq, 0.92);
            play_ui_sfx(sess, "equip");
            let tag = hand_tag_for_weapon(sess, &ref_id).unwrap_or("Off");
            let msg = if now_eq {
                format!("Equipped {} [{tag}]", entry.label)
            } else {
                format!("Unequipped {}", entry.label)
            };
            sess.status_flash = Some((msg, 1.3));
        }
        GearKind::SilkWrap => {
            sess.player_wearing_wrap = !sess.player_wearing_wrap;
            sess.spawn_pop_burst(sess.last_player_heart_world, sess.player_wearing_wrap, 0.78);
            play_ui_sfx(sess, "equip");
            let verb = if sess.player_wearing_wrap {
                "Wore"
            } else {
                "Stored"
            };
            sess.status_flash = Some((format!("{verb} Silk Sanctuary Wrap"), 1.3));
        }
        GearKind::Ammo(_, _) => {
            sess.status_flash = Some(("Arrows are loosed automatically with a Bow".to_string(), 1.4));
        }
        GearKind::Consumable(item_id, _) => {
            match sess.use_consumable_on_player(&item_id) {
                Ok(msg) | Err(msg) => sess.status_flash = Some((msg, 1.6)),
            }
        }
        GearKind::CodexBook { codex_id, .. } => {
            sess.tween_ui.active_codex_id = Some(codex_id);
            play_ui_sfx(sess, "ui_select");
        }
    }
}

fn drop_gear_at(sess: &mut GameSession, idx: usize) {
    let entries = collect_gear_entries(sess);
    let Some(entry) = entries.get(idx).cloned() else {
        return;
    };
    let p_pos = sess.current_player_pos();
    let fwd = sess.camera_forward();
    let drop_pos = [
        p_pos[0] + fwd[0] * 0.65,
        p_pos[1] + 0.95,
        p_pos[2] + fwd[2] * 0.65,
    ];
    let drop_rot =
        oasis_core::skeleton::quat_from_euler_xyz_deg([15.0, sess.camera.yaw.to_degrees(), 0.0]);

    match entry.kind {
        GearKind::SpellForcePulse => {
            sess.status_flash = Some(("Spells cannot be dropped".to_string(), 1.4));
        }
        GearKind::Weapon(w) => {
            let pop_hand = if sess.hands.two_handed.as_ref().is_some_and(|tw| tw.ref_id == w.ref_id)
            {
                Some(EquipHand::TwoHand)
            } else if matches!(&sess.hands.left, Some(HandItem::Weapon(lw)) if lw.ref_id == w.ref_id)
            {
                Some(EquipHand::Left)
            } else if matches!(&sess.hands.right, Some(HandItem::Weapon(rw)) if rw.ref_id == w.ref_id)
            {
                Some(EquipHand::Right)
            } else {
                None
            };
            sess.hands.remove_weapon_ref(&w.ref_id);
            sess.inventory_weapons.retain(|x| x.ref_id != w.ref_id);
            sess.picked_up_items.remove(&w.ref_id);
            sess.xpbd.drop_prop_at(
                &w.ref_id,
                drop_pos,
                drop_rot,
                [fwd[0] * 1.3, 0.45, fwd[2] * 1.3],
                [1.4, 0.4, -0.9],
            );
            if let Some(we) = sess.world.entities.iter_mut().find(|e| e.ref_id == w.ref_id) {
                we.position = drop_pos;
                we.rotation_quat = drop_rot;
            }
            if let Some(h) = pop_hand {
                sess.spawn_hand_pop(h, false, 0.92);
            } else {
                sess.spawn_pop_burst(drop_pos, false, 0.90);
            }
            sess.status_flash = Some((format!("Dropped {}", entry.label), 1.4));
            sess.tween_ui.selected_idx = 0;
        }
        GearKind::SilkWrap => {
            sess.player_wearing_wrap = false;
            sess.picked_up_items.remove("silk_wrap_01");
            sess.xpbd.drop_prop_at(
                "silk_wrap_01",
                drop_pos,
                drop_rot,
                [fwd[0] * 1.1, 0.35, fwd[2] * 1.1],
                [0.6, 0.2, 0.4],
            );
            if let Some(we) = sess
                .world
                .entities
                .iter_mut()
                .find(|e| e.ref_id == "silk_wrap_01")
            {
                we.position = drop_pos;
                we.rotation_quat = drop_rot;
            }
            sess.spawn_pop_burst(drop_pos, false, 0.85);
            sess.status_flash = Some(("Dropped Silk Sanctuary Wrap".to_string(), 1.4));
            sess.tween_ui.selected_idx = 0;
        }
        GearKind::Ammo(_, _) => {
            sess.status_flash = Some(("Ammo stacks cannot be dropped here".to_string(), 1.4));
        }
        GearKind::Consumable(_, _) => {
            sess.status_flash = Some(("Use [F] to consume or coat weapon".to_string(), 1.4));
        }
        GearKind::CodexBook { .. } => {
            sess.status_flash = Some(("Codex books stay in your journal".to_string(), 1.4));
        }
    }
}

fn draw_flat(
    verts: &mut Vec<HudVertex>,
    x: f32,
    y: f32,
    w: f32,
    h: f32,
    bg: [f32; 4],
    sw: f32,
    sh: f32,
) {
    push_quad(verts, x, y, w, h, [0.0, 0.0], [1.0, 1.0], bg, 4.0, 0.0, sw, sh);
}

fn draw_card(
    verts: &mut Vec<HudVertex>,
    x: f32,
    y: f32,
    w: f32,
    h: f32,
    bg: [f32; 4],
    sw: f32,
    sh: f32,
) {
    push_quad(verts, x, y, w, h, [0.0, 0.0], [1.0, 1.0], bg, 4.0, 6.0, sw, sh);
}

fn quick_binding_matches_target(a: &QuickBinding, b: &QuickBinding) -> bool {
    match (a, b) {
        (QuickBinding::SpellForcePulse { .. }, QuickBinding::SpellForcePulse { .. }) => true,
        (QuickBinding::Weapon { ref_id: r1, .. }, QuickBinding::Weapon { ref_id: r2, .. }) => r1 == r2,
        (QuickBinding::Consumable { item_id: i1, .. }, QuickBinding::Consumable { item_id: i2, .. }) => i1 == i2,
        _ => false,
    }
}

fn draw_status_pill(
    verts: &mut Vec<HudVertex>,
    x: f32,
    y: f32,
    w: f32,
    h: f32,
    label: &str,
    bg: [f32; 4],
    accent: [f32; 4],
    fg: [f32; 4],
    sw: f32,
    sh: f32,
) {
    draw_card(verts, x, y, w, h, bg, sw, sh);
    draw_flat(verts, x, y, w, 3.0, accent, sw, sh);
    let scale = 0.86f32;
    let tw = label.len() as f32 * 7.0 * scale;
    push_text(
        verts,
        label,
        x + ((w - tw) * 0.5).max(6.0),
        y + (h - 12.0) * 0.5,
        scale,
        fg,
        sw,
        sh,
    );
}

fn draw_quick_slot_indicators(
    verts: &mut Vec<HudVertex>,
    regions: &mut Vec<UiClickRegion>,
    x_base: f32,
    y: f32,
    current_binding: &QuickBinding,
    quick_slots: &[Option<QuickBinding>; 4],
    sw: f32,
    sh: f32,
) {
    push_text(
        verts,
        "QUICK SLOTS",
        x_base,
        y - 16.0,
        0.78,
        [0.64, 0.74, 0.90, 0.88],
        sw,
        sh,
    );
    for (s, slot_val) in quick_slots.iter().enumerate() {
        let sx = x_base + (s as f32) * 66.0;
        let is_bound_here = slot_val
            .as_ref()
            .is_some_and(|b| quick_binding_matches_target(b, current_binding));
        let has_other = !is_bound_here && slot_val.is_some();
        let (bg, accent, fg, lbl) = if is_bound_here {
            (
                [0.82, 0.58, 0.14, 0.98],
                [1.0, 0.94, 0.65, 1.0],
                [0.06, 0.08, 0.14, 1.0],
                format!("*[{}]", s + 1),
            )
        } else if has_other {
            (
                [0.20, 0.24, 0.42, 0.94],
                [0.42, 0.78, 0.96, 0.75],
                [0.86, 0.92, 1.0, 0.95],
                format!(".[{}]", s + 1),
            )
        } else {
            (
                [0.12, 0.14, 0.24, 0.90],
                [0.24, 0.28, 0.44, 0.60],
                [0.66, 0.72, 0.86, 0.88],
                format!("[{}]", s + 1),
            )
        };
        draw_card(verts, sx, y, 60.0, 34.0, bg, sw, sh);
        draw_flat(verts, sx, y, 60.0, 3.0, accent, sw, sh);
        let tw = lbl.len() as f32 * 7.0 * 0.92;
        push_text(
            verts,
            &lbl,
            sx + ((60.0 - tw) * 0.5).max(6.0),
            y + 11.0,
            0.92,
            fg,
            sw,
            sh,
        );
        regions.push(UiClickRegion {
            x: sx,
            y,
            w: 60.0,
            h: 34.0,
            action: UiClickAction::BindQuickSlot {
                slot: s,
                binding: current_binding.clone(),
            },
        });
    }
}

fn draw_btn(
    verts: &mut Vec<HudVertex>,
    regions: &mut Vec<UiClickRegion>,
    x: f32,
    y: f32,
    w: f32,
    h: f32,
    label: &str,
    bg: [f32; 4],
    fg: [f32; 4],
    action: UiClickAction,
    sw: f32,
    sh: f32,
) {
    draw_card(verts, x, y, w, h, bg, sw, sh);
    let tw = label.len() as f32 * 7.0 * 1.02;
    push_text(
        verts,
        label,
        x + (w - tw) * 0.5,
        y + (h - 10.0) * 0.5,
        1.02,
        fg,
        sw,
        sh,
    );
    regions.push(UiClickRegion { x, y, w, h, action });
}

fn draw_resource_bar(
    verts: &mut Vec<HudVertex>,
    x: f32,
    y: f32,
    w: f32,
    val: f32,
    max_val: f32,
    track_bg: [f32; 4],
    fill_col: [f32; 4],
    prefix: &str,
    sw: f32,
    sh: f32,
) {
    let frac = (val / max_val.max(1.0)).clamp(0.0, 1.0);
    draw_card(verts, x, y, w, 18.0, track_bg, sw, sh);
    if frac > 0.005 {
        draw_flat(
            verts,
            x + 3.0,
            y + 3.0,
            (w - 6.0) * frac,
            12.0,
            fill_col,
            sw,
            sh,
        );
    }
    push_text(
        verts,
        &format!("{prefix} {:.0}/{:.0}", val.ceil(), max_val),
        x + 8.0,
        y + 5.0,
        0.85,
        [1.0, 0.97, 0.99, 0.98],
        sw,
        sh,
    );
}

pub fn append_sandbox_hud(
    verts: &mut Vec<HudVertex>,
    sess: &mut GameSession,
    vp: &[f32; 16],
    width: u32,
    height: u32,
) {
    let sw = width as f32;
    let sh = height as f32;
    sess.tween_ui.click_regions.clear();

    // 1. Live world-space Monster HP / Dazed badges & Gameplay HUD (when dialogue & menus are closed)
    if !sess.camera.in_dialogue() && !sess.tween_ui.is_open() {
        // Subtle 3rd-person center combat/bow crosshair (distinct from floating [F] activator widget)
        if !sess.camera.first_person && sess.hands.has_anything_drawn() {
            let cx = sw * 0.5;
            let cy = sh * 0.5;
            let pull_01 = (sess.lmb_hold_s / 0.65).clamp(0.0, 1.0);
            let gap = 7.0 - 4.0 * pull_01;
            let tick = 5.0;
            let col = if pull_01 > 0.05 {
                [0.98, 0.94, 0.72, 0.90]
            } else {
                [0.92, 0.95, 1.0, 0.62]
            };
            push_quad(verts, cx - 2.0, cy - 2.0, 4.0, 4.0, [0.0, 0.0], [1.0, 1.0], col, 3.0, 0.0, sw, sh);
            draw_flat(verts, cx - gap - tick, cy - 0.75, tick, 1.5, col, sw, sh);
            draw_flat(verts, cx + gap, cy - 0.75, tick, 1.5, col, sw, sh);
            draw_flat(verts, cx - 0.75, cy - gap - tick, 1.5, tick, col, sw, sh);
            draw_flat(verts, cx - 0.75, cy + gap, 1.5, tick, col, sw, sh);
        }

        for ent in &sess.world.entities {
            if ent.kind != "Monster" {
                continue;
            }
            let Some(mr) = sess.world.monsters.get(&ent.ref_id) else {
                continue;
            };
            let world_pt = [
                ent.position[0],
                ent.position[1] + ent.dimensions_m[1] + 0.25,
                ent.position[2],
            ];
            let cx = vp[0] * world_pt[0] + vp[4] * world_pt[1] + vp[8] * world_pt[2] + vp[12];
            let cy = vp[1] * world_pt[0] + vp[5] * world_pt[1] + vp[9] * world_pt[2] + vp[13];
            let cw = vp[3] * world_pt[0] + vp[7] * world_pt[1] + vp[11] * world_pt[2] + vp[15];
            if cw <= 0.05 {
                continue;
            }
            let nx = cx / cw;
            let ny = cy / cw;
            if nx.abs() > 0.95 || ny.abs() > 0.92 {
                continue;
            }
            let sx = (nx * 0.5 + 0.5) * sw;
            let sy = (0.5 - ny * 0.5) * sh;
            let badge = if mr.is_companion {
                let mode_tag = match mr.companion_mode {
                    oasis_sim::CompanionMode::Follow => "Following",
                    oasis_sim::CompanionMode::Sandbox => "Sandbox",
                };
                let slot_info = sess
                    .world
                    .player_party
                    .iter()
                    .find(|s| s.summoned_ref_id.as_deref() == Some(ent.ref_id.as_str()));
                let mut meta = Vec::new();
                if let Some(tags) = slot_info.map(|s| &s.tags).filter(|t| !t.is_empty()) {
                    meta.push(tags.join("/"));
                }
                meta.push(mode_tag.to_string());
                if let Some(lv) = slot_info.and_then(|s| s.level) {
                    format!("{} Lv.{} [{}]", ent.display_name, lv, meta.join(" · "))
                } else {
                    format!("{} [{}]", ent.display_name, meta.join(" · "))
                }
            } else if mr.dazed_remaining_s > 0.0 {
                format!(
                    "{} (DAZED {}s)",
                    ent.display_name,
                    mr.dazed_remaining_s.ceil() as u32
                )
            } else {
                format!("{}  {:.0}/{:.0}", ent.display_name, mr.hp, mr.max_hp)
            };
            let bw = (badge.len() as f32 * 6.8 + 18.0).clamp(110.0, 290.0);
            let bg = if mr.is_companion {
                [0.24, 0.08, 0.18, 0.90]
            } else if mr.dazed_remaining_s > 0.0 {
                [0.24, 0.14, 0.04, 0.92]
            } else {
                [0.06, 0.14, 0.22, 0.86]
            };
            let fg = if mr.is_companion {
                [1.0, 0.72, 0.88, 0.98]
            } else if mr.dazed_remaining_s > 0.0 {
                [1.0, 0.82, 0.34, 0.98]
            } else {
                [0.54, 0.92, 1.0, 0.96]
            };
            draw_card(verts, sx - bw * 0.5, sy - 14.0, bw, 22.0, bg, sw, sh);
            push_text(verts, &badge, sx - bw * 0.5 + 9.0, sy - 8.0, 0.98, fg, sw, sh);
        }

        // Bottom-left MP/SP/HP bars; static quick-slot cards removed ([Q] overlay lists bindings)
        let qb_x = 20.0;
        let qb_y = sh - 52.0; // original bar anchor kept so the bars do not move
        append_resource_bars(verts, sess, qb_x, qb_y, sw, sh);
        return;
    }

    if !sess.tween_ui.is_open() {
        return;
    }

    // [Q] quick list floats above the always-drawn resource bars; no backdrop
    if sess.tween_ui.screen == MenuScreen::QuickFavorites {
        append_resource_bars(verts, sess, 20.0, sh - 52.0, sw, sh);
        render_quick_overlay(verts, sess, sw, sh);
        if let Some((msg, _)) = &sess.status_flash {
            let pw = (msg.len() as f32 * 7.0 * 1.02 + 24.0).min(sw - 40.0);
            draw_card(verts, 24.0, 62.0, pw, 26.0, [0.08, 0.14, 0.24, 0.95], sw, sh);
            push_text(verts, msg, 36.0, 69.0, 1.02, [0.98, 0.92, 0.64, 0.98], sw, sh);
        }
        return;
    }

    // Airy translucent slate-indigo backdrop so live 3D Sanctuary stays visible
    let backdrop_col = if sess.tween_ui.screen == MenuScreen::TweenHub {
        [0.04, 0.06, 0.14, 0.44]
    } else {
        [0.04, 0.08, 0.18, 0.56]
    };
    draw_flat(verts, 0.0, 0.0, sw, sh, backdrop_col, sw, sh);

    match sess.tween_ui.screen {
        MenuScreen::Closed => {}
        MenuScreen::TweenHub => render_tween_hub(verts, sess, sw, sh),
        MenuScreen::Bag => render_bag_screen(verts, sess, sw, sh),
        MenuScreen::WorldInfo => render_world_info_screen(verts, sess, sw, sh),
        MenuScreen::Social => render_social_screen(verts, sess, sw, sh),
        MenuScreen::WorldMap => render_world_screen(verts, sess, sw, sh),
        MenuScreen::QuickFavorites => {} // handled above, no backdrop
    }

    if let Some(codex_id) = sess.tween_ui.active_codex_id.clone() {
        render_codex_reader_overlay(verts, sess, &codex_id, sw, sh);
    }

    // Top-left feedback toast when menu is open
    if let Some((msg, _)) = &sess.status_flash {
        let pw = (msg.len() as f32 * 7.0 * 1.02 + 24.0).min(sw - 40.0);
        draw_card(verts, 24.0, 62.0, pw, 26.0, [0.08, 0.14, 0.24, 0.95], sw, sh);
        push_text(verts, msg, 36.0, 69.0, 1.02, [0.98, 0.92, 0.64, 0.98], sw, sh);
    }
}

fn render_violet_header_and_nav(
    verts: &mut Vec<HudVertex>,
    sess: &mut GameSession,
    title: &str,
    accent: [f32; 4],
    sw: f32,
    sh: f32,
) {
    // Top translucent Violet header bar
    draw_flat(verts, 0.0, 0.0, sw, 56.0, [0.04, 0.07, 0.15, 0.88], sw, sh);
    draw_flat(verts, 0.0, 54.0, sw, 2.0, [accent[0], accent[1], accent[2], 0.65], sw, sh);

    // Bold Violet top-left screen badge + title
    push_quad(
        verts,
        28.0,
        15.0,
        24.0,
        24.0,
        [0.0, 0.0],
        [1.0, 1.0],
        accent,
        3.0,
        1.0,
        sw,
        sh,
    );
    push_text(verts, title, 62.0, 19.0, 1.48, [0.98, 0.98, 1.0, 1.0], sw, sh);

    // Top-center category pills (NO Hub button — Hub is [C] key only!)
    let tabs = [
        (MenuScreen::Bag, "[B] Inventory"),
        (MenuScreen::WorldInfo, "[I] World Info"),
        (MenuScreen::Social, "[O] Social"),
        (MenuScreen::WorldMap, "[M] Map"),
    ];
    let total_w = 4.0 * 136.0 + 3.0 * 10.0;
    let start_x = ((sw - total_w) * 0.5).max(250.0);
    let mut regions = Vec::new();
    for (i, (scr, lbl)) in tabs.iter().enumerate() {
        let active = sess.tween_ui.screen == *scr;
        let bg = if active {
            [0.96, 0.94, 0.84, 0.98]
        } else {
            [0.09, 0.14, 0.25, 0.90]
        };
        let fg = if active {
            [0.08, 0.11, 0.22, 1.0]
        } else {
            [0.80, 0.85, 0.96, 0.92]
        };
        draw_btn(
            verts,
            &mut regions,
            start_x + (i as f32) * 146.0,
            11.0,
            136.0,
            34.0,
            lbl,
            bg,
            fg,
            UiClickAction::OpenScreen(*scr),
            sw,
            sh,
        );
    }
    draw_btn(
        verts,
        &mut regions,
        sw - 124.0,
        11.0,
        98.0,
        34.0,
        "[Esc] Back",
        [0.16, 0.10, 0.20, 0.92],
        [0.96, 0.84, 0.92, 0.96],
        UiClickAction::CloseMenu,
        sw,
        sh,
    );
    sess.tween_ui.click_regions.extend(regions);
}

fn render_violet_footer(verts: &mut Vec<HudVertex>, legend: &str, sw: f32, sh: f32) {
    let fy = sh - 36.0;
    draw_flat(verts, 0.0, fy, sw, 36.0, [0.03, 0.05, 0.11, 0.94], sw, sh);
    draw_flat(verts, 0.0, fy, sw, 1.5, [0.36, 0.48, 0.78, 0.45], sw, sh);
    let tw = legend.len() as f32 * 7.0 * 0.96;
    let tx = (sw - tw - 28.0).max(24.0);
    push_text(
        verts,
        legend,
        tx,
        fy + 12.0,
        0.96,
        [0.92, 0.94, 1.0, 0.96],
        sw,
        sh,
    );
}

fn render_tween_hub(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    let cx = sw * 0.5;
    let cy = sh * 0.5 - 10.0;

    let gear_count = collect_gear_entries(sess).len();
    let cell_name = sess.world.cell.display_name.clone();
    let plugin_count = sess.world.plugins.len();

    let social_label = sess
        .world
        .entities
        .iter()
        .find(|e| e.kind == "Actor" && e.ref_id != "visitor_01")
        .map(|e| e.display_name.clone())
        .unwrap_or_else(|| "Residents".to_string());
    let map_sub = format!("{} Layout", sess.world.cell.display_name);

    let cards = [
        (
            cx - 145.0,
            cy - 188.0,
            290.0,
            118.0,
            "[I] WORLD INFO",
            "Cell, Sim & Plugins",
            format!("{plugin_count} Plugins  |  Tick {}", sess.world.tick),
            [0.07, 0.16, 0.28, 0.94],
            [0.38, 0.84, 1.0, 0.98],
            MenuScreen::WorldInfo,
        ),
        (
            cx - 388.0,
            cy - 58.0,
            290.0,
            118.0,
            "[B] INVENTORY",
            "Gear, Spells & Items",
            format!("{gear_count} Items"),
            [0.14, 0.11, 0.28, 0.94],
            [0.86, 0.68, 1.0, 0.98],
            MenuScreen::Bag,
        ),
        (
            cx + 98.0,
            cy - 58.0,
            290.0,
            118.0,
            "[O] SOCIAL",
            "Party & Residents",
            social_label,
            [0.07, 0.20, 0.20, 0.94],
            [0.38, 0.94, 0.74, 0.98],
            MenuScreen::Social,
        ),
        (
            cx - 145.0,
            cy + 70.0,
            290.0,
            118.0,
            "[M] MAP",
            &map_sub,
            cell_name,
            [0.20, 0.14, 0.08, 0.94],
            [1.0, 0.82, 0.40, 0.98],
            MenuScreen::WorldMap,
        ),
    ];

    let [mx, my] = sess.input.cursor_pos;
    sess.tween_ui.hovered_hub_screen = None;
    let mut regions = Vec::new();
    for (x, y, w, h, title, sub, meta, bg, accent, scr) in cards {
        let hovered = mx >= x && mx <= x + w && my >= y && my <= y + h;
        if hovered {
            sess.tween_ui.hovered_hub_screen = Some(scr);
        }
        let active = hovered || sess.tween_ui.key_selected_hub_screen == Some(scr);
        let (dx, dy, dw, dh, card_bg) = if active {
            (
                x - 10.0,
                y - 10.0,
                w + 20.0,
                h + 20.0,
                [
                    (bg[0] + 0.07_f32).min(1.0),
                    (bg[1] + 0.07_f32).min(1.0),
                    (bg[2] + 0.09_f32).min(1.0),
                    0.98,
                ],
            )
        } else {
            (x, y, w, h, bg)
        };
        draw_card(verts, dx, dy, dw, dh, card_bg, sw, sh);
        if active {
            draw_flat(verts, dx, dy, dw, 4.0, accent, sw, sh);
        }
        draw_flat(
            verts,
            dx + 10.0,
            dy + 12.0,
            if active { 6.0 } else { 5.0 },
            dh - 24.0,
            accent,
            sw,
            sh,
        );
        push_text(verts, title, dx + 26.0, dy + 20.0, if active { 1.38 } else { 1.30 }, accent, sw, sh);
        push_text(verts, sub, dx + 26.0, dy + 50.0, 1.04, [0.96, 0.97, 1.0, 0.96], sw, sh);
        push_text(verts, &meta, dx + 26.0, dy + 80.0, 0.95, [0.76, 0.82, 0.94, 0.90], sw, sh);
        regions.push(UiClickRegion {
            x: dx,
            y: dy,
            w: dw,
            h: dh,
            action: UiClickAction::OpenScreen(scr),
        });
    }
    sess.tween_ui.click_regions.extend(regions);
    render_violet_footer(
        verts,
        "[Hover + Release C] or [Click] Open   [WASD / Arrows] Select   [Esc] Resume",
        sw,
        sh,
    );
}

fn render_bag_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "INVENTORY", [0.76, 0.56, 1.0, 0.98], sw, sh);

    let mut regions = Vec::new();
    let content_y = 78.0;
    let rw = (sw - 72.0).min(1040.0).max(480.0);
    let rx = (sw - rw) * 0.5;
    let rh = (sh - content_y - 52.0).max(360.0);

    let gear = collect_gear_entries(sess);
    if sess.tween_ui.selected_idx >= gear.len() && !gear.is_empty() {
        sess.tween_ui.selected_idx = 0;
    }
    let detail_h = 152.0;
    let list_y = content_y;
    let list_h = (rh - detail_h - 14.0).max(160.0);
    let max_rows = ((list_h / 46.0).floor() as usize).max(3).min(10);
    let start_row = if sess.tween_ui.selected_idx >= max_rows {
        sess.tween_ui.selected_idx + 1 - max_rows
    } else {
        0
    };

    for (vis_i, (i, g)) in gear.iter().enumerate().skip(start_row).take(max_rows).enumerate() {
        let ry = list_y + (vis_i as f32) * 46.0;
        let sel = i == sess.tween_ui.selected_idx;
        let row_bg = if sel {
            [0.96, 0.94, 0.84, 0.98]
        } else {
            [0.06, 0.12, 0.22, 0.84]
        };
        let name_fg = if sel {
            [0.07, 0.10, 0.19, 1.0]
        } else if g.equipped {
            [0.46, 0.96, 0.82, 0.98]
        } else {
            [0.96, 0.97, 1.0, 0.98]
        };
        let meta_fg = if sel {
            [0.24, 0.30, 0.44, 0.95]
        } else {
            [0.68, 0.76, 0.90, 0.88]
        };
        draw_card(verts, rx, ry, rw, 40.0, row_bg, sw, sh);
        if sel {
            draw_flat(
                verts,
                rx + 6.0,
                ry + 5.0,
                5.0,
                30.0,
                [0.96, 0.72, 0.14, 1.0],
                sw,
                sh,
            );
        }
        push_text(verts, &g.label, rx + 20.0, ry + 13.0, 1.08, name_fg, sw, sh);

        let sub_x = rx + (rw * 0.42).max(210.0);
        push_text(
            verts,
            &g.subtitle,
            sub_x,
            ry + 14.0,
            0.90,
            meta_fg,
            sw,
            sh,
        );

        if let Some(tag) = g.slot_tag {
            let badge_w = (tag.len() as f32 * 7.2 + 20.0).max(48.0);
            let bx = rx + rw - badge_w - 12.0;
            let b_col = match tag {
                "LH+RH" | "2H" => [0.52, 0.30, 0.86, 0.98],
                "LH" => [0.16, 0.56, 0.86, 0.98],
                "RH" => [0.16, 0.68, 0.52, 0.98],
                _ => [0.76, 0.52, 0.18, 0.98],
            };
            draw_card(verts, bx, ry + 7.0, badge_w, 26.0, b_col, sw, sh);
            push_text(
                verts,
                tag,
                bx + 10.0,
                ry + 14.0,
                0.94,
                [1.0, 1.0, 1.0, 1.0],
                sw,
                sh,
            );
        }

        regions.push(UiClickRegion {
            x: rx,
            y: ry,
            w: rw,
            h: 40.0,
            action: UiClickAction::BagGearRow(i),
        });
    }

    if let Some(sel) = gear.get(sess.tween_ui.selected_idx) {
        let dy = content_y + rh - detail_h;
        draw_card(
            verts,
            rx,
            dy,
            rw,
            detail_h,
            [0.05, 0.13, 0.23, 0.93],
            sw,
            sh,
        );
        draw_flat(
            verts,
            rx,
            dy,
            rw,
            3.0,
            [0.34, 0.82, 0.98, 0.88],
            sw,
            sh,
        );
        push_text(
            verts,
            &sel.label,
            rx + 20.0,
            dy + 16.0,
            1.28,
            [0.98, 0.96, 0.86, 1.0],
            sw,
            sh,
        );
        push_text(
            verts,
            &sel.subtitle,
            rx + 20.0,
            dy + 44.0,
            0.96,
            [0.74, 0.86, 0.98, 0.94],
            sw,
            sh,
        );

        let mut pill_x_right = rx + rw - 20.0;
        if sel.equipped {
            if let Some(tag) = sel.slot_tag {
                let lbl = if tag == "WORN" {
                    "WORN".to_string()
                } else {
                    format!("EQUIPPED: {tag}")
                };
                let pw = (lbl.len() as f32 * 7.0 * 0.86 + 22.0).max(96.0);
                pill_x_right -= pw;
                let (bg, acc) = if tag == "2H" || tag == "LH+RH" {
                    ([0.34, 0.22, 0.62, 0.96], [0.76, 0.56, 1.0, 1.0])
                } else {
                    ([0.14, 0.48, 0.36, 0.96], [0.36, 0.96, 0.72, 1.0])
                };
                draw_status_pill(
                    verts,
                    pill_x_right,
                    dy + 14.0,
                    pw,
                    26.0,
                    &lbl,
                    bg,
                    acc,
                    [0.96, 1.0, 0.98, 1.0],
                    sw,
                    sh,
                );
                pill_x_right -= 8.0;
            }
        }
        if let Some(qb) = selected_gear_quick_binding(sess) {
            let bound_slots: Vec<String> = sess
                .tween_ui
                .quick_slots
                .iter()
                .enumerate()
                .filter_map(|(s, v)| {
                    v.as_ref()
                        .filter(|b| quick_binding_matches_target(b, &qb))
                        .map(|_| format!("{}", s + 1))
                })
                .collect();
            if !bound_slots.is_empty() {
                let lbl = format!("SLOT [{}]", bound_slots.join(","));
                let pw = (lbl.len() as f32 * 7.0 * 0.86 + 22.0).max(86.0);
                pill_x_right -= pw;
                draw_status_pill(
                    verts,
                    pill_x_right,
                    dy + 14.0,
                    pw,
                    26.0,
                    &lbl,
                    [0.74, 0.50, 0.12, 0.96],
                    [1.0, 0.92, 0.56, 1.0],
                    [0.08, 0.08, 0.12, 1.0],
                    sw,
                    sh,
                );
            }
        }

        let note = match &sel.kind {
            GearKind::SpellForcePulse => {
                "L-Click Row: Equip RH  |  R-Click Row: Equip LH  |  Press [F] 2x: Equip Both Hands"
            }
            GearKind::Weapon(w) if w.is_shield() => {
                "Shields always equip to Left Hand (Hold Right-Click in combat to Block)"
            }
            GearKind::Weapon(w) if w.class == WeaponClass::Bow => {
                "Two-Handed Bow (Hold Left-Click to draw, release to loose arrow)"
            }
            GearKind::Weapon(w) if w.requires_two_hands() => {
                "Two-Handed Weapon (Left-Click: Directional Slash/Jab  |  Hold Right-Click: Block)"
            }
            GearKind::Weapon(_) => {
                "L-Click Row: Equip RH  |  R-Click Row: Equip LH  |  Press [F] 2x: Swap RH -> LH"
            }
            GearKind::SilkWrap => "Click or press [F] to wear or store apparel.",
            GearKind::Ammo(_, _) => "Ammo stack used automatically when firing a bow.",
            GearKind::Consumable(_, _) => "Press [F] or click Use to drink, learn, or coat weapon.",
            GearKind::CodexBook { .. } => "Press [F] or click Read Codex to open its entry.",
        };
        push_text(
            verts,
            note,
            rx + 20.0,
            dy + 68.0,
            0.90,
            [0.64, 0.92, 0.84, 0.92],
            sw,
            sh,
        );

        let btn_y = dy + 98.0;
        match &sel.kind {
            GearKind::SpellForcePulse => {
                let in_r = !sess.hands.sheathed && matches!(sess.hands.right, Some(HandItem::SpellForcePulse));
                let in_l = !sess.hands.sheathed && matches!(sess.hands.left, Some(HandItem::SpellForcePulse));
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    132.0,
                    34.0,
                    if in_r { "RH: Equipped" } else { "Equip RH (LMB)" },
                    if in_r { [0.20, 0.72, 0.54, 0.98] } else { [0.16, 0.42, 0.36, 0.92] },
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::EquipGearHand {
                        idx: sess.tween_ui.selected_idx,
                        hand: EquipHand::Right,
                    },
                    sw,
                    sh,
                );
                if in_r {
                    draw_flat(verts, rx + 20.0, btn_y, 132.0, 3.0, [0.55, 1.0, 0.84, 1.0], sw, sh);
                }
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 160.0,
                    btn_y,
                    132.0,
                    34.0,
                    if in_l { "LH: Equipped" } else { "Equip LH (RMB)" },
                    if in_l { [0.22, 0.58, 0.88, 0.98] } else { [0.14, 0.34, 0.56, 0.92] },
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::EquipGearHand {
                        idx: sess.tween_ui.selected_idx,
                        hand: EquipHand::Left,
                    },
                    sw,
                    sh,
                );
                if in_l {
                    draw_flat(verts, rx + 160.0, btn_y, 132.0, 3.0, [0.58, 0.88, 1.0, 1.0], sw, sh);
                }
            }
            GearKind::Weapon(w) if w.is_shield() => {
                let is_eq = hand_tag_for_weapon(sess, &w.ref_id).is_some();
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    164.0,
                    34.0,
                    if is_eq { "Shield [LH] On" } else { "Equip Shield [LH]" },
                    if is_eq { [0.22, 0.62, 0.90, 0.98] } else { [0.14, 0.36, 0.58, 0.92] },
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::EquipGearHand {
                        idx: sess.tween_ui.selected_idx,
                        hand: EquipHand::Left,
                    },
                    sw,
                    sh,
                );
                if is_eq {
                    draw_flat(verts, rx + 20.0, btn_y, 164.0, 3.0, [0.58, 0.88, 1.0, 1.0], sw, sh);
                }
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 194.0,
                    btn_y,
                    116.0,
                    34.0,
                    "[X] Drop",
                    [0.42, 0.16, 0.22, 0.94],
                    [1.0, 0.90, 0.92, 0.98],
                    UiClickAction::DropGear(sess.tween_ui.selected_idx),
                    sw,
                    sh,
                );
            }
            GearKind::Weapon(w) if w.requires_two_hands() => {
                let is_eq = hand_tag_for_weapon(sess, &w.ref_id).is_some();
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    148.0,
                    34.0,
                    if is_eq { "Equipped [2H]" } else { "Equip [2H]" },
                    if is_eq { [0.52, 0.34, 0.88, 0.98] } else { [0.32, 0.22, 0.58, 0.92] },
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::EquipGearHand {
                        idx: sess.tween_ui.selected_idx,
                        hand: EquipHand::TwoHand,
                    },
                    sw,
                    sh,
                );
                if is_eq {
                    draw_flat(verts, rx + 20.0, btn_y, 148.0, 3.0, [0.80, 0.64, 1.0, 1.0], sw, sh);
                }
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 178.0,
                    btn_y,
                    116.0,
                    34.0,
                    "[X] Drop",
                    [0.42, 0.16, 0.22, 0.94],
                    [1.0, 0.90, 0.92, 0.98],
                    UiClickAction::DropGear(sess.tween_ui.selected_idx),
                    sw,
                    sh,
                );
            }
            GearKind::Weapon(w) => {
                let tag = hand_tag_for_weapon(sess, &w.ref_id);
                let in_r = matches!(tag, Some("RH" | "LH+RH"));
                let in_l = matches!(tag, Some("LH" | "LH+RH"));
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    128.0,
                    34.0,
                    if in_r { "RH: Equipped" } else { "Equip RH (LMB)" },
                    if in_r { [0.20, 0.72, 0.54, 0.98] } else { [0.16, 0.42, 0.36, 0.92] },
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::EquipGearHand {
                        idx: sess.tween_ui.selected_idx,
                        hand: EquipHand::Right,
                    },
                    sw,
                    sh,
                );
                if in_r {
                    draw_flat(verts, rx + 20.0, btn_y, 128.0, 3.0, [0.55, 1.0, 0.84, 1.0], sw, sh);
                }
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 156.0,
                    btn_y,
                    128.0,
                    34.0,
                    if in_l { "LH: Equipped" } else { "Equip LH (RMB)" },
                    if in_l { [0.22, 0.58, 0.88, 0.98] } else { [0.14, 0.34, 0.56, 0.92] },
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::EquipGearHand {
                        idx: sess.tween_ui.selected_idx,
                        hand: EquipHand::Left,
                    },
                    sw,
                    sh,
                );
                if in_l {
                    draw_flat(verts, rx + 156.0, btn_y, 128.0, 3.0, [0.58, 0.88, 1.0, 1.0], sw, sh);
                }
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 292.0,
                    btn_y,
                    108.0,
                    34.0,
                    "[X] Drop",
                    [0.42, 0.16, 0.22, 0.94],
                    [1.0, 0.90, 0.92, 0.98],
                    UiClickAction::DropGear(sess.tween_ui.selected_idx),
                    sw,
                    sh,
                );
            }
            GearKind::SilkWrap => {
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    150.0,
                    34.0,
                    if sess.player_wearing_wrap {
                        "Store Wrap"
                    } else {
                        "Wear Wrap"
                    },
                    [0.22, 0.46, 0.74, 0.95],
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::ToggleWearable,
                    sw,
                    sh,
                );
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 180.0,
                    btn_y,
                    116.0,
                    34.0,
                    "[X] Drop",
                    [0.42, 0.16, 0.22, 0.94],
                    [1.0, 0.90, 0.92, 0.98],
                    UiClickAction::DropGear(sess.tween_ui.selected_idx),
                    sw,
                    sh,
                );
            }
            GearKind::Ammo(_, _) => {}
            GearKind::Consumable(item_id, _) => {
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    150.0,
                    34.0,
                    "[F] Use / Apply",
                    [0.22, 0.54, 0.42, 0.95],
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::UseConsumable(item_id.clone()),
                    sw,
                    sh,
                );
                if let Some(codex_id) = sess.assets.item_codex_ids.get(item_id) {
                    draw_btn(
                        verts,
                        &mut regions,
                        rx + 182.0,
                        btn_y,
                        140.0,
                        34.0,
                        "Read Codex",
                        [0.26, 0.34, 0.62, 0.95],
                        [1.0, 1.0, 1.0, 0.98],
                        UiClickAction::OpenCodex(codex_id.clone()),
                        sw,
                        sh,
                    );
                }
            }
            GearKind::CodexBook { codex_id, .. } => {
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 20.0,
                    btn_y,
                    156.0,
                    34.0,
                    "[F] Read Codex",
                    [0.26, 0.34, 0.62, 0.95],
                    [1.0, 1.0, 1.0, 0.98],
                    UiClickAction::OpenCodex(codex_id.clone()),
                    sw,
                    sh,
                );
            }
        }

        if let Some(qb) = selected_gear_quick_binding(sess) {
            let qx_base = rx + rw - 284.0;
            if qx_base > rx + 412.0 {
                draw_quick_slot_indicators(
                    verts,
                    &mut regions,
                    qx_base,
                    btn_y,
                    &qb,
                    &sess.tween_ui.quick_slots,
                    sw,
                    sh,
                );
            }
        }
    }

    render_violet_footer(
        verts,
        "[Up/Down] Scroll   [L-Click] Select / Equip RH   [R-Click] Equip LH   [F] Use / Equip   [1-4] Quick Slot   [X] Drop   [Esc] Back",
        sw,
        sh,
    );
    sess.tween_ui.click_regions.extend(regions);
}

fn render_world_info_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "WORLD INFO", [0.36, 0.84, 1.0, 0.98], sw, sh);

    let pw = (sw - 72.0).min(1040.0).max(480.0);
    let px = (sw - pw) * 0.5;
    let py = 78.0;
    let ph = (sh - py - 54.0).max(360.0);
    let gap = 18.0;
    let col_w = (pw - gap) * 0.5;

    // Left panel: Cell & Simulation diagnostics
    draw_card(verts, px, py, col_w, ph, [0.05, 0.11, 0.21, 0.90], sw, sh);
    draw_flat(verts, px, py, col_w, 3.0, [0.36, 0.84, 1.0, 0.95], sw, sh);
    push_text(
        verts,
        "CELL & SIMULATION",
        px + 22.0,
        py + 22.0,
        1.16,
        [0.46, 0.90, 1.0, 0.98],
        sw,
        sh,
    );

    let cell = &sess.world.cell;
    let space_kind = if cell.interior { "Interior" } else { "Exterior" };
    let actors = sess.world.entities.iter().filter(|e| e.kind == "Actor").count();
    let creatures = sess.world.monsters.len();
    let left_rows = [
        format!("Cell: {}", cell.display_name),
        format!("Editor ID: {}", cell.cell_editor_id),
        format!("Space: {space_kind}"),
        format!(
            "Bounds: {:.1}m x {:.1}m x {:.1}m",
            cell.bounds_m[0], cell.bounds_m[1], cell.bounds_m[2]
        ),
        format!(
            "Ambient Temp: {:.1} C ({:.1} K)",
            cell.ambient_temp_k - 273.15,
            cell.ambient_temp_k
        ),
        format!("Simulation Tick: {}", sess.world.tick),
        format!(
            "Entities: {}  (Actors: {}, Creatures: {})",
            sess.world.entities.len(),
            actors,
            creatures
        ),
        format!("Loaded Plugins: {}", sess.world.plugins.len()),
        format!("Elements: {}", sess.world.elements.len()),
    ];
    for (i, line) in left_rows.iter().enumerate() {
        push_text(
            verts,
            line,
            px + 22.0,
            py + 58.0 + (i as f32) * 30.0,
            0.96,
            [0.88, 0.93, 1.0, 0.95],
            sw,
            sh,
        );
    }

    // Right panel: Visitor & Open Sandbox overview
    let rx = px + col_w + gap;
    draw_card(verts, rx, py, col_w, ph, [0.05, 0.11, 0.21, 0.90], sw, sh);
    draw_flat(verts, rx, py, col_w, 3.0, [0.76, 0.56, 1.0, 0.95], sw, sh);
    push_text(
        verts,
        "VISITOR & SANDBOX",
        rx + 22.0,
        py + 22.0,
        1.16,
        [0.86, 0.72, 1.0, 0.98],
        sw,
        sh,
    );

    let p = sess.current_player_pos();
    let spells = if sess.known_spells.is_empty() {
        "None".to_string()
    } else {
        sess.known_spells.join(", ")
    };
    let consumable_stacks: u32 = sess.consumable_inventory.values().copied().sum();
    let party_line = if let Some(slot1) = sess.world.player_party.first() {
        let lv = slot1.level.map(|l| format!(" Lv.{l}")).unwrap_or_default();
        let meta: Vec<String> = slot1
            .tags
            .iter()
            .cloned()
            .chain(slot1.traits.iter().cloned())
            .collect();
        if meta.is_empty() {
            format!("Party [{}]: {}{}", slot1.slot, slot1.display_name, lv)
        } else {
            format!(
                "Party [{}]: {}{} ({})",
                slot1.slot,
                slot1.display_name,
                lv,
                meta.join(", ")
            )
        }
    } else {
        "Sandbox Core: Open Sanctuary Testbed".to_string()
    };
    let party_detail = if let Some(slot1) = sess.world.player_party.first() {
        let mut parts = Vec::new();
        if !slot1.stats.is_empty() {
            let stats_str = slot1
                .stats
                .iter()
                .map(|(k, v)| format!("{k} {v}"))
                .collect::<Vec<_>>()
                .join(" ");
            parts.push(stats_str);
        }
        if !slot1.actions.is_empty() {
            parts.push(format!("Actions: {}", slot1.actions.len()));
        }
        if parts.is_empty() {
            format!("HP {:.0}/{:.0}", slot1.hp, slot1.max_hp)
        } else {
            parts.join(" | ")
        }
    } else {
        "Add cells, creatures & mechanics via plugins.".to_string()
    };
    let right_rows = [
        format!(
            "Health: {:.0} / {:.0}",
            sess.world.player_hp, sess.world.player_max_hp
        ),
        format!(
            "Stamina: {:.0} / {:.0}",
            sess.world.player_sp, sess.world.player_max_sp
        ),
        format!(
            "Magicka: {:.0} / {:.0}",
            sess.world.player_mp, sess.world.player_max_mp
        ),
        format!("Position: ({:.2}, {:.2}, {:.2})", p[0], p[1], p[2]),
        format!("Weapons Carried: {}", sess.inventory_weapons.len()),
        format!("Consumables Carried: {consumable_stacks}"),
        format!("Known Spells: {spells}"),
        party_line,
        party_detail,
    ];
    for (i, line) in right_rows.iter().enumerate() {
        push_text(
            verts,
            line,
            rx + 22.0,
            py + 58.0 + (i as f32) * 30.0,
            0.96,
            if i >= 7 {
                [0.64, 0.92, 0.84, 0.92]
            } else {
                [0.88, 0.93, 1.0, 0.95]
            },
            sw,
            sh,
        );
    }

    render_violet_footer(verts, "[B/I/O/M] Switch Menu   [Esc] Back", sw, sh);
}

fn render_social_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "SOCIAL", [0.36, 0.94, 0.74, 0.98], sw, sh);

    let mut regions = Vec::new();
    let content_y = 78.0;
    let rw = (sw - 72.0).min(1040.0).max(480.0);
    let rx = (sw - rw) * 0.5;
    let rh = (sh - content_y - 52.0).max(360.0);

    draw_card(verts, rx, content_y, rw, rh, [0.05, 0.12, 0.22, 0.90], sw, sh);
    draw_flat(verts, rx, content_y, rw, 3.0, [0.36, 0.94, 0.74, 0.95], sw, sh);

    push_text(
        verts,
        "RESIDENTS",
        rx + 24.0,
        content_y + 24.0,
        1.12,
        [0.46, 0.96, 0.80, 0.98],
        sw,
        sh,
    );
    let residents: Vec<(String, String, String)> = sess
        .world
        .entities
        .iter()
        .filter(|e| e.kind == "Actor" && e.ref_id != "visitor_01")
        .map(|e| (e.ref_id.clone(), e.display_name.clone(), e.posture.clone()))
        .collect();
    let mut card_y = content_y + 54.0;
    for (rid, disp, posture) in residents.iter().take(2) {
        draw_card(
            verts,
            rx + 24.0,
            card_y,
            rw - 48.0,
            94.0,
            [0.08, 0.16, 0.28, 0.94],
            sw,
            sh,
        );
        push_text(
            verts,
            disp,
            rx + 42.0,
            card_y + 18.0,
            1.26,
            [0.98, 0.94, 0.84, 1.0],
            sw,
            sh,
        );
        push_text(
            verts,
            friendly_activity(posture),
            rx + 42.0,
            card_y + 48.0,
            0.96,
            [0.82, 0.88, 0.98, 0.94],
            sw,
            sh,
        );
        let call_lbl = format!("[F] Call {disp}");
        let btn_w = (call_lbl.len() as f32 * 7.2 + 28.0).clamp(160.0, 260.0);
        draw_btn(
            verts,
            &mut regions,
            rx + rw - btn_w - 44.0,
            card_y + 28.0,
            btn_w,
            38.0,
            &call_lbl,
            [0.96, 0.94, 0.84, 0.98],
            [0.08, 0.11, 0.20, 1.0],
            UiClickAction::BeckonActor(rid.clone()),
            sw,
            sh,
        );
        card_y += 104.0;
    }

    let party_y = card_y.max(content_y + 168.0) + 12.0;
    push_text(
        verts,
        "PARTY COMPANIONS",
        rx + 24.0,
        party_y,
        1.08,
        [1.0, 0.68, 0.86, 0.98],
        sw,
        sh,
    );
    if let Some(slot1) = sess.world.player_party.first().cloned() {
        let py = party_y + 26.0;
        draw_card(
            verts,
            rx + 24.0,
            py,
            rw - 48.0,
            124.0,
            [0.14, 0.08, 0.18, 0.94],
            sw,
            sh,
        );
        let state_lbl = if slot1.summoned_ref_id.is_none() {
            "In Party (Recalled)"
        } else {
            match slot1.companion_mode {
                oasis_sim::CompanionMode::Follow => "Out · Following",
                oasis_sim::CompanionMode::Sandbox => "Out · Sandbox",
            }
        };
        let lv = slot1.level.map(|l| format!("   Lv.{l}")).unwrap_or_default();
        let tags_lbl = if slot1.tags.is_empty() {
            String::new()
        } else {
            format!("   [{}]", slot1.tags.join("/"))
        };
        let traits_lbl = if slot1.traits.is_empty() {
            String::new()
        } else {
            format!("   {}", slot1.traits.join(", "))
        };
        push_text(
            verts,
            &format!("[{}] {}{}{}{}", slot1.slot, slot1.display_name, lv, tags_lbl, traits_lbl),
            rx + 42.0,
            py + 16.0,
            1.14,
            [1.0, 0.84, 0.94, 1.0],
            sw,
            sh,
        );
        let stats_lbl = if slot1.stats.is_empty() {
            format!("HP: {:.0}/{:.0}", slot1.hp, slot1.max_hp)
        } else {
            slot1
                .stats
                .iter()
                .map(|(k, v)| format!("{k} {v}"))
                .collect::<Vec<_>>()
                .join("  ")
        };
        push_text(
            verts,
            &stats_lbl,
            rx + 42.0,
            py + 46.0,
            0.90,
            [0.88, 0.92, 0.98, 0.94],
            sw,
            sh,
        );
        let actions_lbl = if slot1.actions.is_empty() {
            format!("Status: {state_lbl}")
        } else {
            format!("Actions: {}   |   Status: {state_lbl}", slot1.actions.join(", "))
        };
        push_text(
            verts,
            &actions_lbl,
            rx + 42.0,
            py + 74.0,
            0.90,
            [0.74, 0.92, 0.88, 0.94],
            sw,
            sh,
        );
        let mode_btn = if slot1.summoned_ref_id.is_none() {
            format!("[P] Summon {}", slot1.display_name)
        } else if slot1.companion_mode == oasis_sim::CompanionMode::Follow {
            "[P] Sandbox Mode".to_string()
        } else {
            format!("[P] Recall {}", slot1.display_name)
        };
        draw_btn(
            verts,
            &mut regions,
            rx + rw - 230.0,
            py + 66.0,
            186.0,
            38.0,
            &mode_btn,
            [0.98, 0.72, 0.88, 0.98],
            [0.10, 0.06, 0.14, 1.0],
            UiClickAction::CyclePartyCompanion(0),
            sw,
            sh,
        );
    } else {
        push_text(
            verts,
            "No other visitors in The Sanctuary right now.",
            rx + 24.0,
            party_y + 30.0,
            0.98,
            [0.76, 0.82, 0.94, 0.90],
            sw,
            sh,
        );
    }

    sess.tween_ui.click_regions.extend(regions);
    let footer_hint = if !sess.world.player_party.is_empty() {
        "[P] Cycle Companion   [F] Call Resident   [B/I/O/M] Switch Menu   [Esc] Back"
    } else {
        "[F] Call Sebile Over   [B/I/O/M] Switch Menu   [Esc] Back"
    };
    render_violet_footer(verts, footer_hint, sw, sh);
}

fn render_world_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "MAP", [1.0, 0.82, 0.40, 0.98], sw, sh);

    let px = (sw - 960.0).max(40.0) * 0.5;
    let py = 78.0;
    let pw = (sw - px * 2.0).min(960.0);
    let ph = (sh - py - 54.0).max(360.0);
    draw_card(verts, px, py, pw, ph, [0.05, 0.11, 0.21, 0.90], sw, sh);

    let map_size = (ph - 52.0).min(360.0);
    let mx = px + 26.0;
    let my = py + 26.0;
    draw_card(verts, mx, my, map_size, map_size, [0.06, 0.09, 0.16, 0.96], sw, sh);

    let active_map = sess
        .assets
        .world_maps
        .iter()
        .find(|m| m.cell_id.as_deref() == Some(sess.world.cell.cell_editor_id.as_str()))
        .or_else(|| sess.assets.world_maps.iter().find(|m| m.cell_id.is_none()))
        .or_else(|| sess.assets.world_maps.first())
        .cloned();

    let half_b = (sess.world.cell.bounds_m[0] * 0.5).max(7.0);
    let bounds = active_map.as_ref().and_then(|m| m.bounds_world_m);
    let to_map = |wx: f32, wz: f32| -> (f32, f32) {
        let (u, v) = if let Some([min_x, min_z, max_x, max_z]) = bounds {
            let span_x = (max_x - min_x).abs().max(0.001);
            let span_z = (max_z - min_z).abs().max(0.001);
            (
                ((wx - min_x) / span_x).clamp(0.04, 0.96),
                ((wz - min_z) / span_z).clamp(0.04, 0.96),
            )
        } else {
            (
                (wx / (half_b * 2.0) + 0.5).clamp(0.04, 0.96),
                (wz / (half_b * 2.0) + 0.5).clamp(0.04, 0.96),
            )
        };
        (mx + u * map_size, my + v * map_size)
    };

    if let Some(wp) = &sess.world.cell.water_pool {
        let (x0, y0) = to_map(wp.center[0] - wp.size[0] * 0.5, wp.center[2] - wp.size[2] * 0.5);
        let (x1, y1) = to_map(wp.center[0] + wp.size[0] * 0.5, wp.center[2] + wp.size[2] * 0.5);
        draw_flat(
            verts,
            x0,
            y0,
            (x1 - x0).max(8.0),
            (y1 - y0).max(8.0),
            [0.14, 0.46, 0.70, 0.78],
            sw,
            sh,
        );
    }

    for ent in &sess.world.entities {
        let (ex, ey) = to_map(ent.position[0], ent.position[2]);
        if ent.ref_id == "visitor_01" {
            draw_flat(verts, ex - 5.0, ey - 5.0, 10.0, 10.0, [0.98, 0.98, 1.0, 0.98], sw, sh);
        } else if ent.ref_id == "sebile_01" {
            draw_flat(verts, ex - 5.0, ey - 5.0, 10.0, 10.0, [0.76, 0.42, 0.98, 0.98], sw, sh);
        } else if ent.ref_id == "door_interior_castle" {
            draw_flat(verts, ex - 18.0, ey - 4.0, 36.0, 8.0, [0.98, 0.72, 0.24, 0.98], sw, sh);
        } else if ent.base_editor_id == "sanctuary:object_ember_brazier" {
            draw_flat(verts, ex - 4.0, ey - 4.0, 8.0, 8.0, [0.98, 0.48, 0.16, 0.95], sw, sh);
        } else if ent.kind == "Monster" {
            draw_flat(verts, ex - 4.5, ey - 4.5, 9.0, 9.0, [0.32, 0.88, 0.96, 0.98], sw, sh);
        }
    }

    let mut regions = Vec::new();
    let mut public_pins = Vec::new();
    if let Some(map_asset) = &active_map {
        for pin in &map_asset.pins {
            if pin.visibility.iter().any(|v| v == "gm_only") {
                continue;
            }
            let (px_pin, py_pin) = if let Some([wx, _, wz]) = pin.world_pos_m {
                to_map(wx, wz)
            } else {
                (
                    mx + pin.pos_norm[0].clamp(0.04, 0.96) * map_size,
                    my + pin.pos_norm[1].clamp(0.04, 0.96) * map_size,
                )
            };
            let has_target = pin.target_id.is_some();
            let pin_col = if has_target {
                [0.98, 0.86, 0.36, 0.98]
            } else {
                [0.64, 0.86, 0.98, 0.94]
            };
            draw_flat(verts, px_pin - 6.0, py_pin - 6.0, 12.0, 12.0, pin_col, sw, sh);
            push_text(
                verts,
                &pin.label,
                (px_pin + 8.0).min(mx + map_size - 60.0),
                py_pin - 5.0,
                0.76,
                [0.98, 0.95, 0.84, 0.96],
                sw,
                sh,
            );
            if let Some(tid) = &pin.target_id {
                regions.push(UiClickRegion {
                    x: px_pin - 10.0,
                    y: py_pin - 10.0,
                    w: 20.0,
                    h: 20.0,
                    action: UiClickAction::OpenCodex(tid.clone()),
                });
            }
            public_pins.push(pin.clone());
        }
    }

    let rx = mx + map_size + 32.0;
    let rw = pw - map_size - 76.0;
    draw_card(verts, rx, py + 26.0, rw, ph - 52.0, [0.07, 0.13, 0.24, 0.92], sw, sh);
    let map_title = active_map
        .as_ref()
        .and_then(|m| m.display_name.clone())
        .unwrap_or_else(|| "THE SANCTUARY".to_string());
    push_text(
        verts,
        &map_title,
        rx + 22.0,
        py + 48.0,
        1.26,
        [0.98, 0.94, 0.84, 1.0],
        sw,
        sh,
    );
    push_text(
        verts,
        &format!("Chamber Warmth: {:.0} C", sess.world.cell.ambient_temp_k - 273.15),
        rx + 22.0,
        py + 80.0,
        0.98,
        [0.78, 0.86, 0.98, 0.94],
        sw,
        sh,
    );

    let legend = [
        ([0.98, 0.98, 1.0, 0.98], "You"),
        ([0.76, 0.42, 0.98, 0.98], "Sebile"),
        ([0.32, 0.88, 0.96, 0.98], "Pool Slime"),
        ([0.98, 0.72, 0.24, 0.98], "Sealed Gate to the Interior Castle"),
        ([0.98, 0.48, 0.16, 0.95], "Ember Braziers"),
    ];
    let mut ly = py + 120.0;
    for (col, label) in legend {
        draw_flat(verts, rx + 22.0, ly + 1.0, 12.0, 12.0, col, sw, sh);
        push_text(
            verts,
            label,
            rx + 44.0,
            ly + 1.0,
            0.94,
            [0.88, 0.92, 0.98, 0.95],
            sw,
            sh,
        );
        ly += 25.0;
    }

    if !public_pins.is_empty() {
        ly += 8.0;
        push_text(
            verts,
            "ATLAS PINS (CLICK TO READ)",
            rx + 22.0,
            ly,
            0.84,
            [0.98, 0.86, 0.42, 0.96],
            sw,
            sh,
        );
        ly += 22.0;
        for pin in public_pins.into_iter().take(5) {
            if ly + 26.0 > py + ph - 36.0 {
                break;
            }
            if let Some(tid) = pin.target_id {
                draw_btn(
                    verts,
                    &mut regions,
                    rx + 22.0,
                    ly,
                    (rw - 44.0).max(120.0),
                    24.0,
                    &pin.label,
                    [0.14, 0.22, 0.38, 0.94],
                    [0.98, 0.94, 0.78, 0.98],
                    UiClickAction::OpenCodex(tid),
                    sw,
                    sh,
                );
            } else {
                push_text(
                    verts,
                    &pin.label,
                    rx + 26.0,
                    ly + 4.0,
                    0.88,
                    [0.80, 0.88, 0.96, 0.92],
                    sw,
                    sh,
                );
            }
            ly += 28.0;
        }
    }

    sess.tween_ui.click_regions.extend(regions);
    render_violet_footer(verts, "[Click Pin] Open Codex   [B/I/O/M] Switch Menu   [Esc] Back", sw, sh);
}

fn render_codex_reader_overlay(
    verts: &mut Vec<HudVertex>,
    sess: &mut GameSession,
    codex_id: &str,
    sw: f32,
    sh: f32,
) {
    draw_flat(verts, 0.0, 0.0, sw, sh, [0.02, 0.04, 0.10, 0.72], sw, sh);
    let cw = (sw - 120.0).clamp(420.0, 760.0);
    let ch = (sh - 120.0).clamp(300.0, 540.0);
    let cx = (sw - cw) * 0.5;
    let cy = (sh - ch) * 0.5;
    draw_card(verts, cx, cy, cw, ch, [0.06, 0.11, 0.22, 0.98], sw, sh);

    let mut regions = Vec::new();
    draw_btn(
        verts,
        &mut regions,
        cx + cw - 96.0,
        cy + 16.0,
        80.0,
        28.0,
        "[Esc] Close",
        [0.42, 0.18, 0.26, 0.95],
        [1.0, 0.92, 0.94, 0.98],
        UiClickAction::CloseCodex,
        sw,
        sh,
    );

    if let Some(article) = sess.assets.codex_articles.get(codex_id) {
        push_text(
            verts,
            &article.display_name,
            cx + 24.0,
            cy + 20.0,
            1.24,
            [0.98, 0.90, 0.54, 1.0],
            sw,
            sh,
        );
        let mut ty = cy + 54.0;
        if let Some(summary) = &article.summary {
            push_text(verts, summary, cx + 24.0, ty, 0.90, [0.76, 0.86, 0.98, 0.95], sw, sh);
            ty += 26.0;
        }
        let max_chars = ((cw - 48.0) / 7.2).max(32.0) as usize;
        for block in &article.blocks {
            if block.visibility.iter().any(|v| v == "gm_only") {
                continue;
            }
            let mut line = String::new();
            for word in block.text.split_whitespace() {
                if !line.is_empty() && line.len() + 1 + word.len() > max_chars {
                    if ty + 20.0 > cy + ch - 24.0 {
                        break;
                    }
                    push_text(verts, &line, cx + 24.0, ty, 0.88, [0.90, 0.94, 0.98, 0.96], sw, sh);
                    ty += 20.0;
                    line.clear();
                }
                if !line.is_empty() {
                    line.push(' ');
                }
                line.push_str(word);
            }
            if !line.is_empty() && ty + 20.0 <= cy + ch - 24.0 {
                push_text(verts, &line, cx + 24.0, ty, 0.88, [0.90, 0.94, 0.98, 0.96], sw, sh);
                ty += 24.0;
            }
        }
    } else {
        push_text(
            verts,
            &format!("Codex Entry: {codex_id}"),
            cx + 24.0,
            cy + 22.0,
            1.16,
            [0.98, 0.90, 0.54, 1.0],
            sw,
            sh,
        );
        push_text(
            verts,
            "No public Article record found in world.opak for this id.",
            cx + 24.0,
            cy + 62.0,
            0.92,
            [0.86, 0.78, 0.78, 0.94],
            sw,
            sh,
        );
    }
    sess.tween_ui.click_regions.extend(regions);
}

fn append_resource_bars(
    verts: &mut Vec<HudVertex>,
    sess: &GameSession,
    qb_x: f32,
    qb_y: f32,
    sw: f32,
    sh: f32,
) {
    if let Some(slot1) = sess.world.player_party.first() {
        let mode_lbl = if slot1.summoned_ref_id.is_none() {
            "In Party"
        } else {
            match slot1.companion_mode {
                oasis_sim::CompanionMode::Follow => "Follow",
                oasis_sim::CompanionMode::Sandbox => "Sandbox",
            }
        };
        let card_y = qb_y - 110.0;
        let card_w = 276.0;
        draw_card(verts, qb_x, card_y, card_w, 34.0, [0.14, 0.06, 0.14, 0.90], sw, sh);
        draw_flat(verts, qb_x, card_y, card_w, 2.5, [0.98, 0.54, 0.82, 0.98], sw, sh);
        let lv = slot1.level.map(|l| format!(" Lv.{l}")).unwrap_or_default();
        let tag_suffix = if slot1.tags.is_empty() {
            String::new()
        } else {
            format!(" · {}", slot1.tags.join("/"))
        };
        let sub_line = match slot1.traits.first() {
            Some(tr) => format!("{tr} · {mode_lbl} · [P] Mode"),
            None => format!("{mode_lbl} · [P] Mode"),
        };
        push_text(
            verts,
            &format!(
                "PARTY [{}] {}{}{}",
                slot1.slot,
                slot1.display_name.to_uppercase(),
                lv,
                tag_suffix
            ),
            qb_x + 8.0,
            card_y + 6.0,
            0.78,
            [1.0, 0.86, 0.94, 0.98],
            sw,
            sh,
        );
        push_text(
            verts,
            &sub_line,
            qb_x + 8.0,
            card_y + 19.0,
            0.72,
            [0.78, 0.90, 0.98, 0.92],
            sw,
            sh,
        );
    }
    // Stacked Magic (MP), Stamina (SP), and Health (HP) bars (bottom-left)
    let bar_w = 186.0;
    draw_resource_bar(
        verts,
        qb_x,
        qb_y - 68.0,
        bar_w,
        sess.world.player_mp,
        sess.world.player_max_mp,
        [0.05, 0.07, 0.14, 0.88],
        [0.28, 0.56, 0.98, 0.94],
        "MP",
        sw,
        sh,
    );
    draw_resource_bar(
        verts,
        qb_x,
        qb_y - 46.0,
        bar_w,
        sess.world.player_sp,
        sess.world.player_max_sp,
        [0.05, 0.10, 0.07, 0.88],
        [0.24, 0.80, 0.46, 0.94],
        "SP",
        sw,
        sh,
    );
    draw_resource_bar(
        verts,
        qb_x,
        qb_y - 24.0,
        bar_w,
        sess.world.player_hp,
        sess.world.player_max_hp,
        [0.09, 0.05, 0.08, 0.88],
        [0.88, 0.28, 0.38, 0.94],
        "HP",
        sw,
        sh,
    );
}

fn render_quick_overlay(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    // Minimal four-line slot reminder; floats above the always-visible resource bars
    let row_h = 24.0;
    let pw = 190.0;
    let ph = 4.0 * row_h + 6.0;
    let px = 20.0;
    // 8px above the MP bar (bar top = sh - 120)
    let py = sh - 128.0 - ph;
    draw_flat(verts, px, py, pw, ph, [0.02, 0.03, 0.06, 0.55], sw, sh);
    let mut regions = Vec::new();
    for i in 0..4 {
        let ry = py + 3.0 + (i as f32) * row_h;
        let active = sess.tween_ui.active_quick_slot == Some(i);
        let lbl = match &sess.tween_ui.quick_slots[i] {
            Some(QuickBinding::SpellForcePulse { hand }) => {
                let h = if *hand == EquipHand::Left { "LH" } else { "RH" };
                format!("Pulse ({h})")
            }
            Some(QuickBinding::Weapon { label, hand, .. }) => {
                let h = match hand {
                    EquipHand::Left => "LH",
                    EquipHand::Right => "RH",
                    EquipHand::TwoHand => "2H",
                };
                let short: String = label.chars().take(9).collect();
                format!("{short} ({h})")
            }
            Some(QuickBinding::Consumable { item_id, label }) => {
                let cnt = sess.consumable_inventory.get(item_id).copied().unwrap_or(0);
                let short: String = label.chars().take(10).collect();
                format!("{short} ({cnt})")
            }
            None => "Empty".to_string(),
        };
        draw_btn(
            verts,
            &mut regions,
            px + 6.0,
            ry,
            pw - 12.0,
            row_h - 2.0,
            &format!("[{}] {}", i + 1, lbl),
            if active {
                [0.18, 0.15, 0.06, 0.85]
            } else {
                [0.0, 0.0, 0.0, 0.0]
            },
            if active {
                [0.98, 0.90, 0.62, 0.98]
            } else {
                [0.60, 0.66, 0.76, 0.85]
            },
            UiClickAction::ActivateQuickSlot(i),
            sw,
            sh,
        );
    }
    sess.tween_ui.click_regions.extend(regions);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn tween_ui_state_toggles_and_binds_quick_slots() {
        let mut ui = TweenUiState::default();
        assert!(!ui.is_open());
        ui.open_or_toggle(MenuScreen::TweenHub);
        assert_eq!(ui.screen, MenuScreen::TweenHub);
        assert!(ui.is_open());
        ui.open_or_toggle(MenuScreen::TweenHub);
        assert_eq!(ui.screen, MenuScreen::Closed);

        ui.open_or_toggle(MenuScreen::Bag);
        assert_eq!(ui.screen, MenuScreen::Bag);
        ui.open_or_toggle(MenuScreen::WorldInfo);
        assert_eq!(ui.screen, MenuScreen::WorldInfo);
        ui.open_or_toggle(MenuScreen::Social);
        assert_eq!(ui.screen, MenuScreen::Social);
        ui.open_or_toggle(MenuScreen::WorldMap);
        assert_eq!(ui.screen, MenuScreen::WorldMap);
        ui.open_or_toggle(MenuScreen::QuickFavorites);
        assert_eq!(ui.screen, MenuScreen::QuickFavorites);

        ui.bind_slot(
            2,
            QuickBinding::Consumable {
                item_id: "core:item_potion_health".to_string(),
                label: "Health Potion".to_string(),
            },
        );
        assert!(matches!(
            ui.quick_slots[2],
            Some(QuickBinding::Consumable { ref item_id, .. }) if item_id == "core:item_potion_health"
        ));
    }

    #[test]
    fn bag_menu_skyui_clicks_arrow_scroll_f_key_and_no_hub_nav_button() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        oasis_core::mesh_gen::ensure_core_and_sanctuary_assets(&plugins_dir).unwrap();
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join("oasis_tween_ui_skyui_test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        // Add Sword + Shield to Bag
        sess.inventory_weapons.push(EquippedWeapon {
            ref_id: "short_sword_display".to_string(),
            base_editor_id: "core:item_short_sword".to_string(),
            mesh_path: "meshes/weapons/sanctuary_short_sword.glb".to_string(),
            slot: oasis_core::records::EquipSlot::RightHand,
            class: WeaponClass::Short,
            grip_offset: [0.0, -0.22, 0.0],
            grip_euler_deg: [90.0, 0.0, 0.0],
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            mass_kg: 2.4,
        });
        sess.inventory_weapons.push(EquippedWeapon {
            ref_id: "aegis_shield_display".to_string(),
            base_editor_id: "core:item_aegis_shield".to_string(),
            mesh_path: "meshes/weapons/sanctuary_aegis_shield.glb".to_string(),
            slot: oasis_core::records::EquipSlot::LeftHand,
            class: WeaponClass::Shield,
            grip_offset: [0.0, 0.0, -0.042],
            grip_euler_deg: [0.0, 90.0, 0.0],
            attach_offset: [0.055, -0.13, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            mass_kg: 2.6,
        });

        sess.tween_ui.open_or_toggle(MenuScreen::Bag);
        let mut verts = Vec::new();
        let vp = oasis_core::skeleton::mat4_identity();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);

        // Top nav must NOT contain a button to open TweenHub!
        assert!(
            !sess.tween_ui.click_regions.iter().any(|r| matches!(
                r.action,
                UiClickAction::OpenScreen(MenuScreen::TweenHub)
            )),
            "HUB must not appear as a clickable top-nav button"
        );

        // ArrowDown scrolls Force Pulse (0) -> Sword (1); [F] once = RH, [F] twice = LH
        handle_menu_key(&mut sess, KeyCode::ArrowDown);
        assert_eq!(sess.tween_ui.selected_idx, 1);
        sess.pop_bursts.clear();
        handle_menu_key(&mut sess, KeyCode::KeyF);
        assert!(matches!(&sess.hands.right, Some(HandItem::Weapon(w)) if w.ref_id == "short_sword_display"));
        assert_eq!(sess.pop_bursts.len(), 1);

        handle_menu_key(&mut sess, KeyCode::KeyF);
        assert!(matches!(&sess.hands.left, Some(HandItem::Weapon(w)) if w.ref_id == "short_sword_display"));
        assert!(sess.hands.right.is_none());

        // Left-clicking Force Pulse row (idx 0) equips RH; Right-clicking Force Pulse row equips LH also!
        verts.clear();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);
        let row0 = sess
            .tween_ui
            .click_regions
            .iter()
            .find(|r| matches!(r.action, UiClickAction::BagGearRow(0)))
            .cloned()
            .expect("BagGearRow(0)");
        handle_menu_click(&mut sess, [row0.x + 12.0, row0.y + 12.0]);
        assert!(matches!(sess.hands.right, Some(HandItem::SpellForcePulse)));
        handle_menu_right_click(&mut sess, [row0.x + 12.0, row0.y + 12.0]);
        assert!(matches!(sess.hands.left, Some(HandItem::SpellForcePulse)));
        assert!(matches!(sess.hands.right, Some(HandItem::SpellForcePulse)));

        // Left-clicking Shield row (idx 2) STILL equips to LH (Shields are always LH!)
        let row2 = sess
            .tween_ui
            .click_regions
            .iter()
            .find(|r| matches!(r.action, UiClickAction::BagGearRow(2)))
            .cloned()
            .expect("BagGearRow(2)");
        handle_menu_click(&mut sess, [row2.x + 12.0, row2.y + 12.0]);
        assert!(sess.hands.has_shield_drawn());

        // HUD without menu open: equipped items must NOT add an indicator card above MP/SP/HP bars
        sess.tween_ui.close();
        sess.camera.first_person = true;
        sess.hands.sheathed = true;
        verts.clear();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);
        let sheathed_hud_verts = verts.len();
        sess.hands.sheathed = false;
        verts.clear();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);
        assert_eq!(
            verts.len(),
            sheathed_hud_verts,
            "HUD must not render an equipped hand readout card above the MP/SP/HP bars"
        );
        sess.camera.first_person = false;

        // QuickMenu [Q]: LMB assigns Right Hand, RMB assigns Left Hand (both Quick Slots & rows)
        sess.hands.left = None;
        sess.hands.right = None;
        sess.hands.two_handed = None;
        sess.tween_ui.open_or_toggle(MenuScreen::QuickFavorites);
        verts.clear();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);

        let slot0 = sess
            .tween_ui
            .click_regions
            .iter()
            .find(|r| matches!(r.action, UiClickAction::ActivateQuickSlot(0)))
            .cloned()
            .expect("ActivateQuickSlot(0)");
        // Right-click Quick Slot [1] (Force Pulse) -> equips to Left Hand (LH)
        handle_menu_right_click(&mut sess, [slot0.x + 16.0, slot0.y + 16.0]);
        assert!(matches!(sess.hands.left, Some(HandItem::SpellForcePulse)));
        assert!(sess.hands.right.is_none());
        assert!(matches!(
            sess.tween_ui.quick_slots[0],
            Some(QuickBinding::SpellForcePulse { hand: EquipHand::Left })
        ));

        // [Q] is slot-lines only now: no gear rows may be offered
        assert!(sess
            .tween_ui
            .click_regions
            .iter()
            .all(|r| !matches!(r.action, UiClickAction::BagGearRow(_))));
        // Resource bars stay visible behind the [Q] list
        assert!(!verts.is_empty());

        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn bag_row_click_selects_consumable_without_using_it() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join("oasis_tween_ui_consumable_select_test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");
        sess.consumable_inventory
            .insert("core:item_potion_health".to_string(), 2);
        sess.world.player_hp = 50.0;
        sess.tween_ui.open_or_toggle(MenuScreen::Bag);

        let mut verts = Vec::new();
        let vp = oasis_core::skeleton::mat4_identity();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);
        let row_pos = sess
            .tween_ui
            .click_regions
            .iter()
            .find_map(|r| match r.action {
                UiClickAction::BagGearRow(idx) => {
                    let entries = collect_gear_entries(&sess);
                    if matches!(
                        entries.get(idx).map(|e| &e.kind),
                        Some(GearKind::Consumable(id, _)) if id == "core:item_potion_health"
                    ) {
                        Some([r.x + 8.0, r.y + 8.0])
                    } else {
                        None
                    }
                }
                _ => None,
            })
            .expect("health potion row click region");

        assert!(handle_menu_click(&mut sess, row_pos));
        assert_eq!(
            sess.consumable_inventory.get("core:item_potion_health").copied(),
            Some(2)
        );
        assert!((sess.world.player_hp - 50.0).abs() < 1e-4);

        handle_menu_key(&mut sess, KeyCode::KeyF);
        assert_eq!(
            sess.consumable_inventory.get("core:item_potion_health").copied(),
            Some(1)
        );
        assert!(sess.world.player_hp > 50.0);
        let _ = std::fs::remove_file(&tmp_opak);
    }

    #[test]
    fn world_map_pin_opens_codex_reader_overlay() {
        let plugins_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let loadorder = plugins_dir.join("loadorder.yaml");
        let tmp_opak = std::env::temp_dir().join("oasis_tween_ui_map_codex_test.opak");
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let mut sess = GameSession::new(
            &tmp_opak,
            &loadorder,
            "sanctuary:cell_sanctuary_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .expect("GameSession::new");

        sess.assets.codex_articles.insert(
            "codex:test_lore".to_string(),
            crate::game_state::CodexArticleAsset {
                editor_id: "core:article_test".to_string(),
                display_name: "Sanctuary Pool".to_string(),
                codex_id: Some("codex:test_lore".to_string()),
                summary: Some("A warm refuge.".to_string()),
                tags: vec!["lore".to_string()],
                blocks: vec![oasis_core::records::CodexBlock {
                    id: "b1".to_string(),
                    kind: "paragraph".to_string(),
                    text: "Public lore text.".to_string(),
                    mentions: vec![],
                    visibility: vec!["player".to_string()],
                }],
            },
        );
        sess.assets.world_maps.push(crate::game_state::WorldMapAsset {
            editor_id: "core:map_pool".to_string(),
            display_name: Some("Pool Atlas".to_string()),
            cell_id: Some("sanctuary:cell_sanctuary_pool".to_string()),
            image_path: None,
            bounds_world_m: Some([-16.0, -16.0, 16.0, 16.0]),
            pins: vec![oasis_core::records::MapPinSpec {
                id: "pin_pool".to_string(),
                label: "Pool".to_string(),
                pos_norm: [0.5, 0.5],
                world_pos_m: Some([0.0, 0.0, 0.0]),
                target_id: Some("codex:test_lore".to_string()),
                visibility: vec!["player".to_string()],
            }],
        });

        sess.tween_ui.open_or_toggle(MenuScreen::WorldMap);
        let mut verts = Vec::new();
        let vp = oasis_core::skeleton::mat4_identity();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);

        let pin_region = sess
            .tween_ui
            .click_regions
            .iter()
            .find(|r| matches!(&r.action, UiClickAction::OpenCodex(id) if id == "codex:test_lore"))
            .cloned()
            .expect("map pin click region");
        assert!(handle_menu_click(&mut sess, [pin_region.x + 4.0, pin_region.y + 4.0]));
        assert_eq!(sess.tween_ui.active_codex_id.as_deref(), Some("codex:test_lore"));

        verts.clear();
        append_sandbox_hud(&mut verts, &mut sess, &vp, 1600, 900);
        assert!(sess
            .tween_ui
            .click_regions
            .iter()
            .any(|r| matches!(r.action, UiClickAction::CloseCodex)));

        handle_menu_key(&mut sess, KeyCode::Escape);
        assert_eq!(sess.tween_ui.active_codex_id, None);
        assert_eq!(sess.tween_ui.screen, MenuScreen::WorldMap);
        let _ = std::fs::remove_file(&tmp_opak);
    }
}
