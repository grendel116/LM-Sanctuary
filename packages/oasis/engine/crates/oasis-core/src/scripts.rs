use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ScriptHeader {
    pub id: String,
    #[serde(default)]
    pub display_name: String,
    #[serde(default)]
    pub events: Vec<String>,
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

fn title_case_stem(stem: &str) -> String {
    stem.split('_')
        .filter(|s| !s.is_empty())
        .map(|word| {
            let mut chars = word.chars();
            match chars.next() {
                Some(first) => format!("{}{}", first.to_uppercase(), chars.as_str()),
                None => String::new(),
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

/// Derive a `ScriptHeader` from `<plugin_id>:<file_stem>`, an optional leading `// Title`
/// comment on the first non-empty line, and the discovered AST function names.
pub fn derive_script_header(
    plugin_id: &str,
    file_stem: &str,
    source: &str,
    events: Vec<String>,
) -> Result<ScriptHeader, String> {
    let plugin = plugin_id.trim();
    let stem = file_stem.trim();
    if plugin.is_empty() || stem.is_empty() {
        return Err("Script plugin_id and file_stem must not be empty".to_string());
    }
    let display_name = source
        .trim_start_matches('\u{feff}')
        .lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .and_then(|line| line.strip_prefix("//"))
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| title_case_stem(stem));

    Ok(ScriptHeader {
        id: format!("{plugin}:{stem}"),
        display_name,
        events,
    })
}

/// Merge `PlacedRef` param overrides on top of base form `params`.
pub fn merge_attachment_params(
    form_params: &BTreeMap<String, Value>,
    ref_params: Option<&BTreeMap<String, Value>>,
) -> BTreeMap<String, Value> {
    let mut out = form_params.clone();
    if let Some(rp) = ref_params {
        for (k, v) in rp {
            out.insert(k.clone(), v.clone());
        }
    }
    out
}

