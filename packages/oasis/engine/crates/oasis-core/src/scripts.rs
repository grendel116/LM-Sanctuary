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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn derives_header_from_stem_and_leading_comment() {
        let src = "// Warm Hands at Flame\nfn on_interact(ctx) { ctx.warm_hands(); }\n";
        let hdr = derive_script_header("core", "warm_hands", src, vec!["on_interact".into()])
            .expect("header");
        assert_eq!(hdr.id, "core:warm_hands");
        assert_eq!(hdr.display_name, "Warm Hands at Flame");
        assert_eq!(hdr.events, vec!["on_interact"]);

        let bare = "fn on_use(ctx) {}\n";
        let hdr2 = derive_script_header("core", "restore_pool", bare, vec!["on_use".into()])
            .expect("header2");
        assert_eq!(hdr2.display_name, "Restore Pool");
    }

    #[test]
    fn merges_form_and_ref_params() {
        let mut form = BTreeMap::new();
        form.insert("prompt".to_string(), json!("Form Prompt"));
        form.insert("posture".to_string(), json!("sitting"));

        let mut ref_p = BTreeMap::new();
        ref_p.insert("prompt".to_string(), json!("Ref Prompt"));

        let merged = merge_attachment_params(&form, Some(&ref_p));
        assert_eq!(merged.get("prompt"), Some(&json!("Ref Prompt")));
        assert_eq!(merged.get("posture"), Some(&json!("sitting")));
    }
}
