use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

pub const SAVE_SCHEMA_VERSION: u32 = 1;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SavedEntityTransform {
    pub position: [f32; 3],
    pub rotation_deg: [f32; 3],
    #[serde(default = "default_one")]
    pub scale: f32,
    #[serde(default)]
    pub posture: String,
}

fn default_one() -> f32 {
    1.0
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SavedSpawnedEntity {
    pub ref_id: String,
    pub base_editor_id: String,
    pub position: [f32; 3],
    #[serde(default)]
    pub rotation_deg: [f32; 3],
    #[serde(default = "default_one")]
    pub scale: f32,
}

/// Versioned `.osav` delta-state snapshot for persisting runtime world mutations
/// across restarts without mutating compiled `.opak` archives or plugins.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SaveDelta {
    pub schema_version: u32,
    pub cell_id: String,
    pub tick: u64,
    pub seed: u64,
    pub player_ref_id: String,
    pub player_hp: f32,
    pub player_sp: f32,
    pub player_mp: f32,
    #[serde(default)]
    pub entity_transforms: BTreeMap<String, SavedEntityTransform>,
    #[serde(default)]
    pub spawned_entities: Vec<SavedSpawnedEntity>,
    #[serde(default)]
    pub despawned_refs: Vec<String>,
    #[serde(default)]
    pub light_states: BTreeMap<String, bool>,
    #[serde(default)]
    pub world_flags: Vec<String>,
    #[serde(default)]
    pub quest_stages: BTreeMap<String, i64>,
    #[serde(default)]
    pub inventories: BTreeMap<String, BTreeMap<String, u32>>,
    #[serde(default)]
    pub completed_scenes: Vec<String>,
    #[serde(default)]
    pub visited_topics: Vec<(String, String)>,
    #[serde(default)]
    pub equipped_apparel: BTreeMap<String, BTreeMap<String, String>>,
}

impl SaveDelta {
    pub fn validate(&self) -> Result<(), String> {
        if self.schema_version != SAVE_SCHEMA_VERSION {
            return Err(format!(
                "Unsupported .osav schema_version {} (expected {})",
                self.schema_version, SAVE_SCHEMA_VERSION
            ));
        }
        if self.cell_id.trim().is_empty() {
            return Err("SaveDelta missing cell_id".to_string());
        }
        Ok(())
    }

    pub fn save_to_path(&self, path: &Path) -> Result<(), String> {
        self.validate()?;
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| format!("Failed to create save dir {}: {e}", parent.display()))?;
        }
        let body = serde_json::to_string_pretty(self)
            .map_err(|e| format!("Failed to serialize SaveDelta: {e}"))?;
        let tmp = path.with_extension("osav.tmp");
        fs::write(&tmp, body)
            .map_err(|e| format!("Failed to write temp save {}: {e}", tmp.display()))?;
        fs::rename(&tmp, path)
            .map_err(|e| format!("Failed to finalize save {}: {e}", path.display()))?;
        Ok(())
    }

    pub fn load_from_path(path: &Path) -> Result<Self, String> {
        let raw = fs::read_to_string(path)
            .map_err(|e| format!("Failed to read save {}: {e}", path.display()))?;
        let delta: Self = serde_json::from_str(&raw)
            .map_err(|e| format!("Failed to parse save {}: {e}", path.display()))?;
        delta.validate()?;
        Ok(delta)
    }
}
