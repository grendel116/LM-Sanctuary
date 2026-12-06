use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "PascalCase")]
pub enum ScriptAttachTarget {
    Object,
    Item,
    Actor,
    Spell,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ScriptEvent {
    OnInteract,
    OnTick,
    OnDialogue,
    OnCast,
    OnUse,
    OnEquip,
}

impl ScriptEvent {
    pub fn fn_name(self) -> &'static str {
        match self {
            Self::OnInteract => "on_interact",
            Self::OnTick => "on_tick",
            Self::OnDialogue => "on_dialogue",
            Self::OnCast => "on_cast",
            Self::OnUse => "on_use",
            Self::OnEquip => "on_equip",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScriptParamDef {
    pub key: String,
    #[serde(rename = "type")]
    pub param_type: String,
    #[serde(default)]
    pub doc: String,
    #[serde(default)]
    pub required: bool,
    #[serde(default)]
    pub default: Option<Value>,
    #[serde(default, alias = "enumValues")]
    pub enum_values: Vec<String>,
    #[serde(default)]
    pub min: Option<f64>,
    #[serde(default)]
    pub max: Option<f64>,
    #[serde(default, alias = "refType")]
    pub ref_type: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScriptHeader {
    pub id: String,
    #[serde(default)]
    pub display_name: String,
    pub attaches_to: Vec<ScriptAttachTarget>,
    pub events: Vec<ScriptEvent>,
    #[serde(default)]
    pub reads: Vec<String>,
    #[serde(default)]
    pub writes: Vec<String>,
    #[serde(default)]
    pub params: Vec<ScriptParamDef>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ScriptAsset {
    pub header: ScriptHeader,
    pub source: String,
    pub plugin_id: String,
    pub rel_path: String,
    pub blake3: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScriptAttachment {
    pub id: String,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub params: BTreeMap<String, Value>,
}

/// Compute deterministic blake3 hex hash of a script source string.
pub fn hash_script_source(source: &str) -> String {
    blake3::hash(source.as_bytes()).to_hex().to_string()
}

/// Parse a `.rhai` file's `/*--- ... ---*/` YAML front-matter and return `(header, body)`.
pub fn parse_script_file(source: &str) -> Result<(ScriptHeader, &str), String> {
    let trimmed = source.trim_start_matches('\u{feff}').trim_start();
    let after_open = trimmed
        .strip_prefix("/*---")
        .ok_or_else(|| "Script must begin with '/*---' YAML front-matter fence".to_string())?;
    let close_idx = after_open
        .find("---*/")
        .ok_or_else(|| "Script front-matter missing closing '---*/' fence".to_string())?;
    let yaml_block = &after_open[..close_idx];
    let body = &after_open[close_idx + "---*/".len()..];

    let header: ScriptHeader = serde_yaml::from_str(yaml_block)
        .map_err(|e| format!("Invalid script front-matter YAML: {e}"))?;

    if header.id.trim().is_empty() {
        return Err("Script front-matter 'id' must not be empty".to_string());
    }
    if header.attaches_to.is_empty() {
        return Err(format!("Script '{}' must declare at least one 'attaches_to' target", header.id));
    }
    if header.events.is_empty() {
        return Err(format!("Script '{}' must declare at least one 'events' handler", header.id));
    }

    let mut seen_keys = BTreeSet::new();
    for p in &header.params {
        if p.key.trim().is_empty() {
            return Err(format!("Script '{}' contains a param with an empty key", header.id));
        }
        if !seen_keys.insert(p.key.as_str()) {
            return Err(format!("Script '{}' declares duplicate param '{}'", header.id, p.key));
        }
    }

    Ok((header, body))
}

/// Merge `PlacedRef` > base form `params` > front-matter `default` values, failing loud on
/// undeclared param keys or missing required params.
pub fn merge_script_params(
    header: &ScriptHeader,
    form_params: &BTreeMap<String, Value>,
    ref_params: Option<&BTreeMap<String, Value>>,
) -> Result<BTreeMap<String, Value>, String> {
    let declared: BTreeMap<&str, &ScriptParamDef> =
        header.params.iter().map(|p| (p.key.as_str(), p)).collect();

    for key in form_params.keys() {
        if !declared.contains_key(key.as_str()) {
            return Err(format!("Script '{}' does not declare param '{key}'", header.id));
        }
    }
    if let Some(rp) = ref_params {
        for key in rp.keys() {
            if !declared.contains_key(key.as_str()) {
                return Err(format!("Script '{}' does not declare param '{key}'", header.id));
            }
        }
    }

    let mut out = BTreeMap::new();
    for (key, def) in declared {
        let resolved = ref_params
            .and_then(|rp| rp.get(key))
            .or_else(|| form_params.get(key))
            .or(def.default.as_ref())
            .cloned();
        match resolved {
            Some(val) => {
                out.insert(key.to_string(), val);
            }
            None if def.required => {
                return Err(format!(
                    "Script '{}' missing required param '{key}'",
                    header.id
                ));
            }
            None => {}
        }
    }

    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const VALID_SCRIPT: &str = r#"/*---
id: core:script_light_candle
display_name: Toggle Candle
attaches_to: [Object, Item]
events: [on_interact]
reads: [light_enabled]
writes: [light_enabled]
params:
  - key: prompt
    type: string
    default: "Light Candle"
  - key: target_light_ref_id
    type: string
    required: true
---*/

fn on_interact(ctx) {
    let next = !ctx.get("light_enabled", ctx.param("target_light_ref_id"));
    ctx.set("light_enabled", ctx.param("target_light_ref_id"), next);
}
"#;

    #[test]
    fn parses_valid_front_matter_and_body() {
        let (header, body) = parse_script_file(VALID_SCRIPT).expect("valid script");
        assert_eq!(header.id, "core:script_light_candle");
        assert_eq!(header.attaches_to, vec![ScriptAttachTarget::Object, ScriptAttachTarget::Item]);
        assert_eq!(header.events, vec![ScriptEvent::OnInteract]);
        assert_eq!(header.reads, vec!["light_enabled"]);
        assert_eq!(header.writes, vec!["light_enabled"]);
        assert_eq!(header.params.len(), 2);
        assert!(body.contains("fn on_interact(ctx)"));
    }

    #[test]
    fn rejects_missing_fence_unknown_field_and_duplicate_params() {
        assert!(parse_script_file("fn on_interact(ctx) {}").is_err());

        let unknown_field = "/*---\nid: core:bad\nattaches_to: [Object]\nevents: [on_interact]\nextra_nope: 1\n---*/\n";
        assert!(parse_script_file(unknown_field).is_err());

        let dup_param = "/*---\nid: core:dup\nattaches_to: [Object]\nevents: [on_interact]\nparams:\n  - key: a\n    type: string\n  - key: a\n    type: number\n---*/\n";
        assert!(parse_script_file(dup_param).is_err());
    }

    #[test]
    fn merges_params_with_ref_form_default_precedence() {
        let (header, _) = parse_script_file(VALID_SCRIPT).unwrap();
        let mut form_params = BTreeMap::new();
        form_params.insert("target_light_ref_id".to_string(), json!("candle_1"));
        form_params.insert("prompt".to_string(), json!("Form Prompt"));

        let mut ref_params = BTreeMap::new();
        ref_params.insert("prompt".to_string(), json!("Ref Prompt"));

        let merged = merge_script_params(&header, &form_params, Some(&ref_params)).unwrap();
        assert_eq!(merged.get("prompt"), Some(&json!("Ref Prompt")));
        assert_eq!(merged.get("target_light_ref_id"), Some(&json!("candle_1")));

        // Missing required param fails loud
        let empty = BTreeMap::new();
        assert!(merge_script_params(&header, &empty, None).is_err());

        // Unknown param fails loud
        let mut bad = form_params.clone();
        bad.insert("undeclared".to_string(), json!(42));
        assert!(merge_script_params(&header, &bad, None).is_err());
    }
}
