use crate::{synthesize_material_from_parts, MaterialGpuState, MoveGait, SimEntity, SimWorld, FIXED_DT};
use oasis_core::form_id::FormId;
use oasis_core::pools::PoolBucket;
use oasis_core::records::ConsumableKind;
use oasis_core::skeleton::quat_from_euler_xyz_deg;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const MAX_PARTY_SIZE: usize = 6;
pub const MAX_SUMMONED_PARTY: usize = 3;
pub const MONSTER_DAZE_DURATION_S: f32 = 12.0;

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
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum MonsterAllegiance {
    Party { party_uid: u32 },
    Wild,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HeldConsumableStack {
    pub item_id: String,
    pub display_name: String,
    pub kind: ConsumableKind,
    pub count: u32,
    pub max_stack: u32,
    pub magnitude: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PartyMonster {
    pub uid: u32,
    pub recipe_id: String,
    pub display_name: String,
    pub species_kind: String,
    pub accent_hex: String,
    pub hp: f32,
    pub max_hp: f32,
    pub attack_damage: f32,
    pub bound_mg: BTreeMap<String, u64>,
    pub summoned_ref_id: Option<String>,
    #[serde(default)]
    pub held_item: Option<HeldConsumableStack>,
    #[serde(default)]
    pub known_spells: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonsterRuntime {
    pub recipe_id: String,
    pub allegiance: MonsterAllegiance,
    pub hp: f32,
    pub max_hp: f32,
    pub attack_damage: f32,
    pub dazed_remaining_s: f32,
    pub attack_cooldown_s: f32,
    pub hop_phase: f32,
    pub initial_total_mg: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SiphonSource {
    Entity(String),
}

#[derive(Debug, Clone, Default)]
pub struct SiphonTickOutcome {
    pub gained_mg: BTreeMap<String, u64>,
    pub total_gained_mg: u64,
    pub depleted_ref_id: Option<String>,
    pub source_label: String,
}

#[derive(Debug, Clone, Default)]
pub struct MonsterHitResult {
    pub ref_id: String,
    pub display_name: String,
    pub pos: [f32; 3],
    pub became_dazed: bool,
    pub remaining_hp: f32,
}

impl MonsterRecipeDef {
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
    ) -> Self {
        let (cost_mg, mut material, mass_kg, volume_m3) =
            synthesize_material_from_parts(parts, elements, ambient_temp_k);
        if species_kind == "wisp" {
            material.exotic_flux = material.exotic_flux.max(2.2);
            material.temperature_k = 680.0;
        } else if species_kind == "slime" {
            material.exotic_flux = material.exotic_flux.max(0.45);
            material.subsurface = 0.65;
        }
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
        }
    }
}

fn spawn_monster_entity(
    world: &mut SimWorld,
    ref_id: String,
    recipe: &MonsterRecipeDef,
    position: [f32; 3],
    yaw_deg: f32,
    allegiance: MonsterAllegiance,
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
    let initial_total_mg: u64 = comp_mg.values().copied().sum();
    let mut mat = recipe.material;
    if matches!(allegiance, MonsterAllegiance::Wild) {
        mat.base_albedo_rgb = [
            (mat.base_albedo_rgb[0] * 0.85 + 0.12).min(1.0),
            (mat.base_albedo_rgb[1] * 0.82).min(1.0),
            (mat.base_albedo_rgb[2] * 0.90).min(1.0),
        ];
    }
    let rot_deg = [0.0, yaw_deg, 0.0];
    let ent = SimEntity {
        entity_id,
        ref_id: ref_id.clone(),
        base_editor_id: recipe.editor_id.clone(),
        form_id: recipe.form_id,
        display_name: match allegiance {
            MonsterAllegiance::Party { .. } => recipe.display_name.clone(),
            MonsterAllegiance::Wild => format!("Wild {}", recipe.display_name),
        },
        kind: "Monster".to_string(),
        mesh_archetype: recipe.species_kind.clone(),
        mesh_path: Some(recipe.mesh_path.clone()),
        skeleton_path: None,
        body_meshes: BTreeMap::new(),
        anim_rules_path: None,
        sex: None,
        body_morphs: Default::default(),
        skin_albedo_path: None,
        skin_normal_path: None,
        skin_sss_path: None,
        diffuse_map: None,
        normal_map: None,
        pbr_map: None,
        emissive_map: None,
        position,
        rotation_deg: rot_deg,
        rotation_quat: quat_from_euler_xyz_deg(rot_deg),
        mass_kg: recipe.mass_kg,
        volume_m3: recipe.volume_m3,
        dimensions_m: recipe.dimensions_m,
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
        walk_surface: None,
        material: mat,
    };
    world.entities.push(ent);
    world.monsters.insert(
        ref_id,
        MonsterRuntime {
            recipe_id: recipe.editor_id.clone(),
            allegiance,
            hp,
            max_hp: recipe.max_hp,
            attack_damage: recipe.attack_damage,
            dazed_remaining_s: 0.0,
            attack_cooldown_s: 0.5,
            hop_phase: 0.0,
            initial_total_mg: initial_total_mg.max(1),
        },
    );
}

fn transfer_composition_portion(
    comp: &mut BTreeMap<String, u64>,
    max_total_mg: u64,
    out_gained: &mut BTreeMap<String, u64>,
) -> u64 {
    let total_rem: u64 = comp.values().copied().sum();
    if total_rem == 0 || max_total_mg == 0 {
        return 0;
    }
    let take_total = total_rem.min(max_total_mg);
    let mut moved: u64 = 0;
    let keys: Vec<String> = comp.keys().cloned().collect();
    for (i, sym) in keys.iter().enumerate() {
        let cur = comp.get(sym).copied().unwrap_or(0);
        if cur == 0 {
            continue;
        }
        let share = if i + 1 == keys.len() || take_total == total_rem {
            (take_total.saturating_sub(moved)).min(cur)
        } else {
            (((cur as u128) * (take_total as u128)) / (total_rem as u128)) as u64
        };
        let actual = share.max(if moved < take_total { 1 } else { 0 }).min(cur);
        if actual > 0 {
            comp.insert(sym.clone(), cur - actual);
            *out_gained.entry(sym.clone()).or_insert(0) += actual;
            moved += actual;
        }
    }
    comp.retain(|_, v| *v > 0);
    moved
}

impl SimWorld {
    pub fn summoned_party_count(&self) -> usize {
        self.party
            .iter()
            .filter(|m| m.summoned_ref_id.is_some())
            .count()
    }

    pub fn siphon_target(
        &mut self,
        source: SiphonSource,
        dt: f32,
    ) -> Result<SiphonTickOutcome, String> {
        let dt = dt.clamp(0.001, 0.1);
        let mut outcome = SiphonTickOutcome::default();

        match source {
            SiphonSource::Entity(ref_id) => {
                let ent_idx = self
                    .entities
                    .iter()
                    .position(|e| e.ref_id == ref_id)
                    .ok_or_else(|| format!("Target '{ref_id}' is no longer present"))?;
                let kind = self.entities[ent_idx].kind.clone();
                let display_name = self.entities[ent_idx].display_name.clone();
                outcome.source_label = display_name.clone();

                if kind == "Monster" {
                    let mr = self
                        .monsters
                        .get(&ref_id)
                        .ok_or_else(|| "Monster runtime missing".to_string())?;
                    match mr.allegiance {
                        MonsterAllegiance::Party { .. } => {
                            return Err("Recall companions from Social [O]".to_string());
                        }
                        MonsterAllegiance::Wild if mr.dazed_remaining_s <= 0.0 => {
                            return Err("Daze wild monster first before siphoning".to_string());
                        }
                        MonsterAllegiance::Wild => {}
                    }
                    let budget = ((2_100_000.0 * dt).round() as u64).max(1_000);
                    let mut gained = BTreeMap::new();
                    let moved = transfer_composition_portion(
                        &mut self.entities[ent_idx].composition_mg,
                        budget,
                        &mut gained,
                    );
                    for (sym, mg) in &gained {
                        *self.player_elements_mg.entry(sym.clone()).or_insert(0) += mg;
                    }
                    let rem: u64 = self.entities[ent_idx].composition_mg.values().copied().sum();
                    let init_mg = self
                        .monsters
                        .get(&ref_id)
                        .map(|m| m.initial_total_mg)
                        .unwrap_or(1)
                        .max(1);
                    self.entities[ent_idx].scale =
                        ((rem as f32 / init_mg as f32).cbrt()).clamp(0.24, 1.0);
                    outcome.gained_mg = gained;
                    outcome.total_gained_mg = moved;
                    if rem == 0 {
                        self.entities.remove(ent_idx);
                        self.monsters.remove(&ref_id);
                        outcome.depleted_ref_id = Some(ref_id.clone());
                        self.push_event(
                            "monster_siphoned",
                            &ref_id,
                            format!("Siphoned {display_name} into Elements"),
                        );
                    }
                    return Ok(outcome);
                }

                if kind != "MineralDeposit" {
                    return Err("Only dazed monsters and mineral deposits can be siphoned".to_string());
                }

                // Mineral Deposit (Build -> Bound)
                let budget = ((2_400_000.0 * dt).round() as u64).max(1_000);
                let mut gained = BTreeMap::new();
                let moved = transfer_composition_portion(
                    &mut self.entities[ent_idx].composition_mg,
                    budget,
                    &mut gained,
                );
                for (sym, mg) in &gained {
                    if let Some(el_idx) = self.elements.index_of(sym) {
                        self.pools
                            .transfer(
                                el_idx,
                                PoolBucket::Build,
                                PoolBucket::Bound,
                                *mg,
                                &format!("siphon_mineral:{ref_id}"),
                            )
                            .map_err(|e| e.to_string())?;
                    }
                    *self.player_elements_mg.entry(sym.clone()).or_insert(0) += mg;
                }
                let rem: u64 = self.entities[ent_idx].composition_mg.values().copied().sum();
                let init_mg = self
                    .prop_initial_mg
                    .get(&ref_id)
                    .copied()
                    .unwrap_or(rem.max(1))
                    .max(1);
                self.entities[ent_idx].scale =
                    ((rem as f32 / init_mg as f32).cbrt()).clamp(0.25, 1.0);
                outcome.gained_mg = gained;
                outcome.total_gained_mg = moved;
                if rem == 0 {
                    self.entities.remove(ent_idx);
                    self.lights.retain(|l| l.source_ref_id != ref_id);
                    outcome.depleted_ref_id = Some(ref_id.clone());
                    self.push_event(
                        "mineral_siphoned",
                        &ref_id,
                        format!("Siphoned {display_name} into Elements"),
                    );
                }
            }
        }

        Ok(outcome)
    }

    pub fn synthesize_party_monster(&mut self, recipe_id: &str) -> Result<u32, String> {
        if self.party.len() >= MAX_PARTY_SIZE {
            return Err(format!("Party is full ({MAX_PARTY_SIZE}/{MAX_PARTY_SIZE})"));
        }
        let recipe = self
            .monster_recipes
            .get(recipe_id)
            .cloned()
            .ok_or_else(|| format!("Unknown monster recipe '{recipe_id}'"))?;

        for (sym, &need_mg) in &recipe.cost_mg {
            let have_mg = self.player_elements_mg.get(sym).copied().unwrap_or(0);
            if have_mg < need_mg {
                return Err(format!(
                    "Need {:.1}g {} (have {:.1}g)",
                    need_mg as f32 / 1000.0,
                    sym,
                    have_mg as f32 / 1000.0
                ));
            }
        }

        for (sym, &need_mg) in &recipe.cost_mg {
            let have = self.player_elements_mg.get(sym).copied().unwrap_or(0);
            let left = have.saturating_sub(need_mg);
            if left == 0 {
                self.player_elements_mg.remove(sym);
            } else {
                self.player_elements_mg.insert(sym.clone(), left);
            }
        }

        self.next_monster_uid += 1;
        let uid = self.next_monster_uid;
        self.party.push(PartyMonster {
            uid,
            recipe_id: recipe.editor_id.clone(),
            display_name: recipe.display_name.clone(),
            species_kind: recipe.species_kind.clone(),
            accent_hex: recipe.accent_hex.clone(),
            hp: recipe.max_hp,
            max_hp: recipe.max_hp,
            attack_damage: recipe.attack_damage,
            bound_mg: recipe.cost_mg.clone(),
            summoned_ref_id: None,
            held_item: None,
            known_spells: Vec::new(),
        });

        self.push_event(
            "monster_synthesized",
            &recipe.editor_id,
            format!("Synthesized {} (#{uid}) into Party", recipe.display_name),
        );

        if self.summoned_party_count() < MAX_SUMMONED_PARTY {
            let visitor_pos = self
                .entities
                .iter()
                .find(|e| e.ref_id == "visitor_01")
                .map(|e| e.position)
                .unwrap_or([0.0, 0.0, 4.2]);
            let _ = self.toggle_summon_party_monster(uid, visitor_pos);
        }

        Ok(uid)
    }

    pub fn give_party_monster_item(
        &mut self,
        party_uid: u32,
        stack: HeldConsumableStack,
    ) -> Result<u32, String> {
        let pm = self
            .party
            .iter_mut()
            .find(|p| p.uid == party_uid)
            .ok_or_else(|| format!("Party monster #{party_uid} not found"))?;
        match &mut pm.held_item {
            Some(existing) if existing.item_id == stack.item_id => {
                if existing.count >= existing.max_stack {
                    return Err(format!(
                        "{} already holds max stack ({}) of {}",
                        pm.display_name, existing.max_stack, existing.display_name
                    ));
                }
                existing.count = (existing.count + stack.count).min(existing.max_stack);
                Ok(existing.count)
            }
            Some(existing) => Err(format!(
                "{} is already holding {} (x{})",
                pm.display_name, existing.display_name, existing.count
            )),
            None => {
                let c = stack.count.min(stack.max_stack.max(1));
                pm.held_item = Some(HeldConsumableStack { count: c, ..stack });
                Ok(c)
            }
        }
    }

    pub fn teach_party_monster_spell(
        &mut self,
        party_uid: u32,
        spell_id: &str,
    ) -> Result<(), String> {
        let pm = self
            .party
            .iter_mut()
            .find(|p| p.uid == party_uid)
            .ok_or_else(|| format!("Party monster #{party_uid} not found"))?;
        if pm.known_spells.iter().any(|s| s == spell_id) {
            return Err(format!("{} already knows {}", pm.display_name, spell_id));
        }
        pm.known_spells.push(spell_id.to_string());
        Ok(())
    }

    pub fn toggle_summon_party_monster(
        &mut self,
        party_uid: u32,
        near_pos: [f32; 3],
    ) -> Result<bool, String> {
        let p_idx = self
            .party
            .iter()
            .position(|m| m.uid == party_uid)
            .ok_or_else(|| format!("Party monster #{party_uid} not found"))?;

        if let Some(ref_id) = self.party[p_idx].summoned_ref_id.take() {
            if let Some(mr) = self.monsters.remove(&ref_id) {
                self.party[p_idx].hp = mr.hp.max(1.0);
            }
            self.entities.retain(|e| e.ref_id != ref_id);
            return Ok(false);
        }

        if self.summoned_party_count() >= MAX_SUMMONED_PARTY {
            return Err(format!(
                "Max {MAX_SUMMONED_PARTY} companions can be summoned at once"
            ));
        }

        let pm = self.party[p_idx].clone();
        let recipe = self
            .monster_recipes
            .get(&pm.recipe_id)
            .cloned()
            .ok_or_else(|| format!("Missing recipe '{}'", pm.recipe_id))?;

        let slot = self.summoned_party_count() as f32;
        let angle = (slot * 2.1) + 0.6;
        let half_x = (self.cell.bounds_m[0] * 0.5 - 0.8).max(2.0);
        let half_z = (self.cell.bounds_m[2] * 0.5 - 0.8).max(2.0);
        let sx = (near_pos[0] + angle.cos() * 1.45).clamp(-half_x, half_x);
        let sz = (near_pos[2] + angle.sin() * 1.45).clamp(-half_z, half_z);
        let ref_id = format!("party_monster_{}", pm.uid);

        spawn_monster_entity(
            self,
            ref_id.clone(),
            &recipe,
            [sx, 0.0, sz],
            180.0,
            MonsterAllegiance::Party { party_uid: pm.uid },
            pm.hp.max(1.0),
            pm.bound_mg.clone(),
        );
        self.party[p_idx].summoned_ref_id = Some(ref_id);
        Ok(true)
    }

    pub fn release_party_monster(
        &mut self,
        party_uid: u32,
    ) -> Result<BTreeMap<String, u64>, String> {
        let p_idx = self
            .party
            .iter()
            .position(|m| m.uid == party_uid)
            .ok_or_else(|| format!("Party monster #{party_uid} not found"))?;
        let pm = self.party.remove(p_idx);
        if let Some(ref_id) = pm.summoned_ref_id {
            self.monsters.remove(&ref_id);
            self.entities.retain(|e| e.ref_id != ref_id);
        }
        for (sym, &mg) in &pm.bound_mg {
            *self.player_elements_mg.entry(sym.clone()).or_insert(0) += mg;
        }
        self.push_event(
            "monster_released",
            &pm.recipe_id,
            format!("Released {} back into Elements", pm.display_name),
        );
        Ok(pm.bound_mg)
    }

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

        for (sym, &need_mg) in &recipe.cost_mg {
            let Some(el_idx) = self.elements.index_of(sym) else {
                return Err(format!("Unknown element '{sym}'"));
            };
            if self.pools.buckets_mg[PoolBucket::Ambient as usize][el_idx] < need_mg {
                return Err(format!("Ambient pool lacks enough {sym}"));
            }
        }
        for (sym, &need_mg) in &recipe.cost_mg {
            if let Some(el_idx) = self.elements.index_of(sym) {
                self.pools
                    .transfer(
                        el_idx,
                        PoolBucket::Ambient,
                        PoolBucket::Bound,
                        need_mg,
                        "condense_pool_slime",
                    )
                    .map_err(|e| e.to_string())?;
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
            MonsterAllegiance::Wild,
            recipe.max_hp,
            recipe.cost_mg.clone(),
        );
        self.push_event(
            "wild_slime_condensed",
            &ref_id,
            "A wild Pool Slime condensed from the Sanctuary basin",
        );
        Ok(ref_id)
    }

    pub fn apply_damage_to_monster(
        &mut self,
        ref_id: &str,
        damage: f32,
        knock_dir: [f32; 3],
    ) -> Option<MonsterHitResult> {
        let mr = self.monsters.get_mut(ref_id)?;
        if !matches!(mr.allegiance, MonsterAllegiance::Wild) {
            return None;
        }
        let mut became_dazed = false;
        if mr.dazed_remaining_s <= 0.0 {
            mr.hp = (mr.hp - damage.max(0.0)).max(0.0);
            if mr.hp <= 0.0 {
                mr.dazed_remaining_s = MONSTER_DAZE_DURATION_S;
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
                format!("{display_name} is Dazed — Hold [E] to Siphon!"),
            );
        }
        Some(MonsterHitResult {
            ref_id: ref_id.to_string(),
            display_name,
            pos: hit_pos,
            became_dazed,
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
                        .is_some_and(|m| matches!(m.allegiance, MonsterAllegiance::Wild))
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
                        .is_some_and(|m| matches!(m.allegiance, MonsterAllegiance::Wild))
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

        let wild_count = self
            .monsters
            .values()
            .filter(|m| matches!(m.allegiance, MonsterAllegiance::Wild))
            .count();

        if self.cell.water_pool.is_some() && self.tick > 300 && wild_count == 0 {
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
        let active_wild_positions: Vec<(String, [f32; 3])> = self
            .entities
            .iter()
            .filter(|e| {
                e.kind == "Monster"
                    && self.monsters.get(&e.ref_id).is_some_and(|wm| {
                        matches!(wm.allegiance, MonsterAllegiance::Wild)
                            && wm.dazed_remaining_s <= 0.0
                    })
            })
            .map(|e| (e.ref_id.clone(), e.position))
            .collect();
        let active_party_positions: Vec<(String, [f32; 3])> = self
            .entities
            .iter()
            .filter(|e| {
                e.kind == "Monster"
                    && self
                        .monsters
                        .get(&e.ref_id)
                        .is_some_and(|pm| matches!(pm.allegiance, MonsterAllegiance::Party { .. }))
            })
            .map(|e| (e.ref_id.clone(), e.position))
            .collect();

        let mut pending_moves: Vec<(usize, [f32; 3], MoveGait)> = Vec::new();
        let mut pending_attacks: Vec<(String, String, f32, [f32; 3])> = Vec::new();
        let mut pending_recall: Vec<u32> = Vec::new();
        let mut recovered_events: Vec<(String, String)> = Vec::new();

        for rid in &monster_ids {
            let Some(ent_idx) = self.entities.iter().position(|e| e.ref_id == *rid) else {
                continue;
            };
            let pos = self.entities[ent_idx].position;
            let ent_display = self.entities[ent_idx].display_name.clone();
            let ent_moving = self.entities[ent_idx].move_target.is_some();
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
            let bob = match recipe_species {
                "wisp" => 0.48 + (mr.hop_phase * 0.85).sin() * 0.10,
                "slime" => {
                    let move_amp = if ent_moving { 0.11 } else { 0.03 };
                    mr.hop_phase.sin().abs() * move_amp
                }
                _ => 0.0,
            };
            self.entities[ent_idx].position[1] = base_y + bob;
            self.entities[ent_idx].rotation_quat =
                quat_from_euler_xyz_deg(self.entities[ent_idx].rotation_deg);

            match mr.allegiance {
                MonsterAllegiance::Party { party_uid } => {
                    let mut bonus_poison_dmg = 0.0f32;
                    if let Some(pm) = self.party.iter_mut().find(|p| p.uid == party_uid) {
                        if mr.hp < mr.max_hp * 0.40 {
                            if let Some(held) = pm.held_item.as_mut() {
                                if held.kind == ConsumableKind::Potion && held.count > 0 {
                                    held.count -= 1;
                                    mr.hp = (mr.hp + held.magnitude).min(mr.max_hp);
                                    if held.count == 0 {
                                        pm.held_item = None;
                                    }
                                }
                            }
                        }
                        pm.hp = mr.hp;
                    }
                    let wild_target = active_wild_positions
                        .iter()
                        .filter_map(|(trid, tpos)| {
                            let dx = tpos[0] - pos[0];
                            let dz = tpos[2] - pos[2];
                            let d = (dx * dx + dz * dz).sqrt();
                            if d <= 10.5 {
                                Some((d, trid.clone(), *tpos, [dx, 0.0, dz]))
                            } else {
                                None
                            }
                        })
                        .min_by(|a, b| a.0.total_cmp(&b.0));

                    if let Some((dist, target_rid, target_pos, delta)) = wild_target {
                        if dist <= 1.35 && mr.attack_cooldown_s <= 0.0 {
                            mr.attack_cooldown_s = 1.10;
                            if let Some(pm) = self.party.iter_mut().find(|p| p.uid == party_uid) {
                                if let Some(held) = pm.held_item.as_mut() {
                                    if held.kind == ConsumableKind::Poison && held.count > 0 {
                                        let h = self
                                            .tick
                                            .wrapping_mul(6364136223846793005)
                                            .wrapping_add((party_uid as u64).rotate_left(19))
                                            .wrapping_add(ent_idx as u64);
                                        let roll = ((h >> 40) as f32) / ((1u64 << 24) as f32);
                                        if roll < 0.40 {
                                            held.count -= 1;
                                            bonus_poison_dmg = held.magnitude;
                                            if held.count == 0 {
                                                pm.held_item = None;
                                            }
                                        }
                                    }
                                }
                            }
                            let inv = 1.0 / dist.max(0.01);
                            pending_attacks.push((
                                rid.clone(),
                                target_rid,
                                mr.attack_damage + bonus_poison_dmg,
                                [delta[0] * inv, 0.0, delta[2] * inv],
                            ));
                        } else if dist > 1.15 && self.tick % 12 == 0 {
                            pending_moves.push((ent_idx, target_pos, MoveGait::Run));
                        }
                    } else {
                        mr.hp = (mr.hp + 1.8 * FIXED_DT).min(mr.max_hp);
                        if let Some(vp) = visitor_pos {
                            let angle = (party_uid as f32) * 2.1;
                            let form_pos = [
                                (vp[0] + angle.cos() * 1.85).clamp(-6.2, 6.2),
                                0.0,
                                (vp[2] + angle.sin() * 1.85).clamp(-6.2, 6.2),
                            ];
                            let d = ((form_pos[0] - pos[0]).powi(2)
                                + (form_pos[2] - pos[2]).powi(2))
                            .sqrt();
                            if d > 1.1 && self.tick % 18 == 0 {
                                pending_moves.push((ent_idx, form_pos, MoveGait::Walk));
                            }
                        }
                    }
                }
                MonsterAllegiance::Wild => {
                    let party_target = active_party_positions
                        .iter()
                        .filter_map(|(trid, tpos)| {
                            let dx = tpos[0] - pos[0];
                            let dz = tpos[2] - pos[2];
                            let d = (dx * dx + dz * dz).sqrt();
                            if d <= 8.5 {
                                Some((d, trid.clone(), *tpos, [dx, 0.0, dz]))
                            } else {
                                None
                            }
                        })
                        .min_by(|a, b| a.0.total_cmp(&b.0));

                    let target = if let Some(pt) = party_target {
                        Some(pt)
                    } else if let Some(vp) = visitor_pos {
                        let dx = vp[0] - pos[0];
                        let dz = vp[2] - pos[2];
                        let d = (dx * dx + dz * dz).sqrt();
                        if d <= 10.0 {
                            Some((d, "visitor_01".to_string(), vp, [dx, 0.0, dz]))
                        } else {
                            None
                        }
                    } else {
                        None
                    };

                    if let Some((dist, target_rid, target_pos, delta)) = target {
                        if dist <= 1.35 && mr.attack_cooldown_s <= 0.0 {
                            mr.attack_cooldown_s = 1.55;
                            let inv = 1.0 / dist.max(0.01);
                            pending_attacks.push((
                                rid.clone(),
                                target_rid,
                                mr.attack_damage,
                                [delta[0] * inv, 0.0, delta[2] * inv],
                            ));
                        } else if dist > 1.15 && self.tick % 14 == 0 {
                            pending_moves.push((ent_idx, target_pos, MoveGait::Walk));
                        }
                    }
                }
            }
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

        for (attacker, target_rid, dmg, dir) in pending_attacks {
            if target_rid == "visitor_01" {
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
                self.push_event(
                    "visitor_hit",
                    "visitor_01",
                    format!("Wild monster struck Visitor (-{:.0} HP)", eff_dmg),
                );
            } else if let Some(target_mr) = self.monsters.get_mut(&target_rid) {
                match target_mr.allegiance {
                    MonsterAllegiance::Wild => {
                        let _ = self.apply_damage_to_monster(&target_rid, dmg, dir);
                    }
                    MonsterAllegiance::Party { party_uid } => {
                        target_mr.hp = (target_mr.hp - dmg).max(0.0);
                        if target_mr.hp <= 0.0 {
                            pending_recall.push(party_uid);
                        }
                    }
                }
            }
        }

        let mut retreat_events = Vec::new();
        for uid in pending_recall {
            if let Some(pm) = self.party.iter_mut().find(|p| p.uid == uid) {
                pm.hp = 1.0;
                if let Some(rid) = pm.summoned_ref_id.take() {
                    self.monsters.remove(&rid);
                    self.entities.retain(|e| e.ref_id != rid);
                    retreat_events.push((rid, pm.display_name.clone()));
                }
            }
        }
        for (rid, dname) in retreat_events {
            self.push_event(
                "companion_recalled",
                &rid,
                format!("{dname} retreated to Party at 1 HP"),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use oasis_core::opak::OpakArchive;
    use std::path::Path;

    fn load_test_world() -> SimWorld {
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
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let tmp_opak = std::env::temp_dir().join(format!("oasis_sim_monsters_{nanos}.opak"));
        let rep = forge_pack::build_opak(&loadorder, &tmp_opak);
        assert!(rep.ok, "build_opak failed: {:?}", rep.validation.errors);
        let opak = OpakArchive::open_mmap(&tmp_opak).unwrap();
        let _ = std::fs::remove_file(&tmp_opak);
        SimWorld::from_archive(&opak, "sanctuary:cell_sanctuary_pool", 42).unwrap()
    }

    #[test]
    fn equivalent_exchange_siphon_synth_combat_daze_release_conserves_all_pools() {
        let mut world = load_test_world();
        assert!(world.pools.audit().all_conserved);

        // 1. Living actors, architecture, and regular furniture/props must reject siphon
        assert!(world
            .siphon_target(SiphonSource::Entity("sebile_01".to_string()), 0.5)
            .is_err());
        assert!(world
            .siphon_target(
                SiphonSource::Entity("door_interior_castle".to_string()),
                0.5
            )
            .is_err());
        assert!(world
            .siphon_target(SiphonSource::Entity("cushion_north".to_string()), 0.5)
            .is_err());

        // 2. Condense wild Pool Slimes, reject siphon while active, daze & siphon into Elements
        for _ in 0..4 {
            let wild_id = world.condense_wild_pool_slime().unwrap();
            assert!(world
                .siphon_target(SiphonSource::Entity(wild_id.clone()), 0.05)
                .is_err());
            let hit = world
                .apply_damage_to_monster(&wild_id, 120.0, [1.0, 0.0, 0.0])
                .unwrap();
            assert!(hit.became_dazed);
            for _ in 0..60 {
                if !world.monsters.contains_key(&wild_id) {
                    break;
                }
                world
                    .siphon_target(SiphonSource::Entity(wild_id.clone()), 0.05)
                    .unwrap();
            }
            assert!(!world.monsters.contains_key(&wild_id));
        }
        assert!(world.pools.audit().all_conserved);
        assert_eq!(world.pools.audit().total_delta_mg, 0);

        // 3. Synthesize 4 Pool Slimes & verify max 3 summoned cap
        let u1 = world
            .synthesize_party_monster("core:monster_pool_slime")
            .unwrap();
        let u2 = world
            .synthesize_party_monster("core:monster_pool_slime")
            .unwrap();
        let u3 = world
            .synthesize_party_monster("core:monster_pool_slime")
            .unwrap();
        let u4 = world
            .synthesize_party_monster("core:monster_pool_slime")
            .unwrap();
        assert_eq!(world.party.len(), 4);
        assert_eq!(world.summoned_party_count(), 3);
        assert!(world
            .toggle_summon_party_monster(u4, [0.0, 0.0, 4.0])
            .is_err());
        assert!(world.pools.audit().all_conserved);

        // 4. Release Party monsters back into Elements (100% conserved)
        world.release_party_monster(u1).unwrap();
        world.release_party_monster(u2).unwrap();
        world.release_party_monster(u3).unwrap();
        world.release_party_monster(u4).unwrap();
        assert_eq!(world.party.len(), 0);
        let audit = world.pools.audit();
        assert!(audit.all_conserved);
        assert_eq!(audit.total_delta_mg, 0);
    }
}
