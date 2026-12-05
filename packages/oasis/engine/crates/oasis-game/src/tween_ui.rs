use crate::game_state::{EquipHand, EquippedWeapon, GameSession, HandItem};
use crate::hud_font::{push_quad, push_text, HudVertex};
use oasis_core::records::WeaponClass;
use oasis_sim::{MonsterAllegiance, MAX_PARTY_SIZE, MAX_SUMMONED_PARTY};
use winit::keyboard::KeyCode;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MenuScreen {
    Closed,
    TweenHub,
    Bag,
    Synthesis,
    Social,
    WorldMap,
    QuickFavorites,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BagTab {
    Gear,
    Elements,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SocialTab {
    Party,
    Characters,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum QuickBinding {
    SpellForcePulse { hand: EquipHand },
    Weapon {
        ref_id: String,
        label: String,
        hand: EquipHand,
    },
    PartyMonster { party_uid: u32, label: String },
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
    SelectBagTab(BagTab),
    SelectSocialTab(SocialTab),
    SelectIndex(usize),
    BagGearRow(usize),
    EquipGearHand { idx: usize, hand: EquipHand },
    ToggleWearable,
    DropGear(usize),
    ToggleSummonParty(u32),
    ReleaseParty(u32),
    BindQuickSlot { slot: usize, binding: QuickBinding },
    SynthesizeRecipe(String),
    BeckonSebile,
    ActivateQuickSlot(usize),
}

pub struct TweenUiState {
    pub screen: MenuScreen,
    pub bag_tab: BagTab,
    pub social_tab: SocialTab,
    pub selected_idx: usize,
    pub quick_slots: [Option<QuickBinding>; 4],
    pub active_quick_slot: Option<usize>,
    pub click_regions: Vec<UiClickRegion>,
}

impl Default for TweenUiState {
    fn default() -> Self {
        Self {
            screen: MenuScreen::Closed,
            bag_tab: BagTab::Gear,
            social_tab: SocialTab::Party,
            selected_idx: 0,
            quick_slots: [
                Some(QuickBinding::SpellForcePulse {
                    hand: EquipHand::Right,
                }),
                None,
                None,
                None,
            ],
            active_quick_slot: Some(0),
            click_regions: Vec::new(),
        }
    }
}

impl TweenUiState {
    pub fn is_open(&self) -> bool {
        self.screen != MenuScreen::Closed
    }

    pub fn open_or_toggle(&mut self, target: MenuScreen) {
        if self.screen == target {
            self.screen = MenuScreen::Closed;
        } else {
            self.screen = target;
            self.selected_idx = 0;
        }
    }

    pub fn close(&mut self) {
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
        "sanctuary:item_short_sword" => "Sanctuary Short Sword".to_string(),
        "sanctuary:item_recurve_bow" => "Sanctuary Recurve Bow".to_string(),
        "sanctuary:item_aegis_shield" => "Sanctuary Aegis Shield".to_string(),
        "core:item_silk_sanctuary_wrap" => "Silk Sanctuary Wrap".to_string(),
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

fn format_mass(mg: u64) -> String {
    if mg >= 1_000_000 {
        format!("{:.2} kg", mg as f64 / 1_000_000.0)
    } else if mg >= 1_000 {
        format!("{:.1} g", mg as f64 / 1_000.0)
    } else {
        format!("{mg} mg")
    }
}

fn hex_to_rgb(hex: &str) -> [f32; 3] {
    let h = hex.trim_start_matches('#');
    if h.len() >= 6 {
        let r = u8::from_str_radix(&h[0..2], 16).unwrap_or(168) as f32 / 255.0;
        let g = u8::from_str_radix(&h[2..4], 16).unwrap_or(85) as f32 / 255.0;
        let b = u8::from_str_radix(&h[4..6], 16).unwrap_or(247) as f32 / 255.0;
        [r, g, b]
    } else {
        [0.66, 0.33, 0.97]
    }
}

fn point_in(x: f32, y: f32, r: &UiClickRegion) -> bool {
    x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h
}

fn active_list_len(sess: &GameSession) -> usize {
    match sess.tween_ui.screen {
        MenuScreen::Bag => match sess.tween_ui.bag_tab {
            BagTab::Gear => collect_gear_entries(sess).len(),
            BagTab::Elements => sess
                .world
                .player_elements_mg
                .values()
                .filter(|&&v| v > 0)
                .count(),
        },
        MenuScreen::Synthesis => sess.world.monster_recipes.len(),
        MenuScreen::Social => match sess.tween_ui.social_tab {
            SocialTab::Party => sess.world.party.len(),
            SocialTab::Characters => 1,
        },
        MenuScreen::QuickFavorites => collect_gear_entries(sess).len(),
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

pub fn handle_menu_key(sess: &mut GameSession, kc: KeyCode) -> bool {
    if !sess.tween_ui.is_open() {
        return false;
    }
    match kc {
        KeyCode::Escape | KeyCode::Tab => {
            sess.tween_ui.close();
            true
        }
        KeyCode::KeyC => {
            sess.tween_ui.open_or_toggle(MenuScreen::TweenHub);
            true
        }
        KeyCode::KeyB => {
            sess.tween_ui.open_or_toggle(MenuScreen::Bag);
            true
        }
        KeyCode::KeyP => {
            sess.tween_ui.open_or_toggle(MenuScreen::Synthesis);
            true
        }
        KeyCode::KeyO => {
            sess.tween_ui.open_or_toggle(MenuScreen::Social);
            true
        }
        KeyCode::KeyM => {
            sess.tween_ui.open_or_toggle(MenuScreen::WorldMap);
            true
        }
        KeyCode::KeyQ => {
            sess.tween_ui.open_or_toggle(MenuScreen::QuickFavorites);
            true
        }
        KeyCode::KeyW | KeyCode::ArrowUp if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.open_or_toggle(MenuScreen::Synthesis);
            true
        }
        KeyCode::KeyA | KeyCode::ArrowLeft if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.open_or_toggle(MenuScreen::Bag);
            true
        }
        KeyCode::KeyD | KeyCode::ArrowRight if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.open_or_toggle(MenuScreen::Social);
            true
        }
        KeyCode::KeyS | KeyCode::ArrowDown if sess.tween_ui.screen == MenuScreen::TweenHub => {
            sess.tween_ui.open_or_toggle(MenuScreen::WorldMap);
            true
        }
        KeyCode::ArrowUp | KeyCode::KeyW => {
            let len = active_list_len(sess);
            if len > 0 {
                sess.tween_ui.selected_idx = sess.tween_ui.selected_idx.saturating_sub(1);
            }
            true
        }
        KeyCode::ArrowDown | KeyCode::KeyS => {
            let len = active_list_len(sess);
            if len > 0 {
                sess.tween_ui.selected_idx = (sess.tween_ui.selected_idx + 1).min(len - 1);
            }
            true
        }
        KeyCode::ArrowLeft | KeyCode::KeyA => {
            match sess.tween_ui.screen {
                MenuScreen::Bag => {
                    sess.tween_ui.bag_tab = match sess.tween_ui.bag_tab {
                        BagTab::Gear => BagTab::Elements,
                        BagTab::Elements => BagTab::Gear,
                    };
                    sess.tween_ui.selected_idx = 0;
                }
                MenuScreen::Social => {
                    sess.tween_ui.social_tab = match sess.tween_ui.social_tab {
                        SocialTab::Party => SocialTab::Characters,
                        SocialTab::Characters => SocialTab::Party,
                    };
                    sess.tween_ui.selected_idx = 0;
                }
                MenuScreen::Synthesis => {
                    sess.tween_ui.selected_idx = sess.tween_ui.selected_idx.saturating_sub(1);
                }
                _ => {}
            }
            true
        }
        KeyCode::ArrowRight | KeyCode::KeyD => {
            match sess.tween_ui.screen {
                MenuScreen::Bag => {
                    sess.tween_ui.bag_tab = match sess.tween_ui.bag_tab {
                        BagTab::Gear => BagTab::Elements,
                        BagTab::Elements => BagTab::Gear,
                    };
                    sess.tween_ui.selected_idx = 0;
                }
                MenuScreen::Social => {
                    sess.tween_ui.social_tab = match sess.tween_ui.social_tab {
                        SocialTab::Party => SocialTab::Characters,
                        SocialTab::Characters => SocialTab::Party,
                    };
                    sess.tween_ui.selected_idx = 0;
                }
                MenuScreen::Synthesis => {
                    let len = active_list_len(sess);
                    if len > 0 {
                        sess.tween_ui.selected_idx = (sess.tween_ui.selected_idx + 1).min(len - 1);
                    }
                }
                _ => {}
            }
            true
        }
        KeyCode::KeyF | KeyCode::Enter | KeyCode::NumpadEnter => {
            match sess.tween_ui.screen {
                MenuScreen::Bag if sess.tween_ui.bag_tab == BagTab::Gear => {
                    select_gear_with_f_key(sess, sess.tween_ui.selected_idx);
                }
                MenuScreen::QuickFavorites => {
                    select_gear_with_f_key(sess, sess.tween_ui.selected_idx);
                }
                MenuScreen::Synthesis => {
                    let mut recipes: Vec<_> = sess.world.monster_recipes.values().cloned().collect();
                    recipes.sort_by(|a, b| a.editor_id.cmp(&b.editor_id));
                    if let Some(rec) = recipes.get(sess.tween_ui.selected_idx) {
                        synthesize_recipe_by_id(sess, &rec.editor_id);
                    }
                }
                MenuScreen::Social => match sess.tween_ui.social_tab {
                    SocialTab::Party => {
                        if let Some(pm) = sess.world.party.get(sess.tween_ui.selected_idx) {
                            toggle_summon_uid(sess, pm.uid);
                        }
                    }
                    SocialTab::Characters => {
                        sess.behavior
                            .beckon_actor(&mut sess.world, "sebile_01", &sess.sanctuary_url);
                        sess.status_flash = Some(("Called Sebile over".to_string(), 1.6));
                        sess.tween_ui.close();
                    }
                },
                _ => {}
            }
            true
        }
        KeyCode::KeyX | KeyCode::KeyR => {
            if sess.tween_ui.screen == MenuScreen::Bag && sess.tween_ui.bag_tab == BagTab::Gear {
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
            } else if sess.tween_ui.screen == MenuScreen::Bag
                && sess.tween_ui.bag_tab == BagTab::Gear
            {
                if let Some(qb) = selected_gear_quick_binding(sess) {
                    sess.tween_ui.bind_slot(slot, qb);
                    sess.status_flash =
                        Some((format!("Bound to Quick Slot [{}]", slot + 1), 1.4));
                }
            } else if sess.tween_ui.screen == MenuScreen::Social
                && sess.tween_ui.social_tab == SocialTab::Party
            {
                if let Some(pm) = sess.world.party.get(sess.tween_ui.selected_idx) {
                    let qb = QuickBinding::PartyMonster {
                        party_uid: pm.uid,
                        label: pm.display_name.clone(),
                    };
                    sess.tween_ui.bind_slot(slot, qb);
                    sess.status_flash =
                        Some((format!("Bound {} to Quick Slot [{}]", pm.display_name, slot + 1), 1.4));
                }
            }
            true
        }
        _ => true,
    }
}

fn toggle_summon_uid(sess: &mut GameSession, uid: u32) {
    let p_pos = sess.current_player_pos();
    match sess.world.toggle_summon_party_monster(uid, p_pos) {
        Ok(summoned) => {
            let msg = if summoned {
                "Summoned companion"
            } else {
                "Recalled companion to Party"
            };
            sess.status_flash = Some((msg.to_string(), 1.6));
            sess.spawn_pop_burst(p_pos, summoned, 0.95);
        }
        Err(e) => {
            sess.status_flash = Some((e, 2.0));
        }
    }
}

fn synthesize_recipe_by_id(sess: &mut GameSession, recipe_id: &str) {
    match sess.world.synthesize_party_monster(recipe_id) {
        Ok(uid) => {
            let p_pos = sess.current_player_pos();
            sess.spawn_pop_burst(p_pos, true, 1.15);
            if let Some(pm) = sess.world.party.iter().find(|p| p.uid == uid) {
                let name = pm.display_name.clone();
                if let Some(empty_slot) =
                    sess.tween_ui.quick_slots.iter().position(|s| s.is_none())
                {
                    sess.tween_ui.quick_slots[empty_slot] = Some(QuickBinding::PartyMonster {
                        party_uid: uid,
                        label: name.clone(),
                    });
                }
                sess.status_flash = Some((format!("Conjured {name} into Party"), 2.0));
            }
        }
        Err(e) => {
            sess.status_flash = Some((e, 2.2));
        }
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
        UiClickAction::CloseMenu => sess.tween_ui.close(),
        UiClickAction::OpenScreen(s) => sess.tween_ui.open_or_toggle(s),
        UiClickAction::SelectBagTab(tab) => {
            sess.tween_ui.bag_tab = tab;
            sess.tween_ui.selected_idx = 0;
        }
        UiClickAction::SelectSocialTab(tab) => {
            sess.tween_ui.social_tab = tab;
            sess.tween_ui.selected_idx = 0;
        }
        UiClickAction::SelectIndex(idx) => {
            sess.tween_ui.selected_idx = idx;
        }
        UiClickAction::BagGearRow(idx) => {
            // SkyUI Left-Click on item row = assign/toggle Right Hand (Left-Click attack hand)
            sess.tween_ui.selected_idx = idx;
            equip_or_toggle_gear_at(sess, idx, EquipHand::Right);
        }
        UiClickAction::EquipGearHand { idx, hand } => {
            sess.tween_ui.selected_idx = idx;
            equip_or_toggle_gear_at(sess, idx, hand);
        }
        UiClickAction::ToggleWearable => {
            sess.player_wearing_wrap = !sess.player_wearing_wrap;
            sess.spawn_pop_burst(sess.last_player_heart_world, sess.player_wearing_wrap, 0.78);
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
        UiClickAction::ToggleSummonParty(uid) => {
            toggle_summon_uid(sess, uid);
        }
        UiClickAction::ReleaseParty(uid) => match sess.world.release_party_monster(uid) {
            Ok(_) => {
                sess.status_flash =
                    Some(("Released companion back into Elements".to_string(), 1.8));
                sess.tween_ui.selected_idx = 0;
            }
            Err(e) => {
                sess.status_flash = Some((e, 2.0));
            }
        },
        UiClickAction::BindQuickSlot { slot, binding } => {
            sess.tween_ui.bind_slot(slot, binding);
            sess.status_flash = Some((format!("Bound to Quick Slot [{}]", slot + 1), 1.4));
        }
        UiClickAction::SynthesizeRecipe(recipe_id) => {
            synthesize_recipe_by_id(sess, &recipe_id);
        }
        UiClickAction::BeckonSebile => {
            sess.behavior
                .beckon_actor(&mut sess.world, "sebile_01", &sess.sanctuary_url);
            sess.status_flash = Some(("Called Sebile over".to_string(), 1.6));
            sess.tween_ui.close();
        }
        UiClickAction::ActivateQuickSlot(slot) => {
            activate_quick_slot_with_hand(sess, slot, Some(EquipHand::Right));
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
        Some(UiClickAction::BagGearRow(idx)) | Some(UiClickAction::SelectIndex(idx)) => {
            if (sess.tween_ui.screen == MenuScreen::Bag && sess.tween_ui.bag_tab == BagTab::Gear)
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
                sess.status_flash = Some((format!("{label} is not in Bag"), 1.5));
            }
        }
        QuickBinding::PartyMonster { party_uid, label } => {
            let p_pos = sess.current_player_pos();
            match sess.world.toggle_summon_party_monster(party_uid, p_pos) {
                Ok(summoned) => {
                    let verb = if summoned { "Summoned" } else { "Recalled" };
                    sess.status_flash = Some((format!("{verb} {label}"), 1.4));
                    sess.spawn_pop_burst(p_pos, summoned, 0.95);
                }
                Err(e) => {
                    sess.status_flash = Some((e, 1.8));
                }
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
    let spell_tag = hand_tag_for_spell(sess);
    let mut list = vec![GearEntry {
        label: "Force Pulse".to_string(),
        subtitle: "Spell (1H) · 14 MP · Light Kinetic Nudge".to_string(),
        slot_tag: spell_tag,
        equipped: spell_tag.is_some(),
        kind: GearKind::SpellForcePulse,
    }];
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
            let verb = if sess.player_wearing_wrap {
                "Wore"
            } else {
                "Stored"
            };
            sess.status_flash = Some((format!("{verb} Silk Sanctuary Wrap"), 1.3));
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
            let badge = if mr.dazed_remaining_s > 0.0 {
                format!(
                    "DAZED {}s - Hold [E] Siphon",
                    mr.dazed_remaining_s.ceil() as u32
                )
            } else {
                format!("{}  {:.0}/{:.0}", ent.display_name, mr.hp, mr.max_hp)
            };
            let bw = (badge.len() as f32 * 6.8 + 18.0).clamp(110.0, 280.0);
            let bg = if mr.dazed_remaining_s > 0.0 {
                [0.24, 0.14, 0.04, 0.92]
            } else if matches!(mr.allegiance, MonsterAllegiance::Wild) {
                [0.20, 0.06, 0.10, 0.88]
            } else {
                [0.06, 0.14, 0.22, 0.86]
            };
            let fg = if mr.dazed_remaining_s > 0.0 {
                [1.0, 0.82, 0.34, 0.98]
            } else if matches!(mr.allegiance, MonsterAllegiance::Wild) {
                [1.0, 0.58, 0.62, 0.98]
            } else {
                [0.54, 0.92, 1.0, 0.96]
            };
            draw_card(verts, sx - bw * 0.5, sy - 14.0, bw, 22.0, bg, sw, sh);
            push_text(verts, &badge, sx - bw * 0.5 + 9.0, sy - 8.0, 0.98, fg, sw, sh);
        }

        // Bottom-left compact Quick-Bar [1..4]
        let qb_x = 20.0;
        let qb_y = sh - 52.0;
        for i in 0..4 {
            let bx = qb_x + (i as f32) * 116.0;
            let active = sess.tween_ui.active_quick_slot == Some(i);
            let bg = if active {
                [0.18, 0.14, 0.32, 0.92]
            } else {
                [0.06, 0.08, 0.15, 0.84]
            };
            draw_card(verts, bx, qb_y, 110.0, 32.0, bg, sw, sh);
            let lbl = match &sess.tween_ui.quick_slots[i] {
                Some(QuickBinding::SpellForcePulse { hand }) => {
                    let h = if *hand == EquipHand::Left { "LH" } else { "RH" };
                    format!("Pulse({h})")
                }
                Some(QuickBinding::Weapon { label, hand, .. }) => {
                    let h = match hand {
                        EquipHand::Left => "LH",
                        EquipHand::Right => "RH",
                        EquipHand::TwoHand => "2H",
                    };
                    let short: String = label.chars().take(6).collect();
                    format!("{short}({h})")
                }
                Some(QuickBinding::PartyMonster { label, .. }) => label.chars().take(10).collect(),
                None => "---".to_string(),
            };
            push_text(
                verts,
                &format!("[{}] {}", i + 1, lbl),
                bx + 8.0,
                qb_y + 10.0,
                0.96,
                if active {
                    [0.98, 0.94, 0.82, 0.98]
                } else {
                    [0.74, 0.78, 0.90, 0.88]
                },
                sw,
                sh,
            );
        }

        // Stacked Magic (MP), Stamina (SP), and Health (HP) bars above Quick-Bar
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

        // Top-left active Siphon tooltip
        if let Some(beam) = &sess.siphon_beam {
            let msg = format!("Siphoning {} -> Heartspace", beam.label);
            let mw = (msg.len() as f32 * 7.0 * 1.06 + 24.0).clamp(220.0, 520.0);
            let my = if sess.status_flash.is_some() { 50.0 } else { 18.0 };
            draw_card(verts, 20.0, my, mw, 26.0, [0.06, 0.15, 0.24, 0.92], sw, sh);
            push_text(
                verts,
                &msg,
                32.0,
                my + 7.0,
                1.04,
                [0.48, 0.95, 1.0, 0.98],
                sw,
                sh,
            );
        }
        return;
    }

    if !sess.tween_ui.is_open() {
        return;
    }

    // Pokemon Violet airy translucent slate-indigo backdrop so live 3D Sanctuary stays visible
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
        MenuScreen::Synthesis => render_synthesis_screen(verts, sess, sw, sh),
        MenuScreen::Social => render_social_screen(verts, sess, sw, sh),
        MenuScreen::WorldMap => render_world_screen(verts, sess, sw, sh),
        MenuScreen::QuickFavorites => render_quick_overlay(verts, sess, sw, sh),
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

    // Bold Pokemon-Violet top-left screen badge + title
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
        (MenuScreen::Bag, "[B] Bag"),
        (MenuScreen::Synthesis, "[P] Synthesis"),
        (MenuScreen::Social, "[O] Social"),
        (MenuScreen::WorldMap, "[M] World"),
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

fn render_violet_party_sidebar(
    verts: &mut Vec<HudVertex>,
    regions: &mut Vec<UiClickRegion>,
    sess: &GameSession,
    x: f32,
    y: f32,
    w: f32,
    select_mode: bool,
    sw: f32,
    sh: f32,
) {
    push_text(
        verts,
        &format!("PARTY  {}/{MAX_PARTY_SIZE}", sess.world.party.len()),
        x + 6.0,
        y,
        1.04,
        [0.84, 0.90, 1.0, 0.95],
        sw,
        sh,
    );
    let party = &sess.world.party;
    for slot in 0..MAX_PARTY_SIZE {
        let cy = y + 24.0 + (slot as f32) * 62.0;
        if let Some(pm) = party.get(slot) {
            let sel = select_mode && sess.tween_ui.selected_idx == slot;
            let accent = hex_to_rgb(&pm.accent_hex);
            let card_bg = if sel {
                [0.96, 0.94, 0.84, 0.98]
            } else {
                [0.06, 0.12, 0.22, 0.88]
            };
            let title_fg = if sel {
                [0.08, 0.11, 0.20, 1.0]
            } else {
                [0.97, 0.98, 1.0, 0.98]
            };
            let sub_fg = if sel {
                [0.20, 0.26, 0.38, 0.96]
            } else {
                [0.74, 0.82, 0.94, 0.92]
            };
            draw_card(verts, x, cy, w, 54.0, card_bg, sw, sh);
            // Species emblem badge on left
            draw_card(
                verts,
                x + 8.0,
                cy + 7.0,
                40.0,
                40.0,
                [accent[0], accent[1], accent[2], 0.96],
                sw,
                sh,
            );
            let init: String = pm.display_name.chars().take(2).collect();
            push_text(
                verts,
                &init,
                x + 18.0,
                cy + 21.0,
                1.08,
                [1.0, 1.0, 1.0, 0.98],
                sw,
                sh,
            );
            push_text(verts, &pm.display_name, x + 58.0, cy + 8.0, 1.04, title_fg, sw, sh);

            let out_lbl = if pm.summoned_ref_id.is_some() {
                "OUT"
            } else {
                "STBY"
            };
            let badge_col = if pm.summoned_ref_id.is_some() {
                [0.18, 0.72, 0.52, 0.96]
            } else {
                [0.18, 0.24, 0.36, 0.90]
            };
            draw_card(verts, x + w - 54.0, cy + 7.0, 46.0, 18.0, badge_col, sw, sh);
            push_text(
                verts,
                out_lbl,
                x + w - 46.0,
                cy + 11.0,
                0.82,
                [1.0, 1.0, 1.0, 0.98],
                sw,
                sh,
            );

            // Pokemon-Violet green HP bar inside party card
            let hp_frac = (pm.hp / pm.max_hp.max(1.0)).clamp(0.0, 1.0);
            let bar_w = w - 134.0;
            draw_flat(
                verts,
                x + 58.0,
                cy + 30.0,
                bar_w,
                7.0,
                [0.08, 0.14, 0.20, 0.85],
                sw,
                sh,
            );
            draw_flat(
                verts,
                x + 58.0,
                cy + 30.0,
                bar_w * hp_frac,
                7.0,
                [0.24, 0.86, 0.48, 0.98],
                sw,
                sh,
            );
            push_text(
                verts,
                &format!("{:.0}/{:.0}", pm.hp, pm.max_hp),
                x + 64.0 + bar_w,
                cy + 29.0,
                0.84,
                sub_fg,
                sw,
                sh,
            );

            regions.push(UiClickRegion {
                x,
                y: cy,
                w,
                h: 54.0,
                action: if select_mode {
                    UiClickAction::SelectIndex(slot)
                } else {
                    UiClickAction::ToggleSummonParty(pm.uid)
                },
            });
        } else {
            draw_card(verts, x, cy, w, 54.0, [0.05, 0.09, 0.18, 0.45], sw, sh);
            push_text(
                verts,
                "Empty Party Slot",
                x + 20.0,
                cy + 21.0,
                0.92,
                [0.52, 0.60, 0.76, 0.62],
                sw,
                sh,
            );
        }
    }
}

fn render_tween_hub(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    let cx = sw * 0.5;
    let cy = sh * 0.5 - 10.0;

    // Subtle geometric center diamond (NO "OASIS" text!)
    push_quad(
        verts,
        cx - 22.0,
        cy - 22.0,
        44.0,
        44.0,
        [0.0, 0.0],
        [1.0, 1.0],
        [0.58, 0.44, 0.96, 0.86],
        3.0,
        1.0,
        sw,
        sh,
    );
    push_quad(
        verts,
        cx - 9.0,
        cy - 9.0,
        18.0,
        18.0,
        [0.0, 0.0],
        [1.0, 1.0],
        [0.98, 0.94, 0.82, 0.96],
        3.0,
        1.0,
        sw,
        sh,
    );

    let gear_count = collect_gear_entries(sess).len();
    let party_count = sess.world.party.len();
    let elem_kg: u64 = sess.world.player_elements_mg.values().copied().sum();

    let cards = [
        (
            cx - 145.0,
            cy - 188.0,
            290.0,
            118.0,
            "[P] SYNTHESIS",
            "Conjure Companions",
            format!("{} Elements", format_mass(elem_kg)),
            [0.07, 0.16, 0.28, 0.94],
            [0.38, 0.84, 1.0, 0.98],
            MenuScreen::Synthesis,
        ),
        (
            cx - 388.0,
            cy - 58.0,
            290.0,
            118.0,
            "[B] BAG",
            "Gear, Spells & Elements",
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
            format!("{party_count}/{MAX_PARTY_SIZE} Party  |  Sebile"),
            [0.07, 0.20, 0.20, 0.94],
            [0.38, 0.94, 0.74, 0.98],
            MenuScreen::Social,
        ),
        (
            cx - 145.0,
            cy + 70.0,
            290.0,
            118.0,
            "[M] WORLD",
            "Sanctuary Map",
            "The Sanctuary".to_string(),
            [0.20, 0.14, 0.08, 0.94],
            [1.0, 0.82, 0.40, 0.98],
            MenuScreen::WorldMap,
        ),
    ];

    let mut regions = Vec::new();
    for (x, y, w, h, title, sub, meta, bg, accent, scr) in cards {
        draw_card(verts, x, y, w, h, bg, sw, sh);
        draw_flat(verts, x + 10.0, y + 12.0, 5.0, h - 24.0, accent, sw, sh);
        push_text(verts, title, x + 26.0, y + 20.0, 1.30, accent, sw, sh);
        push_text(verts, sub, x + 26.0, y + 50.0, 1.04, [0.96, 0.97, 1.0, 0.96], sw, sh);
        push_text(verts, &meta, x + 26.0, y + 80.0, 0.95, [0.76, 0.82, 0.94, 0.90], sw, sh);
        regions.push(UiClickRegion {
            x,
            y,
            w,
            h,
            action: UiClickAction::OpenScreen(scr),
        });
    }
    sess.tween_ui.click_regions.extend(regions);
    render_violet_footer(
        verts,
        "[WASD / Arrows] Open Menu   [Click] Select   [C / Esc] Resume",
        sw,
        sh,
    );
}

fn render_bag_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "BAG", [0.76, 0.56, 1.0, 0.98], sw, sh);

    let mut regions = Vec::new();
    let party_x = 32.0;
    let party_w = 276.0;
    let content_y = 78.0;
    render_violet_party_sidebar(
        verts,
        &mut regions,
        sess,
        party_x,
        content_y,
        party_w,
        false,
        sw,
        sh,
    );

    let rx = party_x + party_w + 26.0;
    let rw = (sw - rx - 32.0).max(480.0);
    let rh = (sh - content_y - 52.0).max(360.0);

    // Pokemon Violet pocket category switcher bar
    draw_card(verts, rx, content_y, rw, 44.0, [0.05, 0.10, 0.20, 0.88], sw, sh);
    let sub_tabs = [
        (BagTab::Gear, "Gear & Spells"),
        (BagTab::Elements, "Collected Elements"),
    ];
    for (i, (tab, lbl)) in sub_tabs.iter().enumerate() {
        let active = sess.tween_ui.bag_tab == *tab;
        draw_btn(
            verts,
            &mut regions,
            rx + 12.0 + (i as f32) * 196.0,
            content_y + 6.0,
            184.0,
            32.0,
            lbl,
            if active {
                [0.96, 0.94, 0.84, 0.98]
            } else {
                [0.09, 0.15, 0.27, 0.90]
            },
            if active {
                [0.08, 0.11, 0.20, 1.0]
            } else {
                [0.82, 0.88, 0.98, 0.92]
            },
            UiClickAction::SelectBagTab(*tab),
            sw,
            sh,
        );
    }
    push_text(
        verts,
        "< [Left / Right] Pocket >",
        rx + rw - 196.0,
        content_y + 16.0,
        0.92,
        [0.70, 0.80, 0.96, 0.88],
        sw,
        sh,
    );

    match sess.tween_ui.bag_tab {
        BagTab::Gear => {
            let gear = collect_gear_entries(sess);
            if sess.tween_ui.selected_idx >= gear.len() && !gear.is_empty() {
                sess.tween_ui.selected_idx = 0;
            }
            let detail_h = 152.0;
            let list_y = content_y + 54.0;
            let list_h = (rh - 54.0 - detail_h - 12.0).max(160.0);
            let max_rows = ((list_h / 46.0).floor() as usize).max(3).min(8);
            let start_row = if sess.tween_ui.selected_idx >= max_rows {
                sess.tween_ui.selected_idx + 1 - max_rows
            } else {
                0
            };

            for (vis_i, (i, g)) in gear.iter().enumerate().skip(start_row).take(max_rows).enumerate()
            {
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

                // Compact subtitle in middle-right of row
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

                // SkyUI Hand Badge ([RH], [LH], [LH+RH], [2H], [WORN]) on right edge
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

            // Pokemon Violet Bottom Item Detail Card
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
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 20.0,
                            btn_y,
                            132.0,
                            34.0,
                            "Equip RH (LMB)",
                            [0.16, 0.56, 0.46, 0.95],
                            [1.0, 1.0, 1.0, 0.98],
                            UiClickAction::EquipGearHand {
                                idx: sess.tween_ui.selected_idx,
                                hand: EquipHand::Right,
                            },
                            sw,
                            sh,
                        );
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 160.0,
                            btn_y,
                            132.0,
                            34.0,
                            "Equip LH (RMB)",
                            [0.16, 0.44, 0.74, 0.95],
                            [1.0, 1.0, 1.0, 0.98],
                            UiClickAction::EquipGearHand {
                                idx: sess.tween_ui.selected_idx,
                                hand: EquipHand::Left,
                            },
                            sw,
                            sh,
                        );
                    }
                    GearKind::Weapon(w) if w.is_shield() => {
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 20.0,
                            btn_y,
                            164.0,
                            34.0,
                            "Equip Shield [LH]",
                            [0.16, 0.48, 0.78, 0.95],
                            [1.0, 1.0, 1.0, 0.98],
                            UiClickAction::EquipGearHand {
                                idx: sess.tween_ui.selected_idx,
                                hand: EquipHand::Left,
                            },
                            sw,
                            sh,
                        );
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
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 20.0,
                            btn_y,
                            148.0,
                            34.0,
                            "Equip [2H]",
                            [0.40, 0.26, 0.74, 0.95],
                            [1.0, 1.0, 1.0, 0.98],
                            UiClickAction::EquipGearHand {
                                idx: sess.tween_ui.selected_idx,
                                hand: EquipHand::TwoHand,
                            },
                            sw,
                            sh,
                        );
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
                    GearKind::Weapon(_) => {
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 20.0,
                            btn_y,
                            128.0,
                            34.0,
                            "Equip RH (LMB)",
                            [0.16, 0.56, 0.46, 0.95],
                            [1.0, 1.0, 1.0, 0.98],
                            UiClickAction::EquipGearHand {
                                idx: sess.tween_ui.selected_idx,
                                hand: EquipHand::Right,
                            },
                            sw,
                            sh,
                        );
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 156.0,
                            btn_y,
                            128.0,
                            34.0,
                            "Equip LH (RMB)",
                            [0.16, 0.44, 0.74, 0.95],
                            [1.0, 1.0, 1.0, 0.98],
                            UiClickAction::EquipGearHand {
                                idx: sess.tween_ui.selected_idx,
                                hand: EquipHand::Left,
                            },
                            sw,
                            sh,
                        );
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
                }

                if let Some(qb) = selected_gear_quick_binding(sess) {
                    let qx_base = rx + rw - 284.0;
                    if qx_base > rx + 412.0 {
                        for s in 0..4 {
                            draw_btn(
                                verts,
                                &mut regions,
                                qx_base + (s as f32) * 66.0,
                                btn_y,
                                60.0,
                                34.0,
                                &format!("[{}]", s + 1),
                                [0.16, 0.18, 0.34, 0.94],
                                [0.96, 0.92, 1.0, 0.98],
                                UiClickAction::BindQuickSlot {
                                    slot: s,
                                    binding: qb.clone(),
                                },
                                sw,
                                sh,
                            );
                        }
                    }
                }
            }
            render_violet_footer(
                verts,
                "[Up/Down] Scroll   [L-Click] Equip RH   [R-Click] Equip LH   [F] Select (2x Both)   [1-4] Quick Slot   [X] Drop   [Esc] Back",
                sw,
                sh,
            );
        }
        BagTab::Elements => {
            let total_mg: u64 = sess.world.player_elements_mg.values().copied().sum();
            draw_card(
                verts,
                rx,
                content_y + 56.0,
                rw,
                rh - 56.0,
                [0.05, 0.11, 0.21, 0.88],
                sw,
                sh,
            );
            push_text(
                verts,
                &format!(
                    "Collected Elements: {}   (Hold [E] using Magic to Siphon Monsters & Mineral Deposits)",
                    format_mass(total_mg)
                ),
                rx + 22.0,
                content_y + 74.0,
                1.0,
                [0.64, 0.92, 1.0, 0.96],
                sw,
                sh,
            );
            let mut non_zero: Vec<(String, u64)> = sess
                .world
                .player_elements_mg
                .iter()
                .filter(|(_, v)| **v > 0)
                .map(|(k, v)| (k.clone(), *v))
                .collect();
            non_zero.sort_by(|a, b| b.1.cmp(&a.1));

            if non_zero.is_empty() {
                push_text(
                    verts,
                    "No elements collected yet.",
                    rx + 22.0,
                    content_y + 116.0,
                    1.05,
                    [0.82, 0.86, 0.96, 0.88],
                    sw,
                    sh,
                );
            } else {
                let cols = if rw > 760.0 { 3 } else { 2 };
                let cw = (rw - 44.0 - ((cols - 1) as f32) * 14.0) / (cols as f32);
                for (i, (sym, mg)) in non_zero.iter().enumerate().take(12) {
                    let col = i % cols;
                    let row = i / cols;
                    let cx = rx + 22.0 + (col as f32) * (cw + 14.0);
                    let cy = content_y + 108.0 + (row as f32) * 74.0;
                    let (el_name, el_rgb) = sess
                        .world
                        .elements
                        .index_of(sym)
                        .and_then(|idx| sess.world.elements.get(idx))
                        .map(|d| (d.name.clone(), d.base_albedo_rgb))
                        .unwrap_or_else(|| (sym.clone(), [0.6, 0.6, 0.8]));
                    let sel = i == sess.tween_ui.selected_idx;
                    draw_card(
                        verts,
                        cx,
                        cy,
                        cw,
                        62.0,
                        if sel {
                            [0.96, 0.94, 0.84, 0.96]
                        } else {
                            [0.08, 0.15, 0.26, 0.92]
                        },
                        sw,
                        sh,
                    );
                    draw_card(
                        verts,
                        cx + 10.0,
                        cy + 11.0,
                        40.0,
                        40.0,
                        [el_rgb[0].max(0.20), el_rgb[1].max(0.20), el_rgb[2].max(0.20), 0.96],
                        sw,
                        sh,
                    );
                    push_text(verts, sym, cx + 16.0, cy + 25.0, 1.04, [1.0, 1.0, 1.0, 0.98], sw, sh);
                    push_text(
                        verts,
                        &el_name,
                        cx + 60.0,
                        cy + 12.0,
                        1.06,
                        if sel {
                            [0.08, 0.11, 0.20, 1.0]
                        } else {
                            [0.96, 0.97, 1.0, 0.98]
                        },
                        sw,
                        sh,
                    );
                    push_text(
                        verts,
                        &format_mass(*mg),
                        cx + 60.0,
                        cy + 34.0,
                        1.02,
                        if sel {
                            [0.12, 0.48, 0.40, 1.0]
                        } else {
                            [0.48, 0.94, 0.84, 0.96]
                        },
                        sw,
                        sh,
                    );
                }
            }
            render_violet_footer(
                verts,
                "[Left/Right] Switch Pocket   [Up/Down] Browse   [Esc] Back",
                sw,
                sh,
            );
        }
    }

    sess.tween_ui.click_regions.extend(regions);
}

fn render_synthesis_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "SYNTHESIS", [0.36, 0.84, 1.0, 0.98], sw, sh);

    let px = (sw - 1040.0).max(36.0) * 0.5;
    let py = 78.0;
    let pw = (sw - px * 2.0).min(1040.0);
    let ph = (sh - py - 54.0).max(380.0);

    let mut recipes: Vec<_> = sess.world.monster_recipes.values().cloned().collect();
    recipes.sort_by(|a, b| a.editor_id.cmp(&b.editor_id));
    if sess.tween_ui.selected_idx >= recipes.len() && !recipes.is_empty() {
        sess.tween_ui.selected_idx = 0;
    }

    let mut regions = Vec::new();
    let card_w = ((pw - 28.0) / 3.0).max(240.0);
    for (i, rec) in recipes.iter().enumerate().take(3) {
        let cx = px + (i as f32) * (card_w + 14.0);
        let cy = py;
        let ch = ph;
        let sel = i == sess.tween_ui.selected_idx;
        let accent = hex_to_rgb(&rec.accent_hex);
        draw_card(
            verts,
            cx,
            cy,
            card_w,
            ch,
            if sel {
                [0.09, 0.18, 0.30, 0.95]
            } else {
                [0.06, 0.11, 0.21, 0.88]
            },
            sw,
            sh,
        );
        draw_flat(
            verts,
            cx,
            cy,
            card_w,
            if sel { 6.0 } else { 4.0 },
            if sel {
                [0.98, 0.86, 0.36, 1.0]
            } else {
                [accent[0], accent[1], accent[2], 0.95]
            },
            sw,
            sh,
        );
        push_text(
            verts,
            &rec.display_name,
            cx + 18.0,
            cy + 24.0,
            1.30,
            [accent[0].max(0.45), accent[1].max(0.45), accent[2].max(0.45), 1.0],
            sw,
            sh,
        );
        push_text(
            verts,
            &format!(
                "HP {:.0}   ATK {:.0}   SPD {:.1}",
                rec.max_hp, rec.attack_damage, rec.move_speed_mps
            ),
            cx + 18.0,
            cy + 54.0,
            0.96,
            [0.90, 0.94, 1.0, 0.95],
            sw,
            sh,
        );
        push_text(
            verts,
            rec.description.chars().take(38).collect::<String>().as_str(),
            cx + 18.0,
            cy + 78.0,
            0.88,
            [0.72, 0.80, 0.94, 0.90],
            sw,
            sh,
        );

        regions.push(UiClickRegion {
            x: cx,
            y: cy,
            w: card_w,
            h: ch - 60.0,
            action: UiClickAction::SelectIndex(i),
        });

        let mut can_afford = sess.world.party.len() < MAX_PARTY_SIZE;
        let mut ry = cy + 118.0;
        for (sym, &need_mg) in &rec.cost_mg {
            let have_mg = sess.world.player_elements_mg.get(sym).copied().unwrap_or(0);
            let ok = have_mg >= need_mg;
            if !ok {
                can_afford = false;
            }
            let frac = (have_mg as f32 / need_mg.max(1) as f32).clamp(0.0, 1.0);
            draw_card(
                verts,
                cx + 16.0,
                ry,
                card_w - 32.0,
                34.0,
                [0.04, 0.08, 0.15, 0.92],
                sw,
                sh,
            );
            let fill_w = (card_w - 32.0) * frac;
            if fill_w > 2.0 {
                draw_flat(
                    verts,
                    cx + 16.0,
                    ry + 29.0,
                    fill_w,
                    5.0,
                    if ok {
                        [0.24, 0.86, 0.56, 0.96]
                    } else {
                        [0.94, 0.60, 0.24, 0.96]
                    },
                    sw,
                    sh,
                );
            }
            push_text(
                verts,
                &format!("{sym}: {} / {}", format_mass(have_mg), format_mass(need_mg)),
                cx + 24.0,
                ry + 8.0,
                0.94,
                if ok {
                    [0.56, 0.98, 0.80, 0.98]
                } else {
                    [0.98, 0.80, 0.48, 0.96]
                },
                sw,
                sh,
            );
            ry += 44.0;
        }

        let btn_lbl = if sess.world.party.len() >= MAX_PARTY_SIZE {
            "Party Full (6/6)"
        } else if can_afford {
            "[F] Conjure -> Party"
        } else {
            "Need More Elements"
        };
        draw_btn(
            verts,
            &mut regions,
            cx + 16.0,
            cy + ch - 52.0,
            card_w - 32.0,
            38.0,
            btn_lbl,
            if can_afford {
                [0.96, 0.94, 0.84, 0.98]
            } else {
                [0.14, 0.18, 0.28, 0.88]
            },
            if can_afford {
                [0.08, 0.12, 0.22, 1.0]
            } else {
                [0.72, 0.78, 0.90, 0.88]
            },
            UiClickAction::SynthesizeRecipe(rec.editor_id.clone()),
            sw,
            sh,
        );
    }
    sess.tween_ui.click_regions.extend(regions);
    render_violet_footer(
        verts,
        "[Left/Right] Select Species   [F / Click] Conjure Companion   [Esc] Back",
        sw,
        sh,
    );
}

fn render_social_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "SOCIAL", [0.36, 0.94, 0.74, 0.98], sw, sh);

    let mut regions = Vec::new();
    let party_x = 32.0;
    let party_w = 276.0;
    let content_y = 78.0;
    render_violet_party_sidebar(
        verts,
        &mut regions,
        sess,
        party_x,
        content_y,
        party_w,
        sess.tween_ui.social_tab == SocialTab::Party,
        sw,
        sh,
    );

    let rx = party_x + party_w + 26.0;
    let rw = (sw - rx - 32.0).max(480.0);
    let rh = (sh - content_y - 52.0).max(360.0);

    draw_card(verts, rx, content_y, rw, 44.0, [0.05, 0.10, 0.20, 0.88], sw, sh);
    let sub_tabs = [
        (
            SocialTab::Party,
            format!("Party Summary ({}/{MAX_PARTY_SIZE})", sess.world.party.len()),
        ),
        (SocialTab::Characters, "Sanctuary Residents".to_string()),
    ];
    for (i, (tab, lbl)) in sub_tabs.iter().enumerate() {
        let active = sess.tween_ui.social_tab == *tab;
        draw_btn(
            verts,
            &mut regions,
            rx + 12.0 + (i as f32) * 214.0,
            content_y + 6.0,
            202.0,
            32.0,
            lbl,
            if active {
                [0.96, 0.94, 0.84, 0.98]
            } else {
                [0.09, 0.15, 0.27, 0.90]
            },
            if active {
                [0.08, 0.11, 0.20, 1.0]
            } else {
                [0.82, 0.88, 0.98, 0.92]
            },
            UiClickAction::SelectSocialTab(*tab),
            sw,
            sh,
        );
    }

    let panel_y = content_y + 56.0;
    let panel_h = rh - 56.0;
    draw_card(verts, rx, panel_y, rw, panel_h, [0.05, 0.12, 0.22, 0.90], sw, sh);

    match sess.tween_ui.social_tab {
        SocialTab::Party => {
            let party = sess.world.party.clone();
            if party.is_empty() {
                push_text(
                    verts,
                    "No companions in your Party yet. Open Synthesis [P] to conjure one.",
                    rx + 24.0,
                    panel_y + 32.0,
                    1.05,
                    [0.86, 0.90, 1.0, 0.92],
                    sw,
                    sh,
                );
            } else {
                if sess.tween_ui.selected_idx >= party.len() {
                    sess.tween_ui.selected_idx = 0;
                }
                if let Some(pm) = party.get(sess.tween_ui.selected_idx) {
                    let accent = hex_to_rgb(&pm.accent_hex);
                    draw_flat(
                        verts,
                        rx,
                        panel_y,
                        rw,
                        4.0,
                        [accent[0], accent[1], accent[2], 0.95],
                        sw,
                        sh,
                    );
                    push_text(
                        verts,
                        &pm.display_name,
                        rx + 24.0,
                        panel_y + 24.0,
                        1.42,
                        [0.98, 0.96, 0.86, 1.0],
                        sw,
                        sh,
                    );
                    push_text(
                        verts,
                        &format!(
                            "HP {:.0}/{:.0}   |   ATK {:.0}   |   Active in Sanctuary: {}/{MAX_SUMMONED_PARTY}",
                            pm.hp,
                            pm.max_hp,
                            pm.attack_damage,
                            sess.world.summoned_party_count()
                        ),
                        rx + 24.0,
                        panel_y + 60.0,
                        1.02,
                        [0.78, 0.88, 0.98, 0.95],
                        sw,
                        sh,
                    );

                    let sum_lbl = if pm.summoned_ref_id.is_some() {
                        "[F] Recall Companion"
                    } else {
                        "[F] Summon Companion"
                    };
                    draw_btn(
                        verts,
                        &mut regions,
                        rx + 24.0,
                        panel_y + 106.0,
                        204.0,
                        38.0,
                        sum_lbl,
                        [0.96, 0.94, 0.84, 0.98],
                        [0.08, 0.11, 0.20, 1.0],
                        UiClickAction::ToggleSummonParty(pm.uid),
                        sw,
                        sh,
                    );
                    draw_btn(
                        verts,
                        &mut regions,
                        rx + 242.0,
                        panel_y + 106.0,
                        196.0,
                        38.0,
                        "Release -> Elements",
                        [0.42, 0.16, 0.22, 0.94],
                        [1.0, 0.90, 0.92, 0.98],
                        UiClickAction::ReleaseParty(pm.uid),
                        sw,
                        sh,
                    );

                    push_text(
                        verts,
                        "Bind Companion to Quick Slot [1 - 4]:",
                        rx + 24.0,
                        panel_y + 170.0,
                        0.98,
                        [0.80, 0.86, 0.96, 0.92],
                        sw,
                        sh,
                    );
                    for s in 0..4 {
                        draw_btn(
                            verts,
                            &mut regions,
                            rx + 24.0 + (s as f32) * 86.0,
                            panel_y + 196.0,
                            78.0,
                            34.0,
                            &format!("Slot [{}]", s + 1),
                            [0.14, 0.20, 0.36, 0.94],
                            [0.94, 0.94, 1.0, 0.98],
                            UiClickAction::BindQuickSlot {
                                slot: s,
                                binding: QuickBinding::PartyMonster {
                                    party_uid: pm.uid,
                                    label: pm.display_name.clone(),
                                },
                            },
                            sw,
                            sh,
                        );
                    }
                }
            }
        }
        SocialTab::Characters => {
            push_text(
                verts,
                "RESIDENTS",
                rx + 24.0,
                panel_y + 24.0,
                1.12,
                [0.46, 0.96, 0.80, 0.98],
                sw,
                sh,
            );
            if let Some(seb) = sess.world.entities.iter().find(|e| e.ref_id == "sebile_01") {
                draw_card(
                    verts,
                    rx + 24.0,
                    panel_y + 54.0,
                    rw - 48.0,
                    118.0,
                    [0.08, 0.16, 0.28, 0.94],
                    sw,
                    sh,
                );
                push_text(
                    verts,
                    "Sebile",
                    rx + 42.0,
                    panel_y + 72.0,
                    1.32,
                    [0.98, 0.94, 0.84, 1.0],
                    sw,
                    sh,
                );
                push_text(
                    verts,
                    friendly_activity(&seb.posture),
                    rx + 42.0,
                    panel_y + 102.0,
                    1.0,
                    [0.82, 0.88, 0.98, 0.94],
                    sw,
                    sh,
                );
                draw_btn(
                    verts,
                    &mut regions,
                    rx + rw - 230.0,
                    panel_y + 92.0,
                    186.0,
                    38.0,
                    "[F] Call Sebile Over",
                    [0.96, 0.94, 0.84, 0.98],
                    [0.08, 0.11, 0.20, 1.0],
                    UiClickAction::BeckonSebile,
                    sw,
                    sh,
                );
            }
            push_text(
                verts,
                "OTHER VISITORS",
                rx + 24.0,
                panel_y + 198.0,
                1.08,
                [0.98, 0.84, 0.46, 0.98],
                sw,
                sh,
            );
            push_text(
                verts,
                "No other visitors in The Sanctuary right now.",
                rx + 24.0,
                panel_y + 228.0,
                0.98,
                [0.76, 0.82, 0.94, 0.90],
                sw,
                sh,
            );
        }
    }

    sess.tween_ui.click_regions.extend(regions);
    render_violet_footer(
        verts,
        "[Up/Down] Select Party   [Left/Right] Switch Tab   [F] Summon / Call   [1-4] Quick Slot   [Esc] Back",
        sw,
        sh,
    );
}

fn render_world_screen(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    render_violet_header_and_nav(verts, sess, "WORLD", [1.0, 0.82, 0.40, 0.98], sw, sh);

    let px = (sw - 960.0).max(40.0) * 0.5;
    let py = 78.0;
    let pw = (sw - px * 2.0).min(960.0);
    let ph = (sh - py - 54.0).max(360.0);
    draw_card(verts, px, py, pw, ph, [0.05, 0.11, 0.21, 0.90], sw, sh);

    let map_size = (ph - 52.0).min(360.0);
    let mx = px + 26.0;
    let my = py + 26.0;
    draw_card(verts, mx, my, map_size, map_size, [0.06, 0.09, 0.16, 0.96], sw, sh);

    let half_b = (sess.world.cell.bounds_m[0] * 0.5).max(7.0);
    let to_map = |wx: f32, wz: f32| -> (f32, f32) {
        let u = (wx / (half_b * 2.0) + 0.5).clamp(0.04, 0.96);
        let v = (wz / (half_b * 2.0) + 0.5).clamp(0.04, 0.96);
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
        } else if ent.kind == "Light" && ent.ref_id.starts_with("brazier_") {
            draw_flat(verts, ex - 4.0, ey - 4.0, 8.0, 8.0, [0.98, 0.48, 0.16, 0.95], sw, sh);
        } else if ent.kind == "Monster" {
            let is_wild = sess
                .world
                .monsters
                .get(&ent.ref_id)
                .is_some_and(|m| matches!(m.allegiance, MonsterAllegiance::Wild));
            let col = if is_wild {
                [0.98, 0.28, 0.34, 0.98]
            } else {
                [0.28, 0.94, 0.68, 0.98]
            };
            draw_flat(verts, ex - 4.5, ey - 4.5, 9.0, 9.0, col, sw, sh);
        }
    }

    let rx = mx + map_size + 32.0;
    let rw = pw - map_size - 76.0;
    draw_card(verts, rx, py + 26.0, rw, ph - 52.0, [0.07, 0.13, 0.24, 0.92], sw, sh);
    push_text(
        verts,
        "THE SANCTUARY",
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
        ([0.28, 0.94, 0.68, 0.98], "Party Companions"),
        ([0.98, 0.28, 0.34, 0.98], "Wild Monsters"),
        ([0.98, 0.72, 0.24, 0.98], "Sealed Gate to the Interior Castle"),
        ([0.98, 0.48, 0.16, 0.95], "Ember Braziers"),
    ];
    let mut ly = py + 128.0;
    for (col, label) in legend {
        draw_flat(verts, rx + 22.0, ly + 1.0, 12.0, 12.0, col, sw, sh);
        push_text(
            verts,
            label,
            rx + 44.0,
            ly + 1.0,
            0.98,
            [0.88, 0.92, 0.98, 0.95],
            sw,
            sh,
        );
        ly += 28.0;
    }

    render_violet_footer(verts, "[B/P/O/M] Switch Menu   [Esc] Back", sw, sh);
}

fn render_quick_overlay(verts: &mut Vec<HudVertex>, sess: &mut GameSession, sw: f32, sh: f32) {
    let entries = collect_gear_entries(sess);
    let max_rows = entries.len().min(6);
    let pw = 564.0;
    let ph = 224.0 + (max_rows as f32) * 38.0;
    let px = (sw - pw) * 0.5;
    let py = (sh - ph) * 0.5;
    draw_card(verts, px, py, pw, ph, [0.06, 0.11, 0.22, 0.95], sw, sh);
    push_text(
        verts,
        "QUICK MENU [Q]   L-Click: Right Hand   |   R-Click: Left Hand",
        px + 22.0,
        py + 18.0,
        1.02,
        [0.98, 0.94, 0.84, 1.0],
        sw,
        sh,
    );

    let mut regions = Vec::new();
    for i in 0..4 {
        let bx = px + 20.0 + (i as f32) * 132.0;
        let by = py + 50.0;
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
                let short: String = label.chars().take(7).collect();
                format!("{short}({h})")
            }
            Some(QuickBinding::PartyMonster { label, .. }) => label.chars().take(12).collect(),
            None => "Empty".to_string(),
        };
        draw_btn(
            verts,
            &mut regions,
            bx,
            by,
            122.0,
            84.0,
            &format!("[{}] {}", i + 1, lbl),
            if active {
                [0.96, 0.94, 0.84, 0.98]
            } else {
                [0.10, 0.16, 0.28, 0.92]
            },
            if active {
                [0.08, 0.11, 0.20, 1.0]
            } else {
                [0.94, 0.96, 1.0, 0.98]
            },
            UiClickAction::ActivateQuickSlot(i),
            sw,
            sh,
        );
    }

    if sess.tween_ui.selected_idx >= entries.len() && !entries.is_empty() {
        sess.tween_ui.selected_idx = entries.len() - 1;
    }
    let mut ry = py + 150.0;
    for (idx, ge) in entries.iter().take(max_rows).enumerate() {
        let sel = idx == sess.tween_ui.selected_idx;
        let row_lbl = match ge.slot_tag {
            Some(tag) => format!("[{tag}]  {}", ge.label),
            None => ge.label.clone(),
        };
        draw_btn(
            verts,
            &mut regions,
            px + 20.0,
            ry,
            pw - 40.0,
            32.0,
            &row_lbl,
            if sel {
                [0.96, 0.94, 0.84, 0.98]
            } else if ge.equipped {
                [0.14, 0.24, 0.40, 0.94]
            } else {
                [0.09, 0.14, 0.25, 0.90]
            },
            if sel {
                [0.08, 0.11, 0.20, 1.0]
            } else {
                [0.94, 0.96, 1.0, 0.98]
            },
            UiClickAction::BagGearRow(idx),
            sw,
            sh,
        );
        ry += 38.0;
    }

    push_text(
        verts,
        "[LMB] Right Hand   [RMB] Left Hand   [F] Toggle   [1-4] Slot",
        px + 22.0,
        py + ph - 34.0,
        0.92,
        [0.76, 0.84, 0.96, 0.92],
        sw,
        sh,
    );
    draw_btn(
        verts,
        &mut regions,
        px + pw - 110.0,
        py + ph - 42.0,
        90.0,
        28.0,
        "Close",
        [0.24, 0.12, 0.20, 0.92],
        [0.98, 0.86, 0.90, 0.98],
        UiClickAction::CloseMenu,
        sw,
        sh,
    );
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
        ui.open_or_toggle(MenuScreen::Synthesis);
        assert_eq!(ui.screen, MenuScreen::Synthesis);
        ui.open_or_toggle(MenuScreen::Social);
        assert_eq!(ui.screen, MenuScreen::Social);
        ui.open_or_toggle(MenuScreen::WorldMap);
        assert_eq!(ui.screen, MenuScreen::WorldMap);
        ui.open_or_toggle(MenuScreen::QuickFavorites);
        assert_eq!(ui.screen, MenuScreen::QuickFavorites);

        ui.bind_slot(
            2,
            QuickBinding::PartyMonster {
                party_uid: 7,
                label: "Pool Slime".to_string(),
            },
        );
        assert!(matches!(
            ui.quick_slots[2],
            Some(QuickBinding::PartyMonster { party_uid: 7, .. })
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
            base_editor_id: "sanctuary:item_short_sword".to_string(),
            mesh_path: "meshes/weapons/sanctuary_short_sword.glb".to_string(),
            slot: oasis_core::records::EquipSlot::RightHand,
            class: WeaponClass::Short,
            grip_offset: [0.0, -0.22, 0.0],
            grip_euler_deg: [90.0, 0.0, 0.0],
            mass_kg: 2.4,
        });
        sess.inventory_weapons.push(EquippedWeapon {
            ref_id: "aegis_shield_display".to_string(),
            base_editor_id: "sanctuary:item_aegis_shield".to_string(),
            mesh_path: "meshes/weapons/sanctuary_aegis_shield.glb".to_string(),
            slot: oasis_core::records::EquipSlot::LeftHand,
            class: WeaponClass::Shield,
            grip_offset: [0.0, 0.0, -0.042],
            grip_euler_deg: [0.0, 90.0, 0.0],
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

        // Left-click QuickMenu Sword row (idx 1) -> equips Sword to Right Hand (RH) while keeping LH Pulse!
        let q_row1 = sess
            .tween_ui
            .click_regions
            .iter()
            .find(|r| matches!(r.action, UiClickAction::BagGearRow(1)))
            .cloned()
            .expect("QuickMenu BagGearRow(1)");
        handle_menu_click(&mut sess, [q_row1.x + 16.0, q_row1.y + 10.0]);
        assert!(matches!(&sess.hands.right, Some(HandItem::Weapon(w)) if w.ref_id == "short_sword_display"));
        assert!(matches!(sess.hands.left, Some(HandItem::SpellForcePulse)));

        // Right-click QuickMenu Sword row (idx 1) -> assigns Sword to Left Hand (LH)
        handle_menu_right_click(&mut sess, [q_row1.x + 16.0, q_row1.y + 10.0]);
        assert!(matches!(&sess.hands.left, Some(HandItem::Weapon(w)) if w.ref_id == "short_sword_display"));

        let _ = std::fs::remove_file(&tmp_opak);
    }
}
