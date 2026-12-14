use crate::elements::ElementTable;
use crate::form_id::FormId;
use crate::records::{CompiledPluginInfo, LightPlacerRule, ResolvedRecord};
use crate::vfs::VfsAssetSummary;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

pub const OPAK_MAGIC: [u8; 4] = *b"OPAK";
pub const OPAK_VERSION: u32 = 1;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OpakPayload {
    pub plugins: Vec<CompiledPluginInfo>,
    pub elements: ElementTable,
    pub records: Vec<ResolvedRecord>,
    #[serde(default)]
    pub vfs_assets: Vec<VfsAssetSummary>,
    #[serde(default)]
    pub light_placer_rules: Vec<LightPlacerRule>,
    #[serde(default)]
    pub scripts: Vec<crate::scripts::ScriptAsset>,
    #[serde(default)]
    pub entity_data: BTreeMap<String, serde_json::Value>,
}

#[derive(Debug, Clone)]
pub struct FormIndexEntry {
    pub form_id: FormId,
    pub editor_id: String,
    pub record_idx: usize,
}

pub struct OpakArchive {
    pub blake3_hex: String,
    pub payload: OpakPayload,
    form_index: Vec<FormIndexEntry>,
    editor_map: BTreeMap<String, usize>,
}

impl OpakArchive {
    pub fn write_to_file(path: &Path, payload: &OpakPayload) -> Result<String, String> {
        let body = serde_json::to_vec(payload)
            .map_err(|e| format!("Failed to serialize .opak payload: {e}"))?;
        let hash = blake3::hash(&body);
        let hash_bytes: [u8; 32] = *hash.as_bytes();

        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| format!("Failed to create parent dir for {}: {e}", path.display()))?;
        }

        let mut out = Vec::with_capacity(44 + body.len());
        out.extend_from_slice(&OPAK_MAGIC);
        out.extend_from_slice(&OPAK_VERSION.to_le_bytes());
        out.extend_from_slice(&hash_bytes);
        out.extend_from_slice(&(body.len() as u32).to_le_bytes());
        out.extend_from_slice(&body);

        let tmp_path = path.with_extension(format!("opak.tmp.{}", std::process::id()));
        if fs::write(&tmp_path, &out).is_ok() {
            if fs::rename(&tmp_path, path).is_ok() {
                return Ok(hash.to_hex().to_string());
            }
            let _ = fs::remove_file(&tmp_path);
        }
        fs::write(path, &out)
            .map_err(|e| format!("Failed to write .opak archive {}: {e}", path.display()))?;
        Ok(hash.to_hex().to_string())
    }

    pub fn open_mmap(path: &Path) -> Result<Self, String> {
        let mmap = fs::read(path)
            .map_err(|e| format!("Failed to open .opak archive {}: {e}", path.display()))?;

        if mmap.len() < 44 {
            return Err(format!("Corrupt .opak archive {}: header truncated", path.display()));
        }
        if mmap[0..4] != OPAK_MAGIC {
            return Err(format!("Invalid .opak magic in {}", path.display()));
        }
        let version = u32::from_le_bytes([mmap[4], mmap[5], mmap[6], mmap[7]]);
        if version != OPAK_VERSION {
            return Err(format!(
                "Unsupported .opak version {version} in {} (expected {OPAK_VERSION})",
                path.display()
            ));
        }

        let expected_hash = &mmap[8..40];
        let body_len = u32::from_le_bytes([mmap[40], mmap[41], mmap[42], mmap[43]]) as usize;
        if mmap.len() < 44 + body_len {
            return Err(format!("Corrupt .opak archive {}: body truncated", path.display()));
        }

        let body = &mmap[44..44 + body_len];
        let actual_hash = blake3::hash(body);
        if actual_hash.as_bytes() != expected_hash {
            return Err(format!(
                "BLAKE3 checksum mismatch in .opak archive {}",
                path.display()
            ));
        }

        let payload: OpakPayload = serde_json::from_slice(body)
            .map_err(|e| format!("Failed to parse .opak payload {}: {e}", path.display()))?;

        let mut form_index = Vec::with_capacity(payload.records.len());
        let mut editor_map = BTreeMap::new();
        for (idx, rec) in payload.records.iter().enumerate() {
            form_index.push(FormIndexEntry {
                form_id: rec.form_id,
                editor_id: rec.editor_id.clone(),
                record_idx: idx,
            });
            editor_map.insert(rec.editor_id.clone(), idx);
        }
        form_index.sort_by_key(|e| e.form_id);

        Ok(Self {
            blake3_hex: actual_hash.to_hex().to_string(),
            payload,
            form_index,
            editor_map,
        })
    }

    pub fn get_by_form_id(&self, form_id: FormId) -> Option<&ResolvedRecord> {
        let idx = self
            .form_index
            .binary_search_by_key(&form_id, |e| e.form_id)
            .ok()?;
        let record_idx = self.form_index[idx].record_idx;
        self.payload.records.get(record_idx)
    }

    pub fn get_by_editor_id(&self, editor_id: &str) -> Option<&ResolvedRecord> {
        let idx = *self.editor_map.get(editor_id)?;
        self.payload.records.get(idx)
    }

    pub fn lookup(&self, form_or_editor_id: &str) -> Option<&ResolvedRecord> {
        if let Some(rec) = self.get_by_editor_id(form_or_editor_id.trim()) {
            return Some(rec);
        }
        if let Ok(fid) = FormId::from_hex_str(form_or_editor_id) {
            return self.get_by_form_id(fid);
        }
        None
    }
}
