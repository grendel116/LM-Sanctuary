use crate::{synthesize_material_from_parts, MaterialGpuState, MoveGait, SimEntity, SimWorld, FIXED_DT};
use oasis_core::form_id::FormId;
use oasis_core::skeleton::quat_from_euler_xyz_deg;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const MONSTER_DAZE_DURATION_S: f32 = 12.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum CompanionMode {
    #[default]
    Follow,
    Sandbox,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PartyCompanionSlot {
    pub slot: u8,
    pub monster_editor_id: String,
    pub unit_id: String,
    pub display_name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub level: Option<u16>,
    #[serde(default)]
    pub tags: Vec<String>,
    #[serde(default)]
    pub traits: Vec<String>,
    #[serde(default)]
    pub stats: BTreeMap<String, i64>,
    pub hp: f32,
    pub max_hp: f32,
    #[serde(default)]
    pub actions: Vec<String>,
    pub summoned_ref_id: Option<String>,
    pub companion_mode: CompanionMode,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub custom_data: Option<serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonsterRecipeDef {
    pub editor_id: String,
    pub form_id: FormId,
    pub display_name: String,
    pub species_kind: String,
    pub mesh_path: String,
    pub dimensions_m: [f32; 3],
    pub max_hp: f32,
    pub attack_damage: f32,
    pub move_speed_mps: f32,
    pub accent_hex: String,
    pub description: String,
    pub cost_mg: BTreeMap<String, u64>,
    pub material: MaterialGpuState,
    pub mass_kg: f32,
    pub volume_m3: f32,
    #[serde(default)]
    pub diffuse_map: Option<String>,
    #[serde(default)]
    pub normal_map: Option<String>,
    #[serde(default)]
    pub pbr_map: Option<String>,
    #[serde(default)]
    pub emissive_map: Option<String>,
    #[serde(default)]
    pub data_path: Option<String>,
    #[serde(default)]
    pub companion_slot: Option<u8>,
    #[serde(default)]
    pub companion_level: Option<u16>,
    #[serde(default)]
    pub tags: Vec<String>,
    #[serde(default)]
    pub traits: Vec<String>,
    #[serde(default)]
    pub stats: BTreeMap<String, i64>,
    #[serde(default)]
    pub actions: Vec<String>,
    #[serde(default)]
    pub custom_data: Option<serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonsterRuntime {
    pub recipe_id: String,
    pub hp: f32,
    pub max_hp: f32,
    pub attack_damage: f32,
    pub dazed_remaining_s: f32,
    pub attack_cooldown_s: f32,
    pub hop_phase: f32,
    #[serde(default)]
    pub jump_attack_timer_s: f32,
    #[serde(default)]
    pub jump_attack_dir: [f32; 2],
    #[serde(default)]
    pub jump_attack_hit_dealt: bool,
    #[serde(default)]
    pub is_companion: bool,
    #[serde(default)]
    pub companion_mode: CompanionMode,
    #[serde(default)]
    pub sandbox_dwell_s: f32,
    #[serde(default)]
    pub sandbox_step: usize,
}

#[derive(Debug, Clone, Default)]
pub struct MonsterHitResult {
    pub ref_id: String,
    pub display_name: String,
    pub pos: [f32; 3],
    pub became_dazed: bool,
    pub defeated: bool,
    pub remaining_hp: f32,
}

impl MonsterRecipeDef {
    #[allow(clippy::too_many_arguments)]
    pub fn from_record(
        editor_id: String,
        form_id: FormId,
        display_name: String,
        species_kind: String,
        mesh_path: String,
        dimensions_m: [f32; 3],
        max_hp: f32,
        attack_damage: f32,
        move_speed_mps: f32,
        accent_hex: String,
        description: String,
        parts: &BTreeMap<String, oasis_core::records::PartComposition>,
        elements: &oasis_core::elements::ElementTable,
        ambient_temp_k: f32,
        data_path: Option<String>,
        companion_slot: Option<u8>,
        companion_level: Option<u16>,
        tags: Vec<String>,
        traits: Vec<String>,
        stats: BTreeMap<String, i64>,
        actions: Vec<String>,
        custom_data: Option<serde_json::Value>,
    ) -> Self {
        let (cost_mg, mut material, mass_kg, volume_m3) =
            synthesize_material_from_parts(parts, elements, ambient_temp_k);
        if species_kind == "slime" {
            material.exotic_flux = material.exotic_flux.max(0.45);
            material.subsurface = 0.65;
        }
        let diffuse_map = parts.values().find_map(|p| p.diffuse_map.clone());
        let normal_map = parts.values().find_map(|p| p.normal_map.clone());
        let pbr_map = parts.values().find_map(|p| p.pbr_map.clone());
        let emissive_map = parts.values().find_map(|p| p.emissive_map.clone());
        Self {
            editor_id,
            form_id,
            display_name,
            species_kind,
            mesh_path,
            dimensions_m,
            max_hp,
            attack_damage,
            move_speed_mps,
            accent_hex,
            description,
            cost_mg,
            material,
            mass_kg,
            volume_m3,
            diffuse_map,
            normal_map,
            pbr_map,
            emissive_map,
            data_path,
            companion_slot,
            companion_level,
            tags,
            traits,
            stats,
            actions,
            custom_data,
        }
    }
}

fn spawn_monster_entity(
    world: &mut SimWorld,
    ref_id: String,
    recipe: &MonsterRecipeDef,
    position: [f32; 3],
    yaw_deg: f32,
    hp: f32,
    comp_mg: BTreeMap<String, u64>,
) {
    let entity_id = world
        .entities
        .iter()
        .map(|e| e.entity_id)
        .max()
        .unwrap_or(100)
        + 1;
    let rot_deg = [0.0, yaw_deg, 0.0];
    let ent = SimEntity {
        entity_id,
        ref_id: ref_id.clone(),
        base_editor_id: recipe.editor_id.clone(),
        form_id: recipe.form_id,
        display_name: recipe.display_name.clone(),
        kind: "Monster".to_string(),
        mesh_archetype: recipe.species_kind.clone(),
        mesh_path: Some(recipe.mesh_path.clone()),
        skeleton_path: None,
        body_meshes: BTreeMap::new(),
        body_mesh_skin_overrides: BTreeMap::new(),
        body_mesh_cloth_overrides: BTreeMap::new(),
        anim_rules_path: None,
        sex: None,
        body_morphs: Default::default(),
        skin_albedo_path: None,
        skin_normal_path: None,
        skin_sss_path: None,
        diffuse_map: recipe.diffuse_map.clone(),
        normal_map: recipe.normal_map.clone(),
        pbr_map: recipe.pbr_map.clone(),
        emissive_map: recipe.emissive_map.clone(),
        position,
        rotation_deg: rot_deg,
        rotation_quat: quat_from_euler_xyz_deg(rot_deg),
        mass_kg: recipe.mass_kg,
        volume_m3: recipe.volume_m3,
        dimensions_m: recipe.dimensions_m,
        actor_scale: None,
        activators: Vec::new(),
        scripts: Vec::new(),
        collision_flags: 0,
        plane: 0,
        state_open: false,
        scale: 1.0,
        posture: "standing".to_string(),
        controller: None,
        program_id: None,
        packages: Vec::new(),
        active_package_id: None,
        pending_seat: None,
        accent_hex: Some(recipe.accent_hex.clone()),
        wing_span_m: None,
        move_target: None,
        move_gait: MoveGait::Walk,
        move_speed_mps: 0.0,
        route_waypoints: Vec::new(),
        stuck_ticks: 0,
        last_progress_pos: position,
        look_target_id: None,
        last_speech: None,
        target_exotic_boost: 0.0,
        composition_mg: comp_mg,
        actor_parts: BTreeMap::new(),
        equipped_apparel: BTreeMap::new(),
        walk_surface: None,
        material: recipe.material,
    };
    world.entities.push(ent);
    world.monsters.insert(
        ref_id,
        MonsterRuntime {
            recipe_id: recipe.editor_id.clone(),
            hp,
            max_hp: recipe.max_hp,
            attack_damage: recipe.attack_damage,
            dazed_remaining_s: 0.0,
            attack_cooldown_s: 0.5,
            hop_phase: 0.0,
            jump_attack_timer_s: 0.0,
            jump_attack_dir: [0.0, 0.0],
            jump_attack_hit_dealt: false,
            is_companion: false,
            companion_mode: CompanionMode::Follow,
            sandbox_dwell_s: 1.5,
            sandbox_step: 0,
        },
    );
}

impl SimWorld {
    pub fn condense_wild_pool_slime(&mut self) -> Result<String, String> {
        let wp = self
            .cell
            .water_pool
            .clone()
            .ok_or_else(|| "No water pool in this cell".to_string())?;
        let recipe = self
            .monster_recipes
            .get("core:monster_pool_slime")
            .cloned()
            .ok_or_else(|| "Recipe 'core:monster_pool_slime' missing".to_string())?;

        for sym in recipe.cost_mg.keys() {
            if self.elements.index_of(sym).is_none() {
                return Err(format!("Unknown element '{sym}'"));
            }
        }

        self.next_monster_uid += 1;
        let ref_id = format!("wild_slime_{}", self.next_monster_uid);
        let pos = [wp.center[0] + 0.65, -0.18, wp.center[2] - 0.55];
        spawn_monster_entity(
            self,
            ref_id.clone(),
            &recipe,
            pos,
            0.0,
            recipe.max_hp,
            recipe.cost_mg.clone(),
        );
        self.push_event(
            "wild_slime_condensed",
            &ref_id,
            "A Pool Slime condensed from the Sanctuary basin",
        );
        Ok(ref_id)
    }

    pub fn apply_damage_to_monster(
        &mut self,
        ref_id: &str,
        damage: f32,
        knock_dir: [f32; 3],
    ) -> Option<MonsterHitResult> {
        let was_dazed = self.monsters.get(ref_id)?.dazed_remaining_s > 0.0;
        if was_dazed && damage > 0.0 {
            let (hit_pos, display_name) = self
                .entities
                .iter()
                .find(|e| e.ref_id == ref_id)
                .map(|e| (e.position, e.display_name.clone()))
                .unwrap_or(([0.0; 3], ref_id.to_string()));
            self.monsters.remove(ref_id);
            self.entities.retain(|e| e.ref_id != ref_id);
            self.sync_monster_aggro_combat_actors();
            self.particles.spawn_burst(
                "core:particle_arrow_poof",
                [hit_pos[0], hit_pos[1] + 0.22, hit_pos[2]],
                [0.0, 1.4, 0.0],
                36,
            );
            self.particles.spawn_burst(
                "core:particle_water_splash",
                [hit_pos[0], hit_pos[1] + 0.15, hit_pos[2]],
                [0.0, 2.2, 0.0],
                28,
            );
            self.push_event(
                "monster_defeated",
                ref_id,
                format!("{display_name} popped into mist!"),
            );
            return Some(MonsterHitResult {
                ref_id: ref_id.to_string(),
                display_name,
                pos: hit_pos,
                became_dazed: false,
                defeated: true,
                remaining_hp: 0.0,
            });
        }

        let mr = self.monsters.get_mut(ref_id)?;
        let mut became_dazed = false;
        if mr.dazed_remaining_s <= 0.0 {
            mr.hp = (mr.hp - damage.max(0.0)).max(0.0);
            if mr.hp <= 0.0 {
                mr.dazed_remaining_s = MONSTER_DAZE_DURATION_S;
                mr.jump_attack_timer_s = 0.0;
                became_dazed = true;
            }
        }
        let rem_hp = mr.hp;
        let mut hit_pos = [0.0; 3];
        let mut display_name = String::new();
        if let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == ref_id) {
            display_name = ent.display_name.clone();
            if became_dazed {
                ent.move_target = None;
                ent.route_waypoints.clear();
                ent.move_speed_mps = 0.0;
                ent.rotation_deg[0] = 0.0;
                ent.material.exotic_flux = 1.65;
                ent.scale = 0.86;
            } else {
                let half_x = self.cell.bounds_m[0] * 0.5 - 0.6;
                let half_z = self.cell.bounds_m[2] * 0.5 - 0.6;
                ent.position[0] = (ent.position[0] + knock_dir[0] * 0.35).clamp(-half_x, half_x);
                ent.position[2] = (ent.position[2] + knock_dir[2] * 0.35).clamp(-half_z, half_z);
            }
            hit_pos = ent.position;
        }
        if became_dazed {
            self.push_event(
                "monster_dazed",
                ref_id,
                format!("{display_name} is Dazed!"),
            );
        }
        Some(MonsterHitResult {
            ref_id: ref_id.to_string(),
            display_name,
            pos: hit_pos,
            became_dazed,
            defeated: false,
            remaining_hp: rem_hp,
        })
    }

    pub fn damage_monsters_in_cone(
        &mut self,
        origin: [f32; 3],
        dir: [f32; 3],
        range_m: f32,
        min_dot: f32,
        damage: f32,
    ) -> Vec<MonsterHitResult> {
        let targets: Vec<(String, [f32; 3])> = self
            .entities
            .iter()
            .filter(|e| {
                e.kind == "Monster"
                    && self
                        .monsters
                        .get(&e.ref_id)
                        .is_some_and(|m| !m.is_companion)
            })
            .filter_map(|e| {
                let dx = e.position[0] - origin[0];
                let dz = e.position[2] - origin[2];
                let d = (dx * dx + dz * dz).sqrt();
                if d <= range_m && d > 1e-4 {
                    let dot = (dx / d) * dir[0] + (dz / d) * dir[2];
                    if dot >= min_dot || d < 1.15 {
                        return Some((e.ref_id.clone(), [dx / d, 0.0, dz / d]));
                    }
                }
                None
            })
            .collect();

        let mut hits = Vec::new();
        for (rid, kdir) in targets {
            if let Some(res) = self.apply_damage_to_monster(&rid, damage, kdir) {
                hits.push(res);
            }
        }
        hits
    }

    pub fn damage_monster_near_point(
        &mut self,
        pt: [f32; 3],
        radius_m: f32,
        damage: f32,
        dir: [f32; 3],
    ) -> Option<MonsterHitResult> {
        let target = self
            .entities
            .iter()
            .filter(|e| {
                e.kind == "Monster"
                    && self
                        .monsters
                        .get(&e.ref_id)
                        .is_some_and(|m| !m.is_companion)
            })
            .filter_map(|e| {
                let dx = e.position[0] - pt[0];
                let dy = (e.position[1] + 0.30) - pt[1];
                let dz = e.position[2] - pt[2];
                let d = (dx * dx + dy * dy + dz * dz).sqrt();
                if d <= radius_m {
                    Some((d, e.ref_id.clone()))
                } else {
                    None
                }
            })
            .min_by(|a, b| a.0.total_cmp(&b.0))
            .map(|(_, rid)| rid)?;

        self.apply_damage_to_monster(&target, damage, dir)
    }

    pub fn try_spend_magic(&mut self, cost: f32) -> bool {
        if self.player_mp + 1e-4 < cost {
            return false;
        }
        self.player_mp = (self.player_mp - cost).max(0.0);
        self.player_mp_regen_delay_s = 0.85;
        true
    }

    pub fn try_spend_stamina(&mut self, cost: f32) -> bool {
        if self.player_sp + 1e-4 < cost {
            return false;
        }
        self.player_sp = (self.player_sp - cost).max(0.0);
        self.player_sp_regen_delay_s = 0.70;
        true
    }

    pub fn summon_party_companion(&mut self, slot_idx: usize) -> Result<String, String> {
        let (monster_editor_id, unit_id, display_name, hp, companion_mode, existing_ref) = {
            let slot = self
                .player_party
                .get(slot_idx)
                .ok_or_else(|| format!("Party slot {} is empty", slot_idx + 1))?;
            (
                slot.monster_editor_id.clone(),
                slot.unit_id.clone(),
                slot.display_name.clone(),
                slot.hp,
                slot.companion_mode,
                slot.summoned_ref_id.clone(),
            )
        };
        if let Some(ref existing) = existing_ref {
            if self.entities.iter().any(|e| e.ref_id == *existing) {
                if let Some(mr) = self.monsters.get_mut(existing) {
                    mr.companion_mode = companion_mode;
                }
                return Ok(existing.clone());
            }
        }
        let recipe = self
            .monster_recipes
            .get(&monster_editor_id)
            .cloned()
            .ok_or_else(|| format!("Companion recipe '{monster_editor_id}' missing"))?;
        let player_pos = self
            .entities
            .iter()
            .find(|e| e.ref_id == self.player_ref_id)
            .map(|e| e.position)
            .unwrap_or([0.0, 0.0, 2.5]);
        let ref_id = format!("companion_{}_{:02}", unit_id, slot_idx + 1);
        let grid = crate::navigation::NavGrid::from_world(
            &self.cell,
            &self.entities,
            &ref_id,
            player_pos,
            false,
        );
        let offsets = [
            [-1.30f32, -0.55f32],
            [1.30, -0.55],
            [0.0, -1.35],
            [0.0, 1.35],
            [-1.30, 0.55],
            [1.30, 0.55],
        ];
        let mut spawn_pos = [
            (player_pos[0] - 1.25).clamp(-self.cell.bounds_m[0] * 0.5 + 0.7, self.cell.bounds_m[0] * 0.5 - 0.7),
            0.14,
            (player_pos[2] - 0.45).clamp(-self.cell.bounds_m[2] * 0.5 + 0.7, self.cell.bounds_m[2] * 0.5 - 0.7),
        ];
        for [ox, oz] in offsets {
            let cx = player_pos[0] + ox;
            let cz = player_pos[2] + oz;
            if grid.is_point_clear(cx, cz, true) {
                spawn_pos = [cx, 0.14, cz];
                break;
            }
        }
        let dx = player_pos[0] - spawn_pos[0];
        let dz = player_pos[2] - spawn_pos[2];
        let yaw_deg = dx.atan2(dz).to_degrees();
        spawn_monster_entity(
            self,
            ref_id.clone(),
            &recipe,
            spawn_pos,
            yaw_deg,
            hp,
            recipe.cost_mg.clone(),
        );
        if let Some(mr) = self.monsters.get_mut(&ref_id) {
            mr.is_companion = true;
            mr.companion_mode = companion_mode;
            mr.sandbox_dwell_s = 2.0;
        }
        if let Some(slot) = self.player_party.get_mut(slot_idx) {
            slot.summoned_ref_id = Some(ref_id.clone());
        }
        self.push_event(
            "companion_summoned",
            &ref_id,
            format!("{display_name} summoned"),
        );
        Ok(ref_id)
    }

    pub fn recall_party_companion(&mut self, slot_idx: usize) -> Result<(), String> {
        let (ref_id_opt, display_name) = {
            let slot = self
                .player_party
                .get_mut(slot_idx)
                .ok_or_else(|| format!("Party slot {} is empty", slot_idx + 1))?;
            (slot.summoned_ref_id.take(), slot.display_name.clone())
        };
        if let Some(ref_id) = ref_id_opt {
            self.monsters.remove(&ref_id);
            self.entities.retain(|e| e.ref_id != ref_id);
            self.push_event(
                "companion_recalled",
                &ref_id,
                format!("{display_name} recalled"),
            );
        }
        Ok(())
    }

    pub fn cycle_party_companion_state(&mut self, slot_idx: usize) -> Result<String, String> {
        let (is_out, mode, display_name, slot_num) = {
            let slot = self
                .player_party
                .get(slot_idx)
                .ok_or_else(|| format!("Party slot {} is empty", slot_idx + 1))?;
            (
                slot.summoned_ref_id
                    .as_ref()
                    .is_some_and(|rid| self.entities.iter().any(|e| e.ref_id == *rid)),
                slot.companion_mode,
                slot.display_name.clone(),
                slot.slot,
            )
        };
        if !is_out {
            if let Some(slot) = self.player_party.get_mut(slot_idx) {
                slot.companion_mode = CompanionMode::Follow;
            }
            self.summon_party_companion(slot_idx)?;
            Ok(format!("{display_name}: Following"))
        } else if mode == CompanionMode::Follow {
            if let Some(slot) = self.player_party.get_mut(slot_idx) {
                slot.companion_mode = CompanionMode::Sandbox;
                if let Some(ref rid) = slot.summoned_ref_id {
                    if let Some(mr) = self.monsters.get_mut(rid) {
                        mr.companion_mode = CompanionMode::Sandbox;
                        mr.sandbox_dwell_s = 0.05;
                    }
                }
            }
            Ok(format!("{display_name}: Sandbox Mode"))
        } else {
            self.recall_party_companion(slot_idx)?;
            Ok(format!("Recalled {display_name} (Slot {slot_num})"))
        }
    }

    pub fn spawn_wild_monster_for_rule(
        &mut self,
        monster_id: &str,
        spawn_zone: &str,
    ) -> Result<String, String> {
        let recipe = self
            .monster_recipes
            .get(monster_id)
            .cloned()
            .ok_or_else(|| format!("Recipe '{monster_id}' missing"))?;
        for sym in recipe.cost_mg.keys() {
            if self.elements.index_of(sym).is_none() {
                return Err(format!("Unknown element '{sym}'"));
            }
        }
        let pos = if spawn_zone == "pool" {
            if let Some(wp) = &self.cell.water_pool {
                let hx = (wp.size[0] * 0.5 - 0.45).max(0.05);
                let hz = (wp.size[2] * 0.5 - 0.45).max(0.05);
                let x = crate::rng_range_f32(&mut self.rng, wp.center[0] - hx, wp.center[0] + hx);
                let z = crate::rng_range_f32(&mut self.rng, wp.center[2] - hz, wp.center[2] + hz);
                [x, -0.18, z]
            } else {
                let hx = (self.cell.bounds_m[0] * 0.5 - 0.8).max(0.1);
                let hz = (self.cell.bounds_m[2] * 0.5 - 0.8).max(0.1);
                [
                    crate::rng_range_f32(&mut self.rng, -hx, hx),
                    0.0,
                    crate::rng_range_f32(&mut self.rng, -hz, hz),
                ]
            }
        } else {
            let hx = (self.cell.bounds_m[0] * 0.5 - 0.8).max(0.1);
            let hz = (self.cell.bounds_m[2] * 0.5 - 0.8).max(0.1);
            [
                crate::rng_range_f32(&mut self.rng, -hx, hx),
                0.0,
                crate::rng_range_f32(&mut self.rng, -hz, hz),
            ]
        };
        let yaw = crate::rng_range_f32(&mut self.rng, 0.0, 360.0);
        self.next_monster_uid += 1;
        let slug = monster_id
            .split_once(':')
            .map(|(_, r)| r)
            .unwrap_or(monster_id);
        let ref_id = format!("wild_{slug}_{}", self.next_monster_uid);
        spawn_monster_entity(
            self,
            ref_id.clone(),
            &recipe,
            pos,
            yaw,
            recipe.max_hp,
            recipe.cost_mg.clone(),
        );
        self.push_event(
            "wild_monster_spawned",
            &ref_id,
            format!("{} spawned in cell", recipe.display_name),
        );
        Ok(ref_id)
    }

    pub fn sync_monster_aggro_combat_actors(&mut self) {
        if !self.cell_monster_spawns.iter().any(|(r, _)| r.aggro_companions) {
            return;
        }
        let has_hostile = self.monsters.values().any(|m| !m.is_companion);
        let npc_refs: Vec<String> = self
            .entities
            .iter()
            .filter(|e| {
                e.kind == "Actor"
                    && e.ref_id != self.player_ref_id
                    && e.controller != Some(oasis_core::records::MindController::Player)
            })
            .map(|e| e.ref_id.clone())
            .collect();
        for rid in npc_refs {
            if has_hostile {
                if !self.combat_actors.contains(&rid) {
                    self.set_actor_in_combat(&rid, true);
                }
            } else if self.combat_actors.contains(&rid) {
                self.set_actor_in_combat(&rid, false);
            }
        }
    }

    pub fn step_monsters_tick(&mut self, visitor_pos: Option<[f32; 3]>) {
        self.player_hit_flash_s = (self.player_hit_flash_s - FIXED_DT).max(0.0);
        if self.player_hit_flash_s <= 0.0 && self.player_hp < self.player_max_hp {
            self.player_hp = (self.player_hp + 3.0 * FIXED_DT).min(self.player_max_hp);
        }
        self.player_sp_regen_delay_s = (self.player_sp_regen_delay_s - FIXED_DT).max(0.0);
        if self.player_sp_regen_delay_s <= 0.0 && self.player_sp < self.player_max_sp {
            self.player_sp = (self.player_sp + 18.0 * FIXED_DT).min(self.player_max_sp);
        }
        self.player_mp_regen_delay_s = (self.player_mp_regen_delay_s - FIXED_DT).max(0.0);
        if self.player_mp_regen_delay_s <= 0.0 && self.player_mp < self.player_max_mp {
            self.player_mp = (self.player_mp + 14.0 * FIXED_DT).min(self.player_max_mp);
        }

        if !self.cell_monster_spawns.is_empty() {
            let mut due_spawns: Vec<(String, String, u32)> = Vec::new();
            for idx in 0..self.cell_monster_spawns.len() {
                self.cell_monster_spawns[idx].1 -= FIXED_DT;
                if self.cell_monster_spawns[idx].1 <= 0.0 {
                    let (min_s, max_s) = (
                        self.cell_monster_spawns[idx].0.interval_range_s[0],
                        self.cell_monster_spawns[idx].0.interval_range_s[1],
                    );
                    let next_t = crate::rng_range_f32(&mut self.rng, min_s, max_s);
                    self.cell_monster_spawns[idx].1 = next_t;
                    let rule = &self.cell_monster_spawns[idx].0;
                    due_spawns.push((
                        rule.monster_id.clone(),
                        rule.spawn_zone.clone(),
                        rule.max_alive,
                    ));
                }
            }
            for (monster_id, spawn_zone, max_alive) in due_spawns {
                let alive = self
                    .monsters
                    .values()
                    .filter(|m| !m.is_companion && m.recipe_id == monster_id)
                    .count() as u32;
                if alive < max_alive {
                    let _ = self.spawn_wild_monster_for_rule(&monster_id, &spawn_zone);
                }
            }
            self.sync_monster_aggro_combat_actors();
        } else if self.cell.water_pool.is_some() && self.tick > 300 && self.monsters.is_empty() {
            self.wild_spawn_timer_s -= FIXED_DT;
            if self.wild_spawn_timer_s <= 0.0 {
                self.wild_spawn_timer_s = 360.0 + ((self.tick % 180) as f32);
                let _ = self.condense_wild_pool_slime();
            }
        }

        if self.monsters.is_empty() {
            return;
        }

        let pool_spec = self.cell.water_pool.clone();
        let monster_ids: Vec<String> = self.monsters.keys().cloned().collect();
        let mut pending_moves: Vec<(usize, [f32; 3], MoveGait)> = Vec::new();
        let mut pending_attacks: Vec<(String, f32, [f32; 3])> = Vec::new();
        let mut recovered_events: Vec<(String, String)> = Vec::new();

        for rid in &monster_ids {
            let Some(ent_idx) = self.entities.iter().position(|e| e.ref_id == *rid) else {
                continue;
            };
            let pos = self.entities[ent_idx].position;
            let ent_display = self.entities[ent_idx].display_name.clone();
            let ent_moving = self.entities[ent_idx].move_target.is_some();
            let current_move_target = self.entities[ent_idx].move_target;
            let is_companion = self
                .monsters
                .get(rid)
                .is_some_and(|m| m.is_companion);

            if is_companion {
                let (mode, dwell_s, step_idx, bob) = {
                    let Some(mr) = self.monsters.get_mut(rid) else {
                        continue;
                    };
                    mr.hop_phase += FIXED_DT * 3.8;
                    if !ent_moving {
                        mr.sandbox_dwell_s = (mr.sandbox_dwell_s - FIXED_DT).max(0.0);
                    }
                    let bob = 0.14 + (mr.hop_phase * 0.7).sin() * 0.05;
                    (mr.companion_mode, mr.sandbox_dwell_s, mr.sandbox_step, bob)
                };
                self.entities[ent_idx].rotation_deg[0] = 0.0;
                self.entities[ent_idx].position[1] = bob;

                match mode {
                    CompanionMode::Follow => {
                        if let Some(vp) = visitor_pos {
                            let dx = vp[0] - pos[0];
                            let dz = vp[2] - pos[2];
                            let dist = (dx * dx + dz * dz).sqrt();
                            if dist > 2.1 {
                                let inv = 1.0 / dist.max(0.01);
                                let ideal = [vp[0] - dx * inv * 1.3, 0.0, vp[2] - dz * inv * 1.3];
                                let need_plan = !ent_moving
                                    || (self.tick % 18 == 0
                                        && current_move_target.is_some_and(|mt| {
                                            ((mt[0] - ideal[0]).powi(2) + (mt[2] - ideal[2]).powi(2))
                                                .sqrt()
                                                > 0.75
                                        }));
                                if need_plan {
                                    let grid = crate::navigation::NavGrid::from_world(
                                        &self.cell,
                                        &self.entities,
                                        rid,
                                        pos,
                                        false,
                                    );
                                    let goal = if grid.is_point_clear(ideal[0], ideal[2], true) {
                                        ideal
                                    } else {
                                        let mut best = [vp[0], 0.0, vp[2]];
                                        let mut best_d = f32::MAX;
                                        for [ox, oz] in [
                                            [-1.35f32, 0.0],
                                            [1.35, 0.0],
                                            [0.0, -1.35],
                                            [0.0, 1.35],
                                        ] {
                                            let cx = vp[0] + ox;
                                            let cz = vp[2] + oz;
                                            if grid.is_point_clear(cx, cz, true) {
                                                let d_cur =
                                                    ((cx - pos[0]).powi(2) + (cz - pos[2]).powi(2))
                                                        .sqrt();
                                                if d_cur < best_d {
                                                    best_d = d_cur;
                                                    best = [cx, 0.0, cz];
                                                }
                                            }
                                        }
                                        best
                                    };
                                    let gait = if dist > 4.2 {
                                        MoveGait::Run
                                    } else {
                                        MoveGait::Walk
                                    };
                                    pending_moves.push((ent_idx, goal, gait));
                                }
                                if let Some(mr) = self.monsters.get_mut(rid) {
                                    mr.sandbox_dwell_s = 3.2;
                                }
                            } else if !ent_moving {
                                if dwell_s <= 0.0 {
                                    let next_step = step_idx.wrapping_add(1);
                                    let grid = crate::navigation::NavGrid::from_world(
                                        &self.cell,
                                        &self.entities,
                                        rid,
                                        pos,
                                        false,
                                    );
                                    let mut picked = None;
                                    for k in 0..8 {
                                        let ang =
                                            ((next_step + k) % 8) as f32 * std::f32::consts::FRAC_PI_4;
                                        for rad in [2.4f32, 1.65] {
                                            let cx = vp[0] + ang.cos() * rad;
                                            let cz = vp[2] + ang.sin() * rad;
                                            if grid.is_point_clear(cx, cz, true)
                                                && ((cx - pos[0]).powi(2) + (cz - pos[2]).powi(2))
                                                    .sqrt()
                                                    > 0.9
                                            {
                                                picked = Some([cx, 0.0, cz]);
                                                break;
                                            }
                                        }
                                        if picked.is_some() {
                                            break;
                                        }
                                    }
                                    if let Some(goal) = picked {
                                        pending_moves.push((ent_idx, goal, MoveGait::Walk));
                                    }
                                    if let Some(mr) = self.monsters.get_mut(rid) {
                                        mr.sandbox_step = next_step;
                                        mr.sandbox_dwell_s = 4.0;
                                    }
                                } else if dist > 0.25 {
                                    self.entities[ent_idx].rotation_deg[1] =
                                        dx.atan2(dz).to_degrees();
                                }
                            }
                        }
                    }
                    CompanionMode::Sandbox => {
                        if !ent_moving && dwell_s <= 0.0 {
                            let next_step = step_idx.wrapping_add(1);
                            const TOWER_POIS: [[f32; 3]; 8] = [
                                [-0.625, 0.0, 3.125],
                                [5.625, 0.0, 3.125],
                                [-6.875, 0.0, 3.125],
                                [-0.625, 0.0, -3.125],
                                [5.625, 0.0, -1.875],
                                [-6.875, 0.0, -1.875],
                                [1.875, 0.0, 3.125],
                                [-2.5, 0.0, 3.125],
                            ];
                            let grid = crate::navigation::NavGrid::from_world(
                                &self.cell,
                                &self.entities,
                                rid,
                                pos,
                                false,
                            );
                            let mut chosen = None;
                            for k in 0..TOWER_POIS.len() {
                                let cand = TOWER_POIS[(next_step + k) % TOWER_POIS.len()];
                                let d_cur =
                                    ((cand[0] - pos[0]).powi(2) + (cand[2] - pos[2]).powi(2)).sqrt();
                                if d_cur >= 1.2 && grid.is_point_clear(cand[0], cand[2], true) {
                                    chosen = Some(cand);
                                    break;
                                }
                            }
                            if chosen.is_none() {
                                if let Some((cand, _)) = crate::navigation::pick_roam_point(
                                    &self.cell,
                                    &self.entities,
                                    rid,
                                    pos,
                                    6.5,
                                    next_step,
                                ) {
                                    chosen = Some(cand);
                                }
                            }
                            if let Some(goal) = chosen {
                                pending_moves.push((ent_idx, goal, MoveGait::Walk));
                            }
                            if let Some(mr) = self.monsters.get_mut(rid) {
                                mr.sandbox_step = next_step;
                                mr.sandbox_dwell_s = 4.0;
                            }
                        }
                    }
                }
                self.entities[ent_idx].rotation_quat =
                    quat_from_euler_xyz_deg(self.entities[ent_idx].rotation_deg);
                continue;
            }

            let Some(mr) = self.monsters.get_mut(rid) else {
                continue;
            };
            mr.hop_phase += FIXED_DT * 3.8;
            mr.attack_cooldown_s = (mr.attack_cooldown_s - FIXED_DT).max(0.0);

            if mr.dazed_remaining_s > 0.0 {
                mr.dazed_remaining_s = (mr.dazed_remaining_s - FIXED_DT).max(0.0);
                if mr.dazed_remaining_s <= 0.0 {
                    mr.hp = (mr.max_hp * 0.55).max(15.0);
                    self.entities[ent_idx].scale = 1.0;
                    self.entities[ent_idx].material.exotic_flux = 0.45;
                    recovered_events.push((rid.clone(), ent_display));
                }
                continue;
            }

            let recipe_species = self
                .monster_recipes
                .get(&mr.recipe_id)
                .map(|r| r.species_kind.as_str())
                .unwrap_or("slime");
            let base_y = if pool_spec.as_ref().is_some_and(|wp| {
                (pos[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                    && (pos[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
            }) {
                -0.18
            } else {
                0.0
            };
            let half_x = self.cell.bounds_m[0] * 0.5 - 0.6;
            let half_z = self.cell.bounds_m[2] * 0.5 - 0.6;
            if mr.jump_attack_timer_s > 0.0 {
                mr.jump_attack_timer_s = (mr.jump_attack_timer_s - FIXED_DT).max(0.0);
                let progress = 1.0 - (mr.jump_attack_timer_s / 0.45);
                let jump_y = 4.0 * progress * (1.0 - progress) * 0.58;
                self.entities[ent_idx].position[1] = base_y + jump_y;
                self.entities[ent_idx].rotation_deg[0] = if mr.jump_attack_timer_s > 0.01 {
                    (0.5 - progress) * -28.0
                } else {
                    0.0
                };
                let cur_p = self.entities[ent_idx].position;
                let dist_to_v = visitor_pos
                    .map(|vp| ((vp[0] - cur_p[0]).powi(2) + (vp[2] - cur_p[2]).powi(2)).sqrt())
                    .unwrap_or(99.0);
                if dist_to_v > 0.55 {
                    self.entities[ent_idx].position[0] =
                        (cur_p[0] + mr.jump_attack_dir[0] * 2.8 * FIXED_DT).clamp(-half_x, half_x);
                    self.entities[ent_idx].position[2] =
                        (cur_p[2] + mr.jump_attack_dir[1] * 2.8 * FIXED_DT).clamp(-half_z, half_z);
                }
                if progress >= 0.55 && !mr.jump_attack_hit_dealt {
                    if let Some(vp) = visitor_pos {
                        let cur_p = self.entities[ent_idx].position;
                        let dx = vp[0] - cur_p[0];
                        let dz = vp[2] - cur_p[2];
                        let hit_d = (dx * dx + dz * dz).sqrt();
                        if hit_d <= 1.45 {
                            mr.jump_attack_hit_dealt = true;
                            let inv = 1.0 / hit_d.max(0.01);
                            pending_attacks.push((
                                rid.clone(),
                                mr.attack_damage,
                                [dx * inv, 0.0, dz * inv],
                            ));
                        }
                    }
                }
            } else {
                self.entities[ent_idx].rotation_deg[0] = 0.0;
                let bob = if recipe_species == "slime" {
                    let move_amp = if ent_moving { 0.11 } else { 0.03 };
                    mr.hop_phase.sin().abs() * move_amp
                } else {
                    0.0
                };
                self.entities[ent_idx].position[1] = base_y + bob;
                if let Some(vp) = visitor_pos {
                    let dx = vp[0] - pos[0];
                    let dz = vp[2] - pos[2];
                    let dist = (dx * dx + dz * dz).sqrt();
                    if dist <= 10.0 {
                        if dist <= 2.25 && mr.attack_cooldown_s <= 0.0 {
                            let inv = 1.0 / dist.max(0.01);
                            mr.jump_attack_timer_s = 0.45;
                            mr.jump_attack_dir = [dx * inv, dz * inv];
                            mr.jump_attack_hit_dealt = false;
                            mr.attack_cooldown_s = 1.85;
                            self.entities[ent_idx].move_target = None;
                            self.entities[ent_idx].route_waypoints.clear();
                            self.entities[ent_idx].rotation_deg[1] = dx.atan2(dz).to_degrees();
                        } else if dist > 1.15 && self.tick % 36 == 0 {
                            let target_fresh = self.entities[ent_idx].move_target.is_some_and(|mt| {
                                ((mt[0] - vp[0]).powi(2) + (mt[2] - vp[2]).powi(2)).sqrt() <= 0.65
                            });
                            if !target_fresh {
                                pending_moves.push((ent_idx, vp, MoveGait::Walk));
                            }
                        }
                    }
                }
            }
            self.entities[ent_idx].rotation_quat =
                quat_from_euler_xyz_deg(self.entities[ent_idx].rotation_deg);
        }

        for (rid, disp) in recovered_events {
            self.push_event(
                "monster_recovered",
                &rid,
                format!("{disp} recovered from daze!"),
            );
        }

        for (ent_idx, goal, gait) in pending_moves {
            let in_pool_goal = pool_spec.as_ref().is_some_and(|wp| {
                (goal[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                    && (goal[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
            });
            self.plan_entity_move(ent_idx, goal, gait, in_pool_goal);
        }

        for (attacker, dmg, dir) in pending_attacks {
            let mut eff_dmg = dmg;
            if self.player_block_mitigation > 0.01 && self.try_spend_stamina(10.0) {
                eff_dmg *= (1.0 - self.player_block_mitigation).clamp(0.15, 1.0);
                if let Some(ae) = self.entities.iter_mut().find(|e| e.ref_id == attacker) {
                    let half_x = self.cell.bounds_m[0] * 0.5 - 0.6;
                    let half_z = self.cell.bounds_m[2] * 0.5 - 0.6;
                    ae.position[0] = (ae.position[0] - dir[0] * 0.55).clamp(-half_x, half_x);
                    ae.position[2] = (ae.position[2] - dir[2] * 0.55).clamp(-half_z, half_z);
                }
            }
            self.player_hp = (self.player_hp - eff_dmg).max(10.0);
            self.player_hit_flash_s = 0.45;
            let player_id = self.player_ref_id.clone();
            self.push_event(
                "visitor_hit",
                &player_id,
                format!("Pool Slime struck Visitor (-{:.0} HP)", eff_dmg),
            );
        }
    }
}

