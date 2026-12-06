use oasis_core::scripts::{hash_script_source, parse_script_file, ScriptAsset, ScriptHeader};
use rhai::{Dynamic, Engine, EvalAltResult, Position, Scope, AST};
use serde_json::Value;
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
    reads: Arc<BTreeSet<String>>,
    writes: Arc<BTreeSet<String>>,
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
        let reads = Arc::new(header.reads.iter().cloned().collect());
        let writes = Arc::new(header.writes.iter().cloned().collect());
        Self {
            header,
            reads,
            writes,
            params: Arc::new(params),
            snapshot: Arc::new(snapshot),
            pending_writes: Arc::new(Mutex::new(Vec::new())),
        }
    }

    fn take_writes(&self) -> Vec<ScriptWrite> {
        std::mem::take(&mut *self.pending_writes.lock().expect("script writes lock"))
    }

    fn param(&mut self, key: &str) -> Result<Dynamic, Box<EvalAltResult>> {
        if !self.header.params.iter().any(|p| p.key == key) {
            return Err(Box::new(EvalAltResult::ErrorRuntime(
                format!("Script '{}' accessed undeclared param '{key}'", self.header.id).into(),
                Position::NONE,
            )));
        }
        let val = self.params.get(key).cloned().unwrap_or(Value::Null);
        rhai::serde::to_dynamic(&val).map_err(|e| {
            Box::new(EvalAltResult::ErrorRuntime(
                format!("Failed to convert param '{key}': {e}").into(),
                Position::NONE,
            ))
        })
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
        if !self.reads.contains(field) {
            return Err(Box::new(EvalAltResult::ErrorRuntime(
                format!(
                    "Script '{}' attempted undeclared read of field '{field}'",
                    self.header.id
                )
                .into(),
                Position::NONE,
            )));
        }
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
        if !self.writes.contains(field) {
            return Err(Box::new(EvalAltResult::ErrorRuntime(
                format!(
                    "Script '{}' attempted undeclared write to field '{field}'",
                    self.header.id
                )
                .into(),
                Position::NONE,
            )));
        }
        let json_val: Value = rhai::serde::from_dynamic(&value).map_err(|e| {
            Box::new(EvalAltResult::ErrorRuntime(
                format!("Invalid value for field '{field}': {e}").into(),
                Position::NONE,
            ))
        })?;
        self.pending_writes
            .lock()
            .expect("script writes lock")
            .push(ScriptWrite {
                field: field.to_string(),
                target,
                value: json_val,
            });
        Ok(())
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

fn build_engine() -> Engine {
    let mut engine = Engine::new();
    engine.set_max_operations(50_000);
    engine.register_type_with_name::<ScriptContext>("ScriptContext");
    engine.register_fn("param", ScriptContext::param);
    engine.register_fn("get", ScriptContext::get_field);
    engine.register_fn("get", ScriptContext::get_target);
    engine.register_fn("set", ScriptContext::set_field);
    engine.register_fn("set", ScriptContext::set_target);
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
            let (_, body) = parse_script_file(&asset.source)?;
            let ast = engine
                .compile(body)
                .map_err(|e| format!("Failed to compile script '{}': {e}", asset.header.id))?;
            scripts.insert(
                asset.header.id.clone(),
                CompiledScript {
                    header: Arc::new(asset.header.clone()),
                    ast: Arc::new(ast),
                    source_path: None,
                },
            );
        }
        Ok(Self { engine, scripts })
    }

    /// Re-parse and compile all `<plugin>/scripts/**/*.rhai` files in load order.
    /// Fails loud without mutating active scripts if any file has invalid front-matter or syntax.
    pub fn hot_reload_from_plugins(&mut self, plugin_dirs: &[(String, PathBuf)]) -> Result<usize, String> {
        let mut next_scripts = BTreeMap::new();
        for (_plugin_id, dir) in plugin_dirs {
            let scripts_dir = dir.join("scripts");
            if !scripts_dir.is_dir() {
                continue;
            }
            let mut files = Vec::new();
            collect_rhai_files(&scripts_dir, &mut files)?;
            for path in files {
                let raw = fs::read_to_string(&path)
                    .map_err(|e| format!("Failed to read {}: {e}", path.display()))?;
                let (header, body) = parse_script_file(&raw)
                    .map_err(|e| format!("{}: {e}", path.display()))?;
                let _hash = hash_script_source(&raw);
                let ast = self
                    .engine
                    .compile(body)
                    .map_err(|e| format!("{}: Rhai compile error: {e}", path.display()))?;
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
        let (header, _) = parse_script_file(src).expect("valid script");
        assert_eq!(header.id, id);
        ScriptAsset {
            header,
            source: src.to_string(),
            plugin_id: "core".to_string(),
            rel_path: "scripts/test.rhai".to_string(),
            blake3: hash_script_source(src),
        }
    }

    #[test]
    fn executes_declared_reads_writes_and_params() {
        let src = r#"/*---
id: core:test_toggle
attaches_to: [Object]
events: [on_interact]
reads: [light_enabled]
writes: [light_enabled]
params:
  - key: target
    type: string
    required: true
---*/
fn on_interact(ctx) {
    let t = ctx.param("target");
    let cur = ctx.get("light_enabled", t);
    ctx.set("light_enabled", t, !cur);
}
"#;
        let rt = ScriptRuntime::from_assets(&[make_asset("core:test_toggle", src)]).unwrap();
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
    fn fails_loud_on_undeclared_read_write_or_param() {
        let bad_read = r#"/*---
id: core:bad_read
attaches_to: [Object]
events: [on_interact]
reads: []
writes: []
---*/
fn on_interact(ctx) {
    let _x = ctx.get("secret_field");
}
"#;
        let bad_write = r#"/*---
id: core:bad_write
attaches_to: [Object]
events: [on_interact]
reads: []
writes: []
---*/
fn on_interact(ctx) {
    ctx.set("position", [0.0, 1.0, 0.0]);
}
"#;
        let bad_param = r#"/*---
id: core:bad_param
attaches_to: [Object]
events: [on_interact]
params: []
---*/
fn on_interact(ctx) {
    let _p = ctx.param("undeclared");
}
"#;
        let rt = ScriptRuntime::from_assets(&[
            make_asset("core:bad_read", bad_read),
            make_asset("core:bad_write", bad_write),
            make_asset("core:bad_param", bad_param),
        ])
        .unwrap();

        assert!(rt
            .call_event("core:bad_read", "on_interact", BTreeMap::new(), BTreeMap::new())
            .unwrap_err()
            .contains("undeclared read"));
        assert!(rt
            .call_event("core:bad_write", "on_interact", BTreeMap::new(), BTreeMap::new())
            .unwrap_err()
            .contains("undeclared write"));
        assert!(rt
            .call_event("core:bad_param", "on_interact", BTreeMap::new(), BTreeMap::new())
            .unwrap_err()
            .contains("undeclared param"));
    }

    #[test]
    fn hot_reload_swaps_atomically_and_isolates_errors() {
        let tmp = std::env::temp_dir().join(format!("oasis_script_reload_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let scripts_dir = tmp.join("core.oesm").join("scripts");
        fs::create_dir_all(&scripts_dir).unwrap();
        let file = scripts_dir.join("ping.rhai");
        fs::write(
            &file,
            "/*---\nid: core:ping\nattaches_to: [Object]\nevents: [on_interact]\nwrites: [pinged]\n---*/\nfn on_interact(ctx) { ctx.set(\"pinged\", 1); }\n",
        )
        .unwrap();

        let mut rt = ScriptRuntime::empty();
        let plugins = vec![("core".to_string(), tmp.join("core.oesm"))];
        assert_eq!(rt.hot_reload_from_plugins(&plugins).unwrap(), 1);
        let writes = rt.call_event("core:ping", "on_interact", BTreeMap::new(), BTreeMap::new()).unwrap();
        assert_eq!(writes[0].value, json!(1));

        // Write broken syntax -> reload fails loud and preserves working v1
        fs::write(
            &file,
            "/*---\nid: core:ping\nattaches_to: [Object]\nevents: [on_interact]\nwrites: [pinged]\n---*/\nfn on_interact(ctx) { broken syntax !!! }\n",
        )
        .unwrap();
        assert!(rt.hot_reload_from_plugins(&plugins).is_err());
        let still_works = rt.call_event("core:ping", "on_interact", BTreeMap::new(), BTreeMap::new()).unwrap();
        assert_eq!(still_works[0].value, json!(1));

        let _ = fs::remove_dir_all(&tmp);
    }
}
