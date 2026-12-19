use oasis_core::scripts::{derive_script_header, hash_script_source, ScriptAsset, ScriptHeader};
use rhai::{Dynamic, Engine, EvalAltResult, Position, Scope, AST};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, PartialEq)]
pub struct ScriptWrite {
    pub field: String,
    pub target: Option<String>,
    pub value: Value,
}

#[derive(Clone)]
pub struct ScriptContext {
    header: Arc<ScriptHeader>,
    params: Arc<BTreeMap<String, Value>>,
    snapshot: Arc<BTreeMap<(String, Option<String>), Value>>,
    pending_writes: Arc<Mutex<Vec<ScriptWrite>>>,
}

impl ScriptContext {
    fn new(
        header: Arc<ScriptHeader>,
        params: BTreeMap<String, Value>,
        snapshot: BTreeMap<(String, Option<String>), Value>,
    ) -> Self {
        Self {
            header,
            params: Arc::new(params),
            snapshot: Arc::new(snapshot),
            pending_writes: Arc::new(Mutex::new(Vec::new())),
        }
    }

    fn take_writes(&self) -> Vec<ScriptWrite> {
        std::mem::take(&mut *self.pending_writes.lock().expect("script writes lock"))
    }

    fn push_write(&self, field: &str, target: Option<String>, value: Value) {
        self.pending_writes
            .lock()
            .expect("script writes lock")
            .push(ScriptWrite {
                field: field.to_string(),
                target,
                value,
            });
    }

    fn to_json(value: &Dynamic) -> Result<Value, Box<EvalAltResult>> {
        rhai::serde::from_dynamic(value).map_err(|e| {
            Box::new(EvalAltResult::ErrorRuntime(
                format!("Failed to convert script value: {e}").into(),
                Position::NONE,
            ))
        })
    }

    fn to_f64(value: &Dynamic) -> Result<f64, Box<EvalAltResult>> {
        if let Ok(v) = value.as_float() {
            return Ok(v as f64);
        }
        if let Ok(v) = value.as_int() {
            return Ok(v as f64);
        }
        Self::to_json(value)?
            .as_f64()
            .ok_or_else(|| {
                Box::new(EvalAltResult::ErrorRuntime(
                    "Expected numeric value".into(),
                    Position::NONE,
                ))
            })
    }

    fn param(&mut self, key: &str) -> Result<Dynamic, Box<EvalAltResult>> {
        let val = self.params.get(key).cloned().unwrap_or(Value::Null);
        rhai::serde::to_dynamic(&val).map_err(|e| {
            Box::new(EvalAltResult::ErrorRuntime(
                format!("Failed to convert param '{key}': {e}").into(),
                Position::NONE,
            ))
        })
    }

    fn param_or(&mut self, key: &str, default: Dynamic) -> Result<Dynamic, Box<EvalAltResult>> {
        match self.params.get(key) {
            Some(val) if !val.is_null() => rhai::serde::to_dynamic(val).map_err(|e| {
                Box::new(EvalAltResult::ErrorRuntime(
                    format!("Failed to convert param '{key}': {e}").into(),
                    Position::NONE,
                ))
            }),
            _ => Ok(default),
        }
    }

    fn get_field(&mut self, field: &str) -> Result<Dynamic, Box<EvalAltResult>> {
        self.get_target_field(field, None)
    }

    fn get_target(&mut self, field: &str, target: &str) -> Result<Dynamic, Box<EvalAltResult>> {
        self.get_target_field(field, Some(target.to_string()))
    }

    fn get_target_field(
        &self,
        field: &str,
        target: Option<String>,
    ) -> Result<Dynamic, Box<EvalAltResult>> {
        let val = self
            .snapshot
            .get(&(field.to_string(), target))
            .cloned()
            .unwrap_or(Value::Null);
        rhai::serde::to_dynamic(&val).map_err(|e| {
            Box::new(EvalAltResult::ErrorRuntime(
                format!("Failed to serialize field '{field}': {e}").into(),
                Position::NONE,
            ))
        })
    }

    fn set_field(&mut self, field: &str, value: Dynamic) -> Result<(), Box<EvalAltResult>> {
        self.set_target_field(field, None, value)
    }

    fn set_target(
        &mut self,
        field: &str,
        target: &str,
        value: Dynamic,
    ) -> Result<(), Box<EvalAltResult>> {
        self.set_target_field(field, Some(target.to_string()), value)
    }

    fn set_target_field(
        &self,
        field: &str,
        target: Option<String>,
        value: Dynamic,
    ) -> Result<(), Box<EvalAltResult>> {
        let json_val = Self::to_json(&value)?;
        self.push_write(field, target, json_val);
        Ok(())
    }

    fn add_activator(&mut self, spec: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let json_val = Self::to_json(&spec)?;
        self.push_write("add_activator", None, json_val);
        Ok(())
    }

    fn restore_pool(&mut self, pool: &str, magnitude: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let mag = Self::to_f64(&magnitude)?;
        self.push_write("restore_pool", None, json!({ "pool": pool, "magnitude": mag }));
        Ok(())
    }

    fn add_stat_bonus(
        &mut self,
        key: &str,
        magnitude: Dynamic,
        duration_s: Dynamic,
    ) -> Result<(), Box<EvalAltResult>> {
        let mag = Self::to_f64(&magnitude)?;
        let dur = Self::to_f64(&duration_s)?;
        self.push_write(
            "stat_bonus",
            None,
            json!({ "key": key, "magnitude": mag, "duration_s": dur }),
        );
        Ok(())
    }

    fn teach_spell(&mut self, spell_id: &str) {
        self.push_write("teach_spell", None, json!(spell_id));
    }

    fn coat_weapon(&mut self, damage: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let dmg = Self::to_f64(&damage)?;
        self.push_write("weapon_poison", None, json!(dmg));
        Ok(())
    }

    fn cast_impulse(&mut self, spec: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let json_val = Self::to_json(&spec)?;
        self.push_write("cast_impulse", None, json_val);
        Ok(())
    }

    fn restore_health(&mut self, amount: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let amt = Self::to_f64(&amount)?;
        self.push_write("restore_health", None, json!(amt));
        Ok(())
    }

    fn warm_hands(&mut self) {
        self.push_write("action_warm_hands", None, json!(true));
    }

    fn to_vec3(value: &Dynamic) -> Result<[f64; 3], Box<EvalAltResult>> {
        let j = Self::to_json(value)?;
        let arr = j.as_array().ok_or_else(|| {
            Box::new(EvalAltResult::ErrorRuntime(
                "Expected [x, y, z] array".into(),
                Position::NONE,
            ))
        })?;
        if arr.len() < 3 {
            return Err(Box::new(EvalAltResult::ErrorRuntime(
                "Expected 3-element [x, y, z] array".into(),
                Position::NONE,
            )));
        }
        Ok([
            arr[0].as_f64().unwrap_or(0.0),
            arr[1].as_f64().unwrap_or(0.0),
            arr[2].as_f64().unwrap_or(0.0),
        ])
    }

    fn script_id(&mut self) -> String {
        self.header.id.clone()
    }

    fn spawn(&mut self, base_editor_id: &str, pos: Dynamic, rot_deg: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let p = Self::to_vec3(&pos)?;
        let r = Self::to_vec3(&rot_deg)?;
        self.push_write(
            "spawn_entity",
            None,
            json!({ "base": base_editor_id, "position": p, "rotation_deg": r }),
        );
        Ok(())
    }

    fn spawn_at(&mut self, base_editor_id: &str, pos: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let p = Self::to_vec3(&pos)?;
        self.push_write(
            "spawn_entity",
            None,
            json!({ "base": base_editor_id, "position": p, "rotation_deg": [0.0, 0.0, 0.0] }),
        );
        Ok(())
    }

    fn despawn(&mut self, ref_id: &str) {
        self.push_write("despawn_entity", Some(ref_id.to_string()), json!(true));
    }

    fn teleport(&mut self, ref_id: &str, pos: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let p = Self::to_vec3(&pos)?;
        self.push_write("teleport_entity", Some(ref_id.to_string()), json!(p));
        Ok(())
    }

    fn find_refs(&mut self, center: Dynamic, radius_m: Dynamic) -> Result<rhai::Array, Box<EvalAltResult>> {
        let c = Self::to_vec3(&center)?;
        let r = Self::to_f64(&radius_m)?.max(0.0);
        let r2 = r * r;
        let mut hits: Vec<(f64, String)> = Vec::new();
        if let Some(Value::Array(refs)) = self.snapshot.get(&("__refs".to_string(), None)) {
            for item in refs {
                let Some(rid) = item.get("ref_id").and_then(|v| v.as_str()) else { continue };
                let Some(pos) = item.get("position").and_then(|v| v.as_array()) else { continue };
                if pos.len() < 3 { continue; }
                let dx = pos[0].as_f64().unwrap_or(0.0) - c[0];
                let dy = pos[1].as_f64().unwrap_or(0.0) - c[1];
                let dz = pos[2].as_f64().unwrap_or(0.0) - c[2];
                let d2 = dx * dx + dy * dy + dz * dz;
                if d2 <= r2 {
                    hits.push((d2, rid.to_string()));
                }
            }
        }
        hits.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
        Ok(hits.into_iter().map(|(_, id)| Dynamic::from(id)).collect())
    }

    fn emit(&mut self, event_name: &str, payload: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let j = Self::to_json(&payload)?;
        self.push_write("emit_event", Some(event_name.to_string()), j);
        Ok(())
    }

    fn schedule_timer_with_params(
        &mut self,
        timer_id: &str,
        delay_s: Dynamic,
        script_id: &str,
        fn_name: &str,
        params: Dynamic,
    ) -> Result<(), Box<EvalAltResult>> {
        let delay = Self::to_f64(&delay_s)?.max(0.0);
        let p = Self::to_json(&params)?;
        self.push_write(
            "schedule_timer",
            Some(timer_id.to_string()),
            json!({
                "delay_s": delay,
                "script_id": script_id,
                "fn_name": fn_name,
                "params": p
            }),
        );
        Ok(())
    }

    fn schedule_timer(
        &mut self,
        timer_id: &str,
        delay_s: Dynamic,
        script_id: &str,
        fn_name: &str,
    ) -> Result<(), Box<EvalAltResult>> {
        let delay = Self::to_f64(&delay_s)?.max(0.0);
        self.push_write(
            "schedule_timer",
            Some(timer_id.to_string()),
            json!({
                "delay_s": delay,
                "script_id": script_id,
                "fn_name": fn_name,
                "params": {}
            }),
        );
        Ok(())
    }

    fn cancel_timer(&mut self, timer_id: &str) {
        self.push_write("cancel_timer", Some(timer_id.to_string()), json!(true));
    }

    fn set_quest_stage(&mut self, quest_id: &str, stage: i64) {
        self.push_write("quest_stage", Some(quest_id.to_string()), json!(stage));
    }

    fn get_quest_stage(&mut self, quest_id: &str) -> i64 {
        self.snapshot
            .get(&("quest_stage".to_string(), Some(quest_id.to_string())))
            .and_then(|v| v.as_i64())
            .unwrap_or(0)
    }

    fn set_flag(&mut self, flag: &str, enabled: bool) {
        self.push_write("world_flag", Some(flag.to_string()), json!(enabled));
    }

    fn has_flag(&mut self, flag: &str) -> bool {
        self.snapshot
            .get(&("world_flag".to_string(), Some(flag.to_string())))
            .and_then(|v| v.as_bool())
            .unwrap_or(false)
    }

    fn load_cell_at(
        &mut self,
        cell_id: &str,
        spawn_pos: Dynamic,
        yaw_deg: Dynamic,
    ) -> Result<(), Box<EvalAltResult>> {
        let p = Self::to_vec3(&spawn_pos)?;
        let y = Self::to_f64(&yaw_deg)?;
        self.push_write(
            "load_cell",
            Some(cell_id.to_string()),
            json!({ "position": p, "yaw_deg": y }),
        );
        Ok(())
    }

    fn load_cell(&mut self, cell_id: &str) {
        self.push_write("load_cell", Some(cell_id.to_string()), json!({}));
    }

    fn notify_for(&mut self, message: &str, duration_s: Dynamic) -> Result<(), Box<EvalAltResult>> {
        let dur = Self::to_f64(&duration_s)?.max(0.1);
        self.push_write("notify", None, json!({ "message": message, "duration_s": dur }));
        Ok(())
    }

    fn notify(&mut self, message: &str) {
        self.push_write("notify", None, json!({ "message": message, "duration_s": 2.2 }));
    }

    fn play_anim(&mut self, ref_id: &str, clip_name: &str) {
        self.push_write("play_anim", Some(ref_id.to_string()), json!(clip_name));
    }

    fn set_light(&mut self, ref_id: &str, enabled: bool) {
        self.push_write("light_enabled", Some(ref_id.to_string()), json!(enabled));
    }

    fn set_weather(&mut self, weather_id: &str) {
        self.push_write("set_weather", None, json!(weather_id));
    }

    fn give_item(&mut self, target_ref: &str, item_id: &str, qty: i64) {
        let count = qty.max(0) as u64;
        self.push_write(
            "give_item",
            Some(target_ref.to_string()),
            json!({ "item_id": item_id, "qty": count }),
        );
    }

    fn take_item(&mut self, target_ref: &str, item_id: &str, qty: i64) {
        let count = qty.max(0) as u64;
        self.push_write(
            "take_item",
            Some(target_ref.to_string()),
            json!({ "item_id": item_id, "qty": count }),
        );
    }

    fn transfer_item(&mut self, from_ref: &str, to_ref: &str, item_id: &str, qty: i64) {
        let count = qty.max(0) as u64;
        self.push_write(
            "transfer_item",
            Some(from_ref.to_string()),
            json!({ "to_ref": to_ref, "item_id": item_id, "qty": count }),
        );
    }

    fn item_count(&mut self, target_ref: &str, item_id: &str) -> i64 {
        self.snapshot
            .get(&("item_count".to_string(), Some(format!("{target_ref}::{item_id}"))))
            .and_then(|v| v.as_i64())
            .unwrap_or(0)
    }

    fn equip_apparel(&mut self, actor_ref: &str, item_id: &str) {
        self.push_write(
            "equip_apparel",
            Some(actor_ref.to_string()),
            json!({ "item_id": item_id }),
        );
    }

    fn unequip_apparel(&mut self, actor_ref: &str, slot: &str) {
        self.push_write(
            "unequip_apparel",
            Some(actor_ref.to_string()),
            json!({ "slot": slot }),
        );
    }

    fn wearing_apparel(&mut self, actor_ref: &str, slot: &str) -> String {
        self.snapshot
            .get(&(
                "wearing_apparel".to_string(),
                Some(format!("{actor_ref}::{slot}")),
            ))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    }

    fn play_sfx(&mut self, sfx_id: &str) {
        self.push_write("play_sfx", None, json!(sfx_id));
    }
}

#[derive(Clone)]
pub struct CompiledScript {
    pub header: Arc<ScriptHeader>,
    pub ast: Arc<AST>,
    pub source_path: Option<PathBuf>,
}

pub struct ScriptRuntime {
    engine: Arc<Engine>,
    scripts: BTreeMap<String, CompiledScript>,
}

impl std::fmt::Debug for ScriptRuntime {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ScriptRuntime")
            .field("script_count", &self.scripts.len())
            .finish()
    }
}

pub fn ast_fn_names(ast: &AST) -> Vec<String> {
    let mut names: BTreeSet<String> = BTreeSet::new();
    for f in ast.iter_functions() {
        names.insert(f.name.to_string());
    }
    names.into_iter().collect()
}

fn build_engine() -> Engine {
    let mut engine = Engine::new();
    engine.set_max_operations(50_000);
    engine.register_type_with_name::<ScriptContext>("ScriptContext");
    engine.register_fn("param", ScriptContext::param);
    engine.register_fn("param", ScriptContext::param_or);
    engine.register_fn("get", ScriptContext::get_field);
    engine.register_fn("get", ScriptContext::get_target);
    engine.register_fn("set", ScriptContext::set_field);
    engine.register_fn("set", ScriptContext::set_target);
    engine.register_fn("add_activator", ScriptContext::add_activator);
    engine.register_fn("restore_pool", ScriptContext::restore_pool);
    engine.register_fn("add_stat_bonus", ScriptContext::add_stat_bonus);
    engine.register_fn("teach_spell", ScriptContext::teach_spell);
    engine.register_fn("coat_weapon", ScriptContext::coat_weapon);
    engine.register_fn("cast_impulse", ScriptContext::cast_impulse);
    engine.register_fn("restore_health", ScriptContext::restore_health);
    engine.register_fn("warm_hands", ScriptContext::warm_hands);
    engine.register_fn("play_sfx", ScriptContext::play_sfx);
    // General-purpose engine protocol primitives
    engine.register_fn("script_id", ScriptContext::script_id);
    engine.register_fn("spawn_entity", ScriptContext::spawn);
    engine.register_fn("spawn_entity", ScriptContext::spawn_at);
    engine.register_fn("despawn_entity", ScriptContext::despawn);
    engine.register_fn("despawn", ScriptContext::despawn);
    engine.register_fn("teleport", ScriptContext::teleport);
    engine.register_fn("set_pos", ScriptContext::teleport);
    engine.register_fn("find_refs", ScriptContext::find_refs);
    engine.register_fn("emit", ScriptContext::emit);
    engine.register_fn("schedule_timer", ScriptContext::schedule_timer_with_params);
    engine.register_fn("schedule_timer", ScriptContext::schedule_timer);
    engine.register_fn("cancel_timer", ScriptContext::cancel_timer);
    engine.register_fn("set_quest_stage", ScriptContext::set_quest_stage);
    engine.register_fn("get_quest_stage", ScriptContext::get_quest_stage);
    engine.register_fn("set_flag", ScriptContext::set_flag);
    engine.register_fn("has_flag", ScriptContext::has_flag);
    engine.register_fn("load_cell", ScriptContext::load_cell_at);
    engine.register_fn("load_cell", ScriptContext::load_cell);
    engine.register_fn("notify", ScriptContext::notify_for);
    engine.register_fn("notify", ScriptContext::notify);
    engine.register_fn("play_anim", ScriptContext::play_anim);
    engine.register_fn("set_light", ScriptContext::set_light);
    engine.register_fn("set_weather", ScriptContext::set_weather);
    engine.register_fn("give_item", ScriptContext::give_item);
    engine.register_fn("take_item", ScriptContext::take_item);
    engine.register_fn("transfer_item", ScriptContext::transfer_item);
    engine.register_fn("item_count", ScriptContext::item_count);
    engine.register_fn("equip_apparel", ScriptContext::equip_apparel);
    engine.register_fn("unequip_apparel", ScriptContext::unequip_apparel);
    engine.register_fn("wearing_apparel", ScriptContext::wearing_apparel);
    engine
}

fn collect_rhai_files(dir: &Path, out: &mut Vec<PathBuf>) -> Result<(), String> {
    let mut entries: Vec<PathBuf> = fs::read_dir(dir)
        .map_err(|e| format!("Failed to read scripts directory {}: {e}", dir.display()))?
        .filter_map(|res| res.ok().map(|e| e.path()))
        .collect();
    entries.sort();
    for path in entries {
        if path.is_dir() {
            collect_rhai_files(&path, out)?;
        } else if path.extension().and_then(|s| s.to_str()) == Some("rhai") {
            out.push(path);
        }
    }
    Ok(())
}

impl ScriptRuntime {
    pub fn empty() -> Self {
        Self {
            engine: Arc::new(build_engine()),
            scripts: BTreeMap::new(),
        }
    }

    pub fn from_assets(assets: &[ScriptAsset]) -> Result<Self, String> {
        let engine = Arc::new(build_engine());
        let mut scripts = BTreeMap::new();
        for asset in assets {
            let ast = engine
                .compile(&asset.source)
                .map_err(|e| format!("Failed to compile script '{}': {e}", asset.header.id))?;
            let mut hdr = asset.header.clone();
            if hdr.events.is_empty() {
                hdr.events = ast_fn_names(&ast);
            }
            scripts.insert(
                hdr.id.clone(),
                CompiledScript {
                    header: Arc::new(hdr),
                    ast: Arc::new(ast),
                    source_path: None,
                },
            );
        }
        Ok(Self { engine, scripts })
    }

    /// Re-parse and compile all `<plugin>/scripts/**/*.rhai` files in load order.
    /// Fails loud without mutating active scripts if any file has invalid syntax.
    pub fn hot_reload_from_plugins(&mut self, plugin_dirs: &[(String, PathBuf)]) -> Result<usize, String> {
        let mut next_scripts = BTreeMap::new();
        for (plugin_id, dir) in plugin_dirs {
            let scripts_dir = dir.join("scripts");
            if !scripts_dir.is_dir() {
                continue;
            }
            let mut files = Vec::new();
            collect_rhai_files(&scripts_dir, &mut files)?;
            for path in files {
                let raw = fs::read_to_string(&path)
                    .map_err(|e| format!("Failed to read {}: {e}", path.display()))?;
                let _hash = hash_script_source(&raw);
                let ast = self
                    .engine
                    .compile(&raw)
                    .map_err(|e| format!("{}: Rhai compile error: {e}", path.display()))?;
                let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("");
                let events = ast_fn_names(&ast);
                let header = derive_script_header(plugin_id, stem, &raw, events)
                    .map_err(|e| format!("{}: {e}", path.display()))?;
                next_scripts.insert(
                    header.id.clone(),
                    CompiledScript {
                        header: Arc::new(header),
                        ast: Arc::new(ast),
                        source_path: Some(path),
                    },
                );
            }
        }
        let count = next_scripts.len();
        self.scripts = next_scripts;
        Ok(count)
    }

    pub fn header(&self, script_id: &str) -> Option<&ScriptHeader> {
        self.scripts.get(script_id).map(|s| s.header.as_ref())
    }

    pub fn has_fn(&self, script_id: &str, fn_name: &str) -> bool {
        self.scripts
            .get(script_id)
            .is_some_and(|s| s.header.events.iter().any(|e| e == fn_name))
    }

    pub fn call_zero_arg_json(&self, script_id: &str, fn_name: &str) -> Result<Value, String> {
        let compiled = self
            .scripts
            .get(script_id)
            .ok_or_else(|| format!("Unknown script '{script_id}'"))?;
        let mut scope = Scope::new();
        let out = self
            .engine
            .call_fn::<Dynamic>(&mut scope, &compiled.ast, fn_name, ())
            .map_err(|e| format!("Script '{script_id}::{fn_name}' runtime error: {e}"))?;
        rhai::serde::from_dynamic(&out).map_err(|e| format!("Script '{script_id}::{fn_name}' JSON error: {e}"))
    }

    pub fn call_event(
        &self,
        script_id: &str,
        event_fn: &str,
        params: BTreeMap<String, Value>,
        snapshot: BTreeMap<(String, Option<String>), Value>,
    ) -> Result<Vec<ScriptWrite>, String> {
        let compiled = self
            .scripts
            .get(script_id)
            .ok_or_else(|| format!("Unknown script '{script_id}'"))?;
        let ctx = ScriptContext::new(Arc::clone(&compiled.header), params, snapshot);
        let mut scope = Scope::new();
        let _ = self
            .engine
            .call_fn::<Dynamic>(&mut scope, &compiled.ast, event_fn, (ctx.clone(),))
            .map_err(|e| format!("Script '{script_id}::{event_fn}' runtime error: {e}"))?;
        Ok(ctx.take_writes())
    }
}

