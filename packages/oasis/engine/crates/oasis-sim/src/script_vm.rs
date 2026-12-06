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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn make_asset(id: &str, src: &str) -> ScriptAsset {
        let (plugin, stem) = id.split_once(':').expect("plugin:stem");
        let engine = build_engine();
        let ast = engine.compile(src).expect("valid rhai");
        let header = derive_script_header(plugin, stem, src, ast_fn_names(&ast)).unwrap();
        ScriptAsset {
            header,
            source: src.to_string(),
            plugin_id: plugin.to_string(),
            rel_path: format!("scripts/{stem}.rhai"),
            blake3: hash_script_source(src),
        }
    }

    #[test]
    fn executes_open_reads_writes_and_param_defaults() {
        let src = r#"// Toggle Candle
fn on_interact(ctx) {
    let t = ctx.param("target", "candle_default");
    let cur = ctx.get("light_enabled", t);
    ctx.set("light_enabled", t, !cur);
}
"#;
        let rt = ScriptRuntime::from_assets(&[make_asset("core:test_toggle", src)]).unwrap();
        assert!(rt.has_fn("core:test_toggle", "on_interact"));
        assert!(!rt.has_fn("core:test_toggle", "on_use"));

        let mut params = BTreeMap::new();
        params.insert("target".to_string(), json!("candle_1"));
        let mut snap = BTreeMap::new();
        snap.insert(("light_enabled".to_string(), Some("candle_1".to_string())), json!(false));

        let writes = rt.call_event("core:test_toggle", "on_interact", params, snap).unwrap();
        assert_eq!(
            writes,
            vec![ScriptWrite {
                field: "light_enabled".to_string(),
                target: Some("candle_1".to_string()),
                value: json!(true),
            }]
        );
    }

    #[test]
    fn executes_activator_and_gameplay_helpers() {
        let src = r#"
fn on_init(ctx) {
    ctx.add_activator(#{ id: "seat", kind: "sit", prompt: ctx.param("prompt", "Sit") });
}
fn on_use(ctx) {
    ctx.restore_pool("health", ctx.param("magnitude", 35.0));
}
"#;
        let rt = ScriptRuntime::from_assets(&[make_asset("core:combo", src)]).unwrap();
        let init_writes = rt.call_event("core:combo", "on_init", BTreeMap::new(), BTreeMap::new()).unwrap();
        assert_eq!(init_writes[0].field, "add_activator");
        assert_eq!(init_writes[0].value["prompt"], json!("Sit"));

        let use_writes = rt.call_event("core:combo", "on_use", BTreeMap::new(), BTreeMap::new()).unwrap();
        assert_eq!(use_writes[0].field, "restore_pool");
        assert_eq!(use_writes[0].value, json!({ "pool": "health", "magnitude": 35.0 }));
    }

    #[test]
    fn hot_reload_swaps_atomically_and_isolates_errors() {
        let tmp = std::env::temp_dir().join(format!("oasis_script_reload_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let scripts_dir = tmp.join("core.oesm").join("scripts");
        fs::create_dir_all(&scripts_dir).unwrap();
        let file = scripts_dir.join("ping.rhai");
        fs::write(&file, "fn on_interact(ctx) { ctx.set(\"pinged\", 1); }\n").unwrap();

        let mut rt = ScriptRuntime::empty();
        let plugins = vec![("core".to_string(), tmp.join("core.oesm"))];
        assert_eq!(rt.hot_reload_from_plugins(&plugins).unwrap(), 1);
        let writes = rt.call_event("core:ping", "on_interact", BTreeMap::new(), BTreeMap::new()).unwrap();
        assert_eq!(writes[0].value, json!(1));

        // Write broken syntax -> reload fails loud and preserves working v1
        fs::write(&file, "fn on_interact(ctx) { broken syntax !!! }\n").unwrap();
        assert!(rt.hot_reload_from_plugins(&plugins).is_err());
        let still_works = rt.call_event("core:ping", "on_interact", BTreeMap::new(), BTreeMap::new()).unwrap();
        assert_eq!(still_works[0].value, json!(1));

        let _ = fs::remove_dir_all(&tmp);
    }
}
