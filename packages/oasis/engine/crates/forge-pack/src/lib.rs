use oasis_core::glb_mesh::inspect_glb_summary;
use oasis_core::elements::{ElementTable, ElementsFile};
use oasis_core::form_id::FormId;
use oasis_core::opak::{OpakArchive, OpakPayload};
use oasis_core::records::{
    AuthoringRecord, CompiledPluginInfo, LoadOrderFile, LightPlacerFile,
    LightPlacerRule, ActivatorAttachment, PluginKind, PluginManifest, RecordType, ResolvedRecord,
    ResolvedRecordData,
};
use oasis_core::vfs::{resolve_plugin_roots, OasisVfs};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LintDiagnostic {
    pub code: String,
    pub severity: String,
    pub plugin: String,
    pub file: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ValidationReport {
    pub ok: bool,
    pub errors: Vec<LintDiagnostic>,
    pub warnings: Vec<LintDiagnostic>,
    pub plugins: Vec<CompiledPluginInfo>,
    pub record_count: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BuildReport {
    pub ok: bool,
    pub opak_path: String,
    pub blake3: String,
    pub compile_ms: u128,
    pub record_counts: BTreeMap<String, usize>,
    pub validation: ValidationReport,
}

#[derive(Debug, Clone)]
struct WorkingRecord {
    form_id: FormId,
    editor_id: String,
    record_type: RecordType,
    disabled: bool,
    deleted: bool,
    defining_plugin: String,
    winning_plugin: String,
    override_chain: Vec<String>,
    raw_data: serde_json::Value,
}

fn push_err(
    errors: &mut Vec<LintDiagnostic>,
    code: &str,
    plugin: &str,
    file: &Path,
    message: impl Into<String>,
) {
    errors.push(LintDiagnostic {
        code: code.to_string(),
        severity: "error".to_string(),
        plugin: plugin.to_string(),
        file: file.display().to_string(),
        message: message.into(),
    });
}

fn push_warn(
    warnings: &mut Vec<LintDiagnostic>,
    code: &str,
    plugin: &str,
    file: &Path,
    message: impl Into<String>,
) {
    warnings.push(LintDiagnostic {
        code: code.to_string(),
        severity: "warning".to_string(),
        plugin: plugin.to_string(),
        file: file.display().to_string(),
        message: message.into(),
    });
}

fn collect_mesh_files_recursive(dir: &Path, out: &mut Vec<PathBuf>) -> Result<(), String> {
    let mut entries: Vec<PathBuf> = fs::read_dir(dir)
        .map_err(|e| format!("Failed to read meshes directory {}: {e}", dir.display()))?
        .filter_map(|res| res.ok().map(|e| e.path()))
        .collect();
    entries.sort();
    for path in entries {
        if path.is_dir() {
            collect_mesh_files_recursive(&path, out)?;
        } else if let Some(ext) = path.extension().and_then(|s| s.to_str()) {
            if ext.eq_ignore_ascii_case("glb") || ext.eq_ignore_ascii_case("vrm") {
                out.push(path);
            }
        }
    }
    Ok(())
}

fn sanitize_editor_stem(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut prev_us = false;
    for ch in raw.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch.to_ascii_lowercase());
            prev_us = false;
        } else if !prev_us && !out.is_empty() {
            out.push('_');
            prev_us = true;
        }
    }
    let trimmed = out.trim_matches('_').to_string();
    if trimmed.is_empty() {
        "asset".to_string()
    } else {
        trimmed
    }
}

fn value_references_local_asset(val: &serde_json::Value, plugin_dirs: &[PathBuf]) -> bool {
    match val {
        serde_json::Value::String(s) => {
            let clean = s.trim().replace('\\', "/");
            let rel = clean.trim_start_matches('/');
            !rel.is_empty() && plugin_dirs.iter().any(|d| d.join(rel).is_file())
        }
        serde_json::Value::Array(arr) => arr.iter().any(|v| value_references_local_asset(v, plugin_dirs)),
        serde_json::Value::Object(map) => map.values().any(|v| value_references_local_asset(v, plugin_dirs)),
        _ => false,
    }
}

fn collect_value_mesh_refs(val: &serde_json::Value, out: &mut BTreeSet<String>) {
    let Some(map) = val.as_object() else {
        return;
    };
    for key in ["mesh_path", "worn_mesh_path", "clip_path", "skeleton_path"] {
        if let Some(s) = map.get(key).and_then(|v| v.as_str()) {
            let clean = s.trim().replace('\\', "/").trim_start_matches('/').to_ascii_lowercase();
            if !clean.is_empty() {
                out.insert(clean);
            }
        }
    }
    if let Some(bm) = map.get("body_meshes").and_then(|v| v.as_object()) {
        for v in bm.values() {
            let opt_s = v.as_str().or_else(|| v.get("path").and_then(|p| p.as_str()));
            if let Some(s) = opt_s {
                let clean = s.trim().replace('\\', "/").trim_start_matches('/').to_ascii_lowercase();
                if !clean.is_empty() {
                    out.insert(clean);
                }
            }
        }
    }
}

fn synthesize_auto_glb_record(
    rel_posix: &str,
    disk_path: &Path,
    plugin_ns: &str,
    default_elem_sym: &str,
) -> Option<(RecordType, String, serde_json::Value)> {
    let low = rel_posix.to_ascii_lowercase();
    if low.starts_with("meshes/actors/edited/") {
        return None;
    }
    let bytes = fs::read(disk_path).ok()?;
    let summary = inspect_glb_summary(&bytes, rel_posix).ok()?;

    let path_obj = Path::new(rel_posix);
    let stem = sanitize_editor_stem(path_obj.file_stem().and_then(|s| s.to_str()).unwrap_or("asset"));
    let parts: Vec<&str> = rel_posix.split('/').collect();
    let category = parts
        .get(1)
        .copied()
        .map(sanitize_editor_stem)
        .unwrap_or_else(|| "prop".to_string());

    let dims = summary.dimensions_m;
    let aabb_min = summary.aabb_min;
    let aabb_max = summary.aabb_max;
    let center = [
        (aabb_min[0] + aabb_max[0]) * 0.5,
        (aabb_min[1] + aabb_max[1]) * 0.5,
        (aabb_min[2] + aabb_max[2]) * 0.5,
    ];
    let half_extents = [
        ((aabb_max[0] - aabb_min[0]) * 0.5).max(0.025),
        ((aabb_max[1] - aabb_min[1]) * 0.5).max(0.025),
        ((aabb_max[2] - aabb_min[2]) * 0.5).max(0.025),
    ];
    let collider = serde_json::json!({
        "offset_m": center,
        "rotation_deg": [0.0, 0.0, 0.0],
        "mode": "static",
        "friction": 0.65,
        "restitution": 0.05,
        "shape": { "kind": "box", "half_extents_m": half_extents }
    });

    if low.starts_with("meshes/actors/") && !summary.is_vrm && parts.len() > 3 {
        return None;
    }

    if summary.is_vrm || low.starts_with("meshes/actors/") {
        let editor_id = format!("{plugin_ns}:actor_{stem}");
        let mut body_meshes = serde_json::Map::new();
        body_meshes.insert("body".to_string(), serde_json::Value::String(rel_posix.to_string()));
        let mut data = serde_json::Map::new();
        data.insert("archetype".to_string(), serde_json::json!("humanoid"));
        data.insert("height_m".to_string(), serde_json::json!(dims[1].clamp(0.4, 3.0)));
        data.insert("mind".to_string(), serde_json::json!({
            "controller": "reflex",
            "default_posture": "standing",
            "packages": []
        }));
        data.insert("body_parts".to_string(), serde_json::json!({}));
        data.insert("body_meshes".to_string(), serde_json::Value::Object(body_meshes));
        data.insert("auto_discovered".to_string(), serde_json::json!(true));
        return Some((RecordType::Actor, editor_id, serde_json::Value::Object(data)));
    }

    if low.starts_with("meshes/monsters/") || low.starts_with("meshes/creatures/") {
        let editor_id = format!("{plugin_ns}:monster_{stem}");
        let mat = serde_json::json!({
            "body": {
                "material_mg": { default_elem_sym: 1_000_000 }
            }
        });
        let data = serde_json::json!({
            "species_kind": category,
            "mesh_path": rel_posix,
            "dimensions_m": dims,
            "max_hp": 60.0,
            "attack_damage": 8.0,
            "move_speed_mps": 3.0,
            "accent_hex": "#9B6BFF",
            "description": format!("Auto-discovered creature mesh ({stem})"),
            "parts": mat,
            "auto_discovered": true,
        });
        return Some((RecordType::Monster, editor_id, data));
    }

    if low.starts_with("meshes/items/")
        || low.starts_with("meshes/weapons/")
        || low.starts_with("meshes/armor/")
        || low.starts_with("meshes/potions/")
        || low.starts_with("meshes/books/")
        || low.starts_with("meshes/ammo/")
    {
        let item_class = match category.as_str() {
            "weapons" => "Weapon",
            "armor" => "Armor",
            "potions" => "Potion",
            "books" => "Book",
            "ammo" => "Ammo",
            _ => "Clutter",
        };
        let editor_id = format!("{plugin_ns}:item_{stem}");
        let data = serde_json::json!({
            "item_class": item_class,
            "mesh_archetype": category,
            "mesh_path": rel_posix,
            "dimensions_m": dims,
            "parts": {},
            "colliders": [collider],
            "auto_discovered": true,
        });
        return Some((RecordType::Item, editor_id, data));
    }

    let prefix = if category.is_empty() || category == "meshes" {
        "object"
    } else {
        category.as_str()
    };
    let editor_id = format!("{plugin_ns}:{prefix}_{stem}");
    let data = serde_json::json!({
        "mesh_archetype": category,
        "mesh_path": rel_posix,
        "dimensions_m": dims,
        "colliders": [collider],
        "auto_discovered": true,
    });
    Some((RecordType::Object, editor_id, data))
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

fn scan_max_local_id(plugin_dir: &Path) -> u32 {
    let mut yaml_files = Vec::new();
    let records_root = plugin_dir.join("records");
    let is_records_root = records_root.is_dir();
    let scan_root = if is_records_root { &records_root } else { plugin_dir };
    if collect_yaml_files(scan_root, is_records_root, &mut yaml_files).is_err() {
        return 0;
    }
    let mut max_id = 0u32;
    for file in yaml_files {
        let Ok(raw) = fs::read_to_string(&file) else {
            continue;
        };
        let docs: Vec<AuthoringRecord> = serde_yaml::from_str::<AuthoringRecord>(&raw)
            .map(|single| vec![single])
            .or_else(|_| serde_yaml::from_str::<Vec<AuthoringRecord>>(&raw))
            .unwrap_or_default();
        for rec in docs {
            if rec.override_target.is_none() {
                if let Some(lid) = rec.local_id {
                    max_id = max_id.max(lid);
                }
            }
        }
    }
    max_id
}

fn collect_yaml_files(dir: &Path, is_records_root: bool, out: &mut Vec<PathBuf>) -> Result<(), String> {
    let mut entries: Vec<PathBuf> = fs::read_dir(dir)
        .map_err(|e| format!("Failed to read directory {}: {e}", dir.display()))?
        .filter_map(|res| res.ok().map(|e| e.path()))
        .collect();
    entries.sort();

    for path in entries {
        if path.is_dir() {
            if !is_records_root {
                let dir_name = path.file_name().and_then(|s| s.to_str()).unwrap_or("");
                if matches!(
                    dir_name,
                    "light_placer" | "meshes" | "textures" | "morphs" | "shaders" | "interface" | "animations"
                ) {
                    continue;
                }
            }
            collect_yaml_files(&path, is_records_root, out)?;
        } else if let Some(ext) = path.extension().and_then(|s| s.to_str()) {
            if ext.eq_ignore_ascii_case("yaml") || ext.eq_ignore_ascii_case("yml") {
                let name = path.file_name().and_then(|s| s.to_str()).unwrap_or("");
                if name != "plugin.yaml" && name != "elements.yaml" {
                    out.push(path);
                }
            }
        }
    }
    Ok(())
}

fn merge_json_value(dst: &mut serde_json::Value, patch: &serde_json::Value) {
    match (dst, patch) {
        (serde_json::Value::Object(dst_map), serde_json::Value::Object(patch_map)) => {
            for (k, v) in patch_map {
                if (k == "tracks" || k == "studio_body_sliders" || k == "studio_face_sliders") && v.is_object() {
                    dst_map.insert(k.clone(), v.clone());
                    continue;
                }
                match dst_map.get_mut(k) {
                    Some(existing) => merge_json_value(existing, v),
                    None => {
                        dst_map.insert(k.clone(), v.clone());
                    }
                }
            }
        }
        (dst_slot, patch_val) => {
            *dst_slot = patch_val.clone();
        }
    }
}

fn parse_resolved_data(
    record_type: RecordType,
    raw: &serde_json::Value,
) -> Result<ResolvedRecordData, String> {
    let tag = match record_type {
        RecordType::Object => "object",
        RecordType::Item => "item",
        RecordType::Actor => "actor",
        RecordType::Skeleton => "skeleton",
        RecordType::Physics => "physics",
        RecordType::Animation => "animation",
        RecordType::Monster => "monster",
        RecordType::Light => "light",
        RecordType::Particle => "particle",
        RecordType::Substance => "substance",
        RecordType::Soundscape => "soundscape",
        RecordType::Sound => "sound",
        RecordType::Prefab => "prefab",
        RecordType::Cell => "cell",
        RecordType::Weather => "weather",
        RecordType::Grade => "grade",
        RecordType::Wind => "wind",
        RecordType::Shader => "shader",
        RecordType::Article => "article",
        RecordType::Map => "map",
        RecordType::Board => "board",
        RecordType::Quest => "quest",
        RecordType::Scene => "scene",
    };

    let mut tagged = match raw {
        serde_json::Value::Object(map) => map.clone(),
        _ => return Err("Record 'data' must be a YAML mapping".to_string()),
    };
    tagged.insert(
        "kind".to_string(),
        serde_json::Value::String(tag.to_string()),
    );
    serde_json::from_value(serde_json::Value::Object(tagged))
        .map_err(|e| format!("Schema error for {:?}: {e}", record_type))
}

fn check_collider_defs(
    colliders: &[oasis_core::records::ColliderDef],
    plugin: &str,
    editor_id: &str,
    errors: &mut Vec<LintDiagnostic>,
) {
    use oasis_core::records::{ColliderMode, ColliderShapeDef};

    for (index, collider) in colliders.iter().enumerate() {
        let shape_valid = match collider.shape {
            ColliderShapeDef::Sphere { radius_m } => radius_m.is_finite() && radius_m > 0.0,
            ColliderShapeDef::Capsule {
                half_height_m,
                radius_m,
            } => {
                half_height_m.is_finite()
                    && half_height_m >= 0.0
                    && radius_m.is_finite()
                    && radius_m > 0.0
            }
            ColliderShapeDef::Box { half_extents_m } => {
                half_extents_m.iter().all(|v| v.is_finite() && *v > 0.0)
            }
        };
        let valid = collider.offset_m.iter().all(|v| v.is_finite())
            && collider.rotation_deg.iter().all(|v| v.is_finite())
            && collider.friction.is_finite()
            && (0.0..=2.0).contains(&collider.friction)
            && collider.restitution.is_finite()
            && (0.0..=1.0).contains(&collider.restitution)
            && shape_valid;
        if !valid {
            push_err(
                errors,
                "E_COLLIDER_INVALID",
                plugin,
                Path::new(editor_id),
                format!("Record '{editor_id}' collider {index} has invalid shape or contact values"),
            );
        }
    }
    if colliders
        .iter()
        .filter(|collider| collider.mode == ColliderMode::Dynamic)
        .count()
        > 1
    {
        push_err(
            errors,
            "E_COLLIDER_DYNAMIC_COUNT",
            plugin,
            Path::new(editor_id),
            format!("Record '{editor_id}' may define at most one dynamic collider"),
        );
    }
}

fn check_particle_emitter(
    definition: &oasis_core::records::ParticleEmitterDef,
    plugin: &str,
    editor_id: &str,
    errors: &mut Vec<LintDiagnostic>,
) {
    use oasis_core::particles::MAX_PARTICLE_CAPACITY;

    let vectors_finite = definition
        .initial_velocity_mps
        .iter()
        .chain(&definition.velocity_spread_mps)
        .chain(&definition.acceleration_mps2)
        .all(|v| v.is_finite());
    let colors_valid = definition
        .color_start_rgba
        .iter()
        .chain(&definition.color_end_rgba)
        .all(|v| v.is_finite() && (0.0..=1.0).contains(v));
    if !definition.emission_rate_hz.is_finite()
        || definition.emission_rate_hz < 0.0
        || !definition.lifetime_s.is_finite()
        || definition.lifetime_s <= 0.0
        || !vectors_finite
        || !definition.size_start_m.is_finite()
        || definition.size_start_m < 0.0
        || !definition.size_end_m.is_finite()
        || definition.size_end_m < 0.0
        || !colors_valid
        || !definition.emissive.is_finite()
        || definition.emissive < 0.0
        || !definition.temperature_k.is_finite()
        || definition.temperature_k < 0.0
        || !definition.gravity_scale.is_finite()
        || !definition.restitution.is_finite()
        || !(0.0..=1.0).contains(&definition.restitution)
        || !definition.friction.is_finite()
        || !(0.0..=1.0).contains(&definition.friction)
        || !definition.drag.is_finite()
        || definition.drag < 0.0
        || !definition.particle_radius_m.is_finite()
        || definition.particle_radius_m <= 0.0
        || definition.max_particles == 0
        || definition.max_particles > MAX_PARTICLE_CAPACITY
    {
        push_err(
            errors,
            "E_PARTICLE_INVALID",
            plugin,
            Path::new(editor_id),
            format!("Particle '{editor_id}' has invalid values or exceeds the per-emitter capacity of {MAX_PARTICLE_CAPACITY}"),
        );
    }
}

fn check_substance(
    definition: &oasis_core::records::SubstanceDef,
    elements: &oasis_core::elements::ElementTable,
    plugin: &str,
    editor_id: &str,
    errors: &mut Vec<LintDiagnostic>,
) {
    use oasis_core::records::SubstanceState;

    let finite_pos = |v: f32| v.is_finite() && v >= 0.0;
    let colors_valid = definition
        .color_rgba
        .iter()
        .all(|v| v.is_finite() && (0.0..=1.0).contains(v));
    let state_valid = match definition.state {
        SubstanceState::Fluid => {
            finite_pos(definition.viscosity_pa_s) && finite_pos(definition.surface_tension_n_m)
        }
        SubstanceState::Granular => {
            definition.friction_angle_deg.is_finite()
                && (0.0..90.0).contains(&definition.friction_angle_deg)
                && (0.0..=1.0).contains(&definition.cohesion)
        }
    };
    let elements_known = !definition.material_mg_per_liter.is_empty()
        && definition
            .material_mg_per_liter
            .keys()
            .all(|sym| elements.index_of(sym).is_some());
    if !(definition.density_kg_m3.is_finite() && definition.density_kg_m3 > 0.0)
        || !(definition.particle_radius_m.is_finite() && definition.particle_radius_m > 0.0)
        || !colors_valid
        || !state_valid
        || !elements_known
    {
        push_err(
            errors,
            "E_SUBSTANCE_INVALID",
            plugin,
            Path::new(editor_id),
            format!("Substance '{editor_id}' has invalid physical values or unknown element symbols in material_mg_per_liter"),
        );
    }
}

/// Reject collision masks with bits outside the known flag set (fail loud).
fn check_collision_flags(flags: u32, plugin: &str, editor_id: &str, errors: &mut Vec<LintDiagnostic>) {
    if flags & !oasis_core::records::collision::ALL != 0 {
        push_err(
            errors,
            "E_SCHEMA_INVALID",
            plugin,
            Path::new(editor_id),
            format!(
                "Record '{editor_id}' has unknown collision bits 0x{:08x} (known mask 0x{:08x})",
                flags & !oasis_core::records::collision::ALL,
                oasis_core::records::collision::ALL
            ),
        );
    }
}

fn check_part_elements(
    part_name: &str,
    mat: &BTreeMap<String, u64>,
    coat: &BTreeMap<String, u64>,
    elements: &ElementTable,
    plugin: &str,
    editor_id: &str,
    errors: &mut Vec<LintDiagnostic>,
) {
    for sym in mat.keys().chain(coat.keys()) {
        if elements.index_of(sym).is_none() {
            errors.push(LintDiagnostic {
                code: "E_ELEMENT_UNKNOWN".to_string(),
                severity: "error".to_string(),
                plugin: plugin.to_string(),
                file: editor_id.to_string(),
                message: format!(
                    "Record '{editor_id}' part '{part_name}' references unknown element '{sym}'"
                ),
            });
        }
    }
}

pub fn compile_plugins(
    loadorder_path: &Path,
) -> (ValidationReport, Option<OpakPayload>) {
    let mut errors = Vec::new();
    let mut warnings = Vec::new();

    let loadorder_raw = match fs::read_to_string(loadorder_path) {
        Ok(s) => s,
        Err(e) => {
            push_err(
                &mut errors,
                "E_LOADORDER_IO",
                "loadorder",
                loadorder_path,
                format!("Failed to read loadorder.yaml: {e}"),
            );
            return (
                ValidationReport {
                    ok: false,
                    errors,
                    warnings,
                    plugins: vec![],
                    record_count: 0,
                },
                None,
            );
        }
    };

    let loadorder: LoadOrderFile = match serde_yaml::from_str(&loadorder_raw) {
        Ok(lo) => lo,
        Err(e) => {
            push_err(
                &mut errors,
                "E_PARSE_ERROR",
                "loadorder",
                loadorder_path,
                format!("Invalid loadorder.yaml: {e}"),
            );
            return (
                ValidationReport {
                    ok: false,
                    errors,
                    warnings,
                    plugins: vec![],
                    record_count: 0,
                },
                None,
            );
        }
    };

    let roots = resolve_plugin_roots(loadorder_path);
    let base_dir = roots.first().cloned().unwrap_or_else(|| PathBuf::from("."));
    struct LoadedPlugin {
        manifest: PluginManifest,
        dirs: Vec<PathBuf>,
        full_slot: Option<u8>,
        light_slot: Option<u16>,
        slot_display: String,
    }

    let mut loaded_plugins: Vec<LoadedPlugin> = Vec::new();
    let mut seen_ids = BTreeSet::new();
    let mut seen_non_master = false;
    let mut next_full_slot: u16 = 0;
    let mut next_light_slot: u16 = 0;

    for entry in loadorder.plugins.iter().filter(|p| p.enabled) {
        let plugin_dirs: Vec<PathBuf> = roots.iter().map(|r| r.join(&entry.path)).filter(|d| d.is_dir()).collect();
        let primary_dir = plugin_dirs.first().cloned().unwrap_or_else(|| base_dir.join(&entry.path));
        let manifest_path = plugin_dirs.iter().rev().map(|d| d.join("plugin.yaml")).find(|m| m.is_file()).unwrap_or_else(|| primary_dir.join("plugin.yaml"));
        let manifest_raw = match fs::read_to_string(&manifest_path) {
            Ok(s) => s,
            Err(e) => {
                push_err(
                    &mut errors,
                    "E_PLUGIN_MISSING",
                    &entry.path,
                    &manifest_path,
                    format!("Missing plugin.yaml: {e}"),
                );
                continue;
            }
        };
        let manifest: PluginManifest = match serde_yaml::from_str(&manifest_raw) {
            Ok(m) => m,
            Err(e) => {
                push_err(
                    &mut errors,
                    "E_PARSE_ERROR",
                    &entry.path,
                    &manifest_path,
                    format!("Invalid plugin.yaml: {e}"),
                );
                continue;
            }
        };

        if !seen_ids.insert(manifest.id.clone()) {
            push_err(
                &mut errors,
                "E_DUPLICATE_PLUGIN",
                &manifest.id,
                &manifest_path,
                format!("Duplicate plugin id '{}'", manifest.id),
            );
            continue;
        }

        match manifest.kind {
            PluginKind::Master => {
                if seen_non_master {
                    push_err(
                        &mut errors,
                        "E_MASTER_ORDER",
                        &manifest.id,
                        &manifest_path,
                        format!(
                            "Master plugin '{}' appears after non-master plugins in loadorder.yaml",
                            manifest.id
                        ),
                    );
                }
            }
            PluginKind::Plugin | PluginKind::Light | PluginKind::Adaptive => {
                seen_non_master = true;
            }
        }

        // Verify all declared masters loaded strictly earlier (acyclic DAG).
        for req_master in &manifest.masters {
            if req_master == &manifest.id {
                push_err(
                    &mut errors,
                    "E_CYCLIC_MASTER",
                    &manifest.id,
                    &manifest_path,
                    format!("Plugin '{}' lists itself as a master", manifest.id),
                );
            } else if !loaded_plugins.iter().any(|p| &p.manifest.id == req_master) {
                push_err(
                    &mut errors,
                    "E_MISSING_MASTER",
                    &manifest.id,
                    &manifest_path,
                    format!(
                        "Plugin '{}' requires master '{}' to appear earlier in loadorder.yaml",
                        manifest.id, req_master
                    ),
                );
            }
        }

        let effective_kind = match manifest.kind {
            PluginKind::Adaptive => {
                if plugin_dirs.iter().map(|d| scan_max_local_id(d)).max().unwrap_or(0) <= 0xFFF {
                    PluginKind::Light
                } else {
                    PluginKind::Plugin
                }
            }
            other => other,
        };

        let (full_slot, light_slot, slot_display) = match effective_kind {
            PluginKind::Master | PluginKind::Plugin => {
                if next_full_slot > 0xFD {
                    push_err(
                        &mut errors,
                        "E_FULL_SLOT_OVERFLOW",
                        &manifest.id,
                        &manifest_path,
                        "Exceeded 254 full plugin slots (0x00..=0xFD)",
                    );
                    continue;
                }
                let s = next_full_slot as u8;
                next_full_slot += 1;
                (Some(s), None, format!("0x{s:02X}"))
            }
            PluginKind::Light | PluginKind::Adaptive => {
                if next_light_slot > 0xFFF {
                    push_err(
                        &mut errors,
                        "E_LIGHT_SLOT_OVERFLOW",
                        &manifest.id,
                        &manifest_path,
                        "Exceeded 4,096 light plugin slots (0xFE000..=0xFEFFF)",
                    );
                    continue;
                }
                let s = next_light_slot;
                next_light_slot += 1;
                (None, Some(s), format!("0xFE{s:03X}"))
            }
        };

        loaded_plugins.push(LoadedPlugin {
            manifest,
            dirs: plugin_dirs,
            full_slot,
            light_slot,
            slot_display,
        });
    }

    // Load periodic table from first plugin that defines elements.yaml
    let mut element_table: Option<ElementTable> = None;
    for lp in &loaded_plugins {
        let Some(el_path) = lp.dirs.iter().rev().map(|d| d.join("elements.yaml")).find(|f| f.is_file()) else { continue; };
        {
            match fs::read_to_string(&el_path) {
                Ok(raw) => match serde_yaml::from_str::<ElementsFile>(&raw) {
                    Ok(spec) => match ElementTable::from_file_spec(spec) {
                        Ok(tbl) => {
                            element_table = Some(tbl);
                            break;
                        }
                        Err(msg) => push_err(&mut errors, "E_ELEMENTS", &lp.manifest.id, &el_path, msg),
                    },
                    Err(e) => push_err(
                        &mut errors,
                        "E_PARSE_ERROR",
                        &lp.manifest.id,
                        &el_path,
                        format!("Invalid elements.yaml: {e}"),
                    ),
                },
                Err(e) => push_err(
                    &mut errors,
                    "E_ELEMENTS_IO",
                    &lp.manifest.id,
                    &el_path,
                    format!("Failed to read elements.yaml: {e}"),
                ),
            }
        }
    }

    let element_table = match element_table {
        Some(tbl) => tbl,
        None => {
            push_err(
                &mut errors,
                "E_ELEMENTS_MISSING",
                "core",
                loadorder_path,
                "No enabled plugin provides elements.yaml",
            );
            return (
                ValidationReport {
                    ok: false,
                    errors,
                    warnings,
                    plugins: vec![],
                    record_count: 0,
                },
                None,
            );
        }
    };

    let mut working_records: Vec<WorkingRecord> = Vec::new();
    let mut editor_to_idx: BTreeMap<String, usize> = BTreeMap::new();
    let mut plugin_record_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut explicit_referenced_meshes: BTreeSet<String> = BTreeSet::new();

    for lp in &loaded_plugins {
        let mut by_rel: BTreeMap<PathBuf, PathBuf> = BTreeMap::new();
        for pdir in &lp.dirs {
            let records_root = pdir.join("records");
            let is_records_root = records_root.is_dir();
            let scan_root = if is_records_root { &records_root } else { pdir };
            let mut layer_files = Vec::new();
            if collect_yaml_files(scan_root, is_records_root, &mut layer_files).is_ok() {
                for f in layer_files {
                    let rel = f.strip_prefix(pdir).unwrap_or(&f).to_path_buf();
                    by_rel.insert(rel, f);
                }
            }
        }
        for file in by_rel.into_values() {
            let Ok(raw) = fs::read_to_string(&file) else { continue; };
            let docs: Vec<AuthoringRecord> = serde_yaml::from_str::<AuthoringRecord>(&raw)
                .map(|s| vec![s])
                .or_else(|_| serde_yaml::from_str::<Vec<AuthoringRecord>>(&raw))
                .unwrap_or_default();
            for rec in docs {
                collect_value_mesh_refs(&rec.data, &mut explicit_referenced_meshes);
            }
        }
    }

    let default_elem_sym = element_table
        .elements
        .first()
        .map(|e| e.symbol.as_str())
        .unwrap_or("Fe");

    for lp in &loaded_plugins {
        let mut by_rel: BTreeMap<PathBuf, PathBuf> = BTreeMap::new();
        let mut scan_ok = true;
        for pdir in &lp.dirs {
            let records_root = pdir.join("records");
            let is_records_root = records_root.is_dir();
            let scan_root = if is_records_root { &records_root } else { pdir };
            let mut layer_files = Vec::new();
            if let Err(e) = collect_yaml_files(scan_root, is_records_root, &mut layer_files) {
                push_err(&mut errors, "E_PLUGIN_IO", &lp.manifest.id, scan_root, e);
                scan_ok = false;
                break;
            }
            for f in layer_files {
                let rel = f.strip_prefix(pdir).unwrap_or(&f).to_path_buf();
                by_rel.insert(rel, f);
            }
        }
        if !scan_ok { continue; }
        let yaml_files: Vec<PathBuf> = by_rel.into_values().collect();
        let mut seen_local_ids = BTreeSet::new();
        let mut seen_overrides = BTreeSet::new();

        for file in yaml_files {
            let raw = match fs::read_to_string(&file) {
                Ok(s) => s,
                Err(e) => {
                    push_err(
                        &mut errors,
                        "E_RECORD_IO",
                        &lp.manifest.id,
                        &file,
                        format!("Failed to read record file: {e}"),
                    );
                    continue;
                }
            };

            let docs: Vec<AuthoringRecord> = match serde_yaml::from_str::<AuthoringRecord>(&raw) {
                Ok(single) => vec![single],
                Err(single_err) => match serde_yaml::from_str::<Vec<AuthoringRecord>>(&raw) {
                    Ok(list) => list,
                    Err(list_err) => {
                        let diag = if raw.trim_start().starts_with('-') {
                            list_err
                        } else {
                            single_err
                        };
                        push_err(
                            &mut errors,
                            "E_PARSE_ERROR",
                            &lp.manifest.id,
                            &file,
                            format!("Invalid record YAML: {diag}"),
                        );
                        continue;
                    }
                },
            };

            for rec in docs {
                if let Some(target_editor_id) = &rec.override_target {
                    if !seen_overrides.insert(target_editor_id.clone()) {
                        push_err(
                            &mut errors,
                            "E_DUPLICATE_OVERRIDE",
                            &lp.manifest.id,
                            &file,
                            format!(
                                "Duplicate override for '{target_editor_id}' in plugin '{}'",
                                lp.manifest.id
                            ),
                        );
                        continue;
                    }
                    let Some(&idx) = editor_to_idx.get(target_editor_id) else {
                        push_err(
                            &mut errors,
                            "E_DANGLING_REF",
                            &lp.manifest.id,
                            &file,
                            format!("Override target '{target_editor_id}' does not exist in earlier masters"),
                        );
                        continue;
                    };

                    let existing = &mut working_records[idx];
                    if existing.record_type != rec.record_type {
                        push_err(
                            &mut errors,
                            "E_OVERRIDE_TYPE_MISMATCH",
                            &lp.manifest.id,
                            &file,
                            format!(
                                "Override '{target_editor_id}' has type {:?}, expected {:?}",
                                rec.record_type, existing.record_type
                            ),
                        );
                        continue;
                    }

                    let prev_data = existing.raw_data.clone();
                    let prev_disabled = existing.disabled;
                    let prev_deleted = existing.deleted;

                    merge_json_value(&mut existing.raw_data, &rec.data);
                    if let Some(d) = rec.disabled {
                        existing.disabled = d;
                    }
                    if let Some(del) = rec.deleted {
                        existing.deleted = del;
                    }

                    let overrides_local_asset = value_references_local_asset(&rec.data, &lp.dirs);
                    if existing.raw_data == prev_data
                        && existing.disabled == prev_disabled
                        && existing.deleted == prev_deleted
                        && !overrides_local_asset
                    {
                        push_warn(
                            &mut warnings,
                            "W_ITM_OVERRIDE",
                            &lp.manifest.id,
                            &file,
                            format!(
                                "Identical-to-master override on '{target_editor_id}' in plugin '{}'",
                                lp.manifest.id
                            ),
                        );
                    }

                    existing.winning_plugin = lp.manifest.id.clone();
                    existing.override_chain.push(lp.manifest.id.clone());
                    *plugin_record_counts.entry(lp.manifest.id.clone()).or_insert(0) += 1;
                    continue;
                }

                // New record definition
                let (Some(local_id), Some(editor_id)) = (rec.local_id, rec.editor_id.clone()) else {
                    push_err(
                        &mut errors,
                        "E_RECORD_ID_MISSING",
                        &lp.manifest.id,
                        &file,
                        "New record must specify both 'local_id' and 'editor_id' (or 'override')",
                    );
                    continue;
                };

                if !seen_local_ids.insert(local_id) {
                    push_err(
                        &mut errors,
                        "E_DUPLICATE_LOCAL_ID",
                        &lp.manifest.id,
                        &file,
                        format!("Duplicate local_id 0x{local_id:X} in plugin '{}'", lp.manifest.id),
                    );
                    continue;
                }
                if editor_to_idx.contains_key(&editor_id) {
                    push_err(
                        &mut errors,
                        "E_DUPLICATE_EDITOR_ID",
                        &lp.manifest.id,
                        &file,
                        format!("Duplicate editor_id '{editor_id}'"),
                    );
                    continue;
                }

                let form_id = match (lp.full_slot, lp.light_slot) {
                    (Some(slot), None) => match FormId::new_full(slot, local_id) {
                        Ok(fid) => fid,
                        Err(e) => {
                            push_err(&mut errors, "E_FORM_ID", &lp.manifest.id, &file, e.to_string());
                            continue;
                        }
                    },
                    (None, Some(lslot)) => match FormId::new_light(lslot, local_id) {
                        Ok(fid) => fid,
                        Err(e) => {
                            push_err(
                                &mut errors,
                                "E_LIGHT_ID_OVERFLOW",
                                &lp.manifest.id,
                                &file,
                                e.to_string(),
                            );
                            continue;
                        }
                    },
                    _ => continue,
                };

                let idx = working_records.len();
                editor_to_idx.insert(editor_id.clone(), idx);
                working_records.push(WorkingRecord {
                    form_id,
                    editor_id,
                    record_type: rec.record_type,
                    disabled: rec.disabled.unwrap_or(false),
                    deleted: rec.deleted.unwrap_or(false),
                    defining_plugin: lp.manifest.id.clone(),
                    winning_plugin: lp.manifest.id.clone(),
                    override_chain: vec![lp.manifest.id.clone()],
                    raw_data: rec.data,
                });
                *plugin_record_counts.entry(lp.manifest.id.clone()).or_insert(0) += 1;
            }
        }

        // Zero-YAML .glb / .vrm auto-discovery for unreferenced meshes in <plugin>/meshes/**
        let mut mesh_by_rel: BTreeMap<String, PathBuf> = BTreeMap::new();
        for pdir in &lp.dirs {
            let meshes_root = pdir.join("meshes");
            if !meshes_root.is_dir() {
                continue;
            }
            let mut mfiles = Vec::new();
            if collect_mesh_files_recursive(&meshes_root, &mut mfiles).is_ok() {
                for f in mfiles {
                    if let Ok(rel) = f.strip_prefix(pdir) {
                        let rel_posix = rel.to_string_lossy().replace('\\', "/");
                        mesh_by_rel.insert(rel_posix, f);
                    }
                }
            }
        }

        let plugin_ns = lp
            .manifest
            .id
            .split('.')
            .next()
            .unwrap_or(&lp.manifest.id)
            .to_ascii_lowercase();
        let mut next_auto_local_id = 1u32;
        for (rel_posix, disk_path) in mesh_by_rel {
            let rel_low = rel_posix.to_ascii_lowercase();
            if explicit_referenced_meshes.contains(&rel_low) {
                continue;
            }
            let Some((record_type, base_editor_id, raw_data)) =
                synthesize_auto_glb_record(&rel_posix, &disk_path, &plugin_ns, default_elem_sym)
            else {
                continue;
            };
            let mut editor_id = base_editor_id.clone();
            let mut suffix = 2u32;
            while editor_to_idx.contains_key(&editor_id) {
                editor_id = format!("{base_editor_id}_{suffix}");
                suffix += 1;
            }
            while seen_local_ids.contains(&next_auto_local_id) {
                next_auto_local_id = next_auto_local_id.saturating_add(1);
            }
            let local_id = next_auto_local_id;
            seen_local_ids.insert(local_id);

            let form_id = match (lp.full_slot, lp.light_slot) {
                (Some(slot), None) => match FormId::new_full(slot, local_id) {
                    Ok(fid) => fid,
                    Err(_) => continue,
                },
                (None, Some(lslot)) => match FormId::new_light(lslot, local_id) {
                    Ok(fid) => fid,
                    Err(_) => continue,
                },
                _ => continue,
            };

            explicit_referenced_meshes.insert(rel_low);
            let idx = working_records.len();
            editor_to_idx.insert(editor_id.clone(), idx);
            working_records.push(WorkingRecord {
                form_id,
                editor_id,
                record_type,
                disabled: false,
                deleted: false,
                defining_plugin: lp.manifest.id.clone(),
                winning_plugin: lp.manifest.id.clone(),
                override_chain: vec![lp.manifest.id.clone()],
                raw_data,
            });
            *plugin_record_counts.entry(lp.manifest.id.clone()).or_insert(0) += 1;
        }
    }

    // Typed resolution + cross-reference + element/PBR checks
    let mut resolved_records = Vec::with_capacity(working_records.len());
    for wr in &working_records {
        match parse_resolved_data(wr.record_type, &wr.raw_data) {
            Ok(data) => resolved_records.push(ResolvedRecord {
                form_id: wr.form_id,
                editor_id: wr.editor_id.clone(),
                record_type: wr.record_type,
                disabled: wr.disabled,
                deleted: wr.deleted,
                defining_plugin: wr.defining_plugin.clone(),
                winning_plugin: wr.winning_plugin.clone(),
                override_chain: wr.override_chain.clone(),
                data,
            }),
            Err(msg) => {
                push_err(
                    &mut errors,
                    "E_SCHEMA_INVALID",
                    &wr.winning_plugin,
                    Path::new(&wr.editor_id),
                    format!("Record '{}': {msg}", wr.editor_id),
                );
            }
        }
    }

    let mut active_by_editor: BTreeMap<String, &ResolvedRecord> = BTreeMap::new();
    let mut entity_data: BTreeMap<String, serde_json::Value> = BTreeMap::new();
    for rec in &resolved_records {
        active_by_editor.insert(rec.editor_id.clone(), rec);
    }

    let check_ref = |target: &str,
                     referrer_plugin: &str,
                     referrer_id: &str,
                     errors: &mut Vec<LintDiagnostic>| {
        match active_by_editor.get(target) {
            None => errors.push(LintDiagnostic {
                code: "E_DANGLING_REF".to_string(),
                severity: "error".to_string(),
                plugin: referrer_plugin.to_string(),
                file: referrer_id.to_string(),
                message: format!("Record '{referrer_id}' references missing record '{target}'"),
            }),
            Some(found) if found.deleted => errors.push(LintDiagnostic {
                code: "E_UDR_DELETED_REF".to_string(),
                severity: "error".to_string(),
                plugin: referrer_plugin.to_string(),
                file: referrer_id.to_string(),
                message: format!(
                    "UDR error: '{referrer_id}' references deleted record '{target}' (use disabled: true instead)"
                ),
            }),
            Some(_) => {}
        }
    };

    let check_typed_ref = |target: &str,
                           expected: RecordType,
                           referrer_plugin: &str,
                           referrer_id: &str,
                           errors: &mut Vec<LintDiagnostic>| {
        check_ref(target, referrer_plugin, referrer_id, errors);
        if let Some(found) = active_by_editor.get(target) {
            if !found.deleted && found.record_type != expected {
                push_err(
                    errors,
                    "E_REF_TYPE_MISMATCH",
                    referrer_plugin,
                    Path::new(referrer_id),
                    format!(
                        "Record '{referrer_id}' reference '{target}' has type {:?}, expected {:?}",
                        found.record_type, expected
                    ),
                );
            }
        }
    };

    let mounted_dirs: Vec<(String, PathBuf)> = loaded_plugins
        .iter()
        .flat_map(|lp| lp.dirs.iter().map(move |d| (lp.manifest.id.clone(), d.clone())))
        .collect();
    let vfs = match OasisVfs::from_plugin_dirs(base_dir.clone(), &mounted_dirs) {
        Ok(v) => v,
        Err(msg) => {
            push_err(&mut errors, "E_VFS", "vfs", loadorder_path, msg);
            OasisVfs::default()
        }
    };

    let check_vfs_asset = |vpath: &str,
                           plugin: &str,
                           rec_id: &str,
                           errors: &mut Vec<LintDiagnostic>| {
        match vfs.resolve(vpath) {
            Ok(Some(_)) => {}
            Ok(None) => errors.push(LintDiagnostic {
                code: "E_ASSET_MISSING".to_string(),
                severity: "error".to_string(),
                plugin: plugin.to_string(),
                file: rec_id.to_string(),
                message: format!("Record '{rec_id}' references missing VFS asset '{vpath}'"),
            }),
            Err(e) => errors.push(LintDiagnostic {
                code: "E_ASSET_PATH".to_string(),
                severity: "error".to_string(),
                plugin: plugin.to_string(),
                file: rec_id.to_string(),
                message: e,
            }),
        }
    };

    const ALLOWED_ITEM_APPAREL_SLOTS: &[&str] = &[
        "head",
        "head_mount",
        "hair",
        "upper_body",
        "lower_body",
        "footwear",
        "outfit",
        "torso",
        "swimwear",
        "waist_wrap",
        "eyebrows",
        "brows",
        "facial_hair",
        "ears",
        "back",
        "wings",
        "tail",
        "pelvis",
        "pelvis_attachment",
    ];
    const ALLOWED_ACTOR_BODY_MESH_SLOTS: &[&str] = &[
        "body",
        "head",
        "head_mount",
        "hair",
        "upper_body",
        "lower_body",
        "footwear",
        "outfit",
        "eyes",
        "lashes",
        "brows",
        "eyebrows",
        "mouth",
        "facial_hair",
        "ears",
        "cap",
        "hat",
        "back",
        "wings",
        "tail",
        "pelvis",
        "genital",
        "pelvis_attachment",
    ];

    let validate_cloth_sim_cfg = |cs: &oasis_core::records::ClothSimConfig,
                                  subject: &str,
                                  plugin: &str,
                                  rec_id: &str,
                                  errors: &mut Vec<LintDiagnostic>| {
        const ALLOWED_PIN_MODES: &[&str] = &["waistband_y", "bone_weight", "top_ring", "socket_y"];
        const ALLOWED_COLLIDER_GROUPS: &[&str] = &[
            "pelvis", "thighs", "calves", "torso", "head", "neck", "chest", "arms",
        ];
        if !ALLOWED_PIN_MODES.contains(&cs.pin_mode.trim()) {
            push_err(
                errors,
                "E_SCHEMA_INVALID",
                plugin,
                Path::new(rec_id),
                format!(
                    "{subject} cloth_sim.pin_mode '{}' is not in {:?}",
                    cs.pin_mode, ALLOWED_PIN_MODES
                ),
            );
        }
        if !cs.pin_threshold.is_finite()
            || !cs.structural_compliance.is_finite()
            || cs.structural_compliance < 0.0
            || !cs.shear_compliance.is_finite()
            || cs.shear_compliance < 0.0
            || !cs.bend_compliance.is_finite()
            || cs.bend_compliance < 0.0
            || !cs.damping.is_finite()
            || !(0.0..=1.0).contains(&cs.damping)
            || !cs.world_velocity_scale.is_finite()
            || !(0.0..=1.0).contains(&cs.world_velocity_scale)
            || !cs.thickness_m.is_finite()
            || !(0.0..=0.05).contains(&cs.thickness_m)
        {
            push_err(
                errors,
                "E_SCHEMA_INVALID",
                plugin,
                Path::new(rec_id),
                format!("{subject} cloth_sim numeric parameters out of range"),
            );
        }
        for grp in &cs.collider_groups {
            if !ALLOWED_COLLIDER_GROUPS.contains(&grp.trim()) {
                push_err(
                    errors,
                    "E_SCHEMA_INVALID",
                    plugin,
                    Path::new(rec_id),
                    format!(
                        "{subject} cloth_sim.collider_groups entry '{}' is not in {:?}",
                        grp, ALLOWED_COLLIDER_GROUPS
                    ),
                );
            }
        }
    };

    for rec in &resolved_records {
        if rec.deleted {
            continue;
        }
        match &rec.data {
            ResolvedRecordData::Item {
                mesh_path,
                apparel_slot,
                worn_mesh_path,
                hide_slots,
                cloth_sim,
                jiggle_enabled: _,
                activators: _,
                parts,
                collision_flags,
                creation_rule,
                colliders,
                ammo,
                consumable,
                ..
            } => {
                check_collision_flags(
                    *collision_flags,
                    &rec.winning_plugin,
                    &rec.editor_id,
                    &mut errors,
                );
                check_collider_defs(colliders, &rec.winning_plugin, &rec.editor_id, &mut errors);
                if let Some(ammo_spec) = ammo {
                    if ammo_spec.count == 0
                        || !ammo_spec.recovery_chance.is_finite()
                        || !(0.0..=1.0).contains(&ammo_spec.recovery_chance)
                    {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Item '{}' ammo requires count > 0 and recovery_chance in 0..=1",
                                rec.editor_id
                            ),
                        );
                    }
                }
                if let Some(cons) = consumable {
                    if cons.max_hold_stack == 0 {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!("Consumable Item '{}' max_hold_stack must be > 0", rec.editor_id),
                        );
                    }
                }
                if let Some(slot) = apparel_slot.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                    if !ALLOWED_ITEM_APPAREL_SLOTS.contains(&slot) {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Item '{}' apparel_slot '{}' is not in allowed slots {:?}",
                                rec.editor_id, slot, ALLOWED_ITEM_APPAREL_SLOTS
                            ),
                        );
                    }
                }
                for hs in hide_slots {
                    let h = hs.trim();
                    if !ALLOWED_ACTOR_BODY_MESH_SLOTS.contains(&h) {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Item '{}' hide_slots entry '{}' is not in allowed slots {:?}",
                                rec.editor_id, hs, ALLOWED_ACTOR_BODY_MESH_SLOTS
                            ),
                        );
                    }
                }
                if let Some(cs) = cloth_sim {
                    let subj = format!("Item '{}'", rec.editor_id);
                    validate_cloth_sim_cfg(cs, &subj, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if let Some(mp) = mesh_path {
                    check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if let Some(wmp) = worn_mesh_path {
                    check_vfs_asset(wmp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                for (pname, part) in parts {
                    check_part_elements(
                        pname,
                        &part.material_mg,
                        &part.surface_coat_mg,
                        &element_table,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                    for opt_map in [&part.diffuse_map, &part.normal_map, &part.pbr_map, &part.emissive_map] {
                        if let Some(mp) = opt_map {
                            check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                        }
                    }
                }
                if let Some(rule) = creation_rule {
                    for pool_ref in &rule.requires_local_pool {
                        check_ref(pool_ref, &rec.winning_plugin, &rec.editor_id, &mut errors);
                    }
                    for sym in rule.waste_byproduct_mg.keys() {
                        if element_table.index_of(sym).is_none() {
                            push_err(
                                &mut errors,
                                "E_ELEMENT_UNKNOWN",
                                &rec.winning_plugin,
                                Path::new(&rec.editor_id),
                                format!("Unknown waste byproduct element '{sym}' in '{}'", rec.editor_id),
                            );
                        }
                    }
                }
            }
            ResolvedRecordData::Object {
                mesh_path,
                parts,
                activators: _,
                light,
                collision_flags,
                colliders,
                ..
            } => {
                check_collision_flags(
                    *collision_flags,
                    &rec.winning_plugin,
                    &rec.editor_id,
                    &mut errors,
                );
                check_collider_defs(colliders, &rec.winning_plugin, &rec.editor_id, &mut errors);
                if let Some(light_id) = light {
                    check_typed_ref(
                        light_id,
                        RecordType::Light,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                }
                if let Some(mp) = mesh_path {
                    check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                for (pname, part) in parts {
                    check_part_elements(
                        pname,
                        &part.material_mg,
                        &part.surface_coat_mg,
                        &element_table,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                    for opt_map in [
                        &part.diffuse_map,
                        &part.normal_map,
                        &part.pbr_map,
                        &part.emissive_map,
                    ] {
                        if let Some(mp) = opt_map {
                            check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                        }
                    }
                }
            }
            ResolvedRecordData::Prefab {
                mesh_path,
                parts,
                activators: _,
                collision_flags,
                walk_surface,
                ..
            } => {
                check_collision_flags(
                    *collision_flags,
                    &rec.winning_plugin,
                    &rec.editor_id,
                    &mut errors,
                );
                if let Some(mp) = mesh_path {
                    check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if let Some(ws) = walk_surface {
                    if ws.end_y_m < ws.start_y_m {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Prefab '{}' walk_surface end_y_m ({}) is below start_y_m ({})",
                                rec.editor_id, ws.end_y_m, ws.start_y_m
                            ),
                        );
                    }
                }
                for (pname, part) in parts {
                    check_part_elements(
                        pname,
                        &part.material_mg,
                        &part.surface_coat_mg,
                        &element_table,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                    for opt_map in [&part.diffuse_map, &part.normal_map, &part.pbr_map, &part.emissive_map] {
                        if let Some(mp) = opt_map {
                            check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                        }
                    }
                }
            }
            ResolvedRecordData::Actor {
                mind,
                scale,
                body_parts,
                skin_albedo_path,
                skin_normal_path,
                skin_sss_path,
                skeleton_path,
                body_meshes,
                body_morphs,
                studio_body_sliders,
                studio_face_sliders,
                anim_rules_path,
                starting_outfit,
                ..
            } => {
                if let Some(sc) = scale {
                    if !sc.is_finite() || !(0.5..=1.5).contains(sc) {
                        push_err(
                            &mut errors,
                            "E_PBR_BOUNDS",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!("Actor '{}' scale {sc} outside 0.5..=1.5", rec.editor_id),
                        );
                    }
                }
                for (name, w) in body_morphs {
                    if !w.is_finite() || !(0.0..=1.0).contains(w) {
                        push_err(
                            &mut errors,
                            "E_PBR_BOUNDS",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!("Actor '{}' body_morphs '{name}' weight {w} outside 0..=1", rec.editor_id),
                        );
                    }
                }
                for (map_name, sliders) in [
                    ("studio_body_sliders", studio_body_sliders),
                    ("studio_face_sliders", studio_face_sliders),
                ] {
                    for (name, w) in sliders {
                        if !w.is_finite() || !(-1.5..=1.5).contains(w) {
                            push_err(
                                &mut errors,
                                "E_PBR_BOUNDS",
                                &rec.winning_plugin,
                                Path::new(&rec.editor_id),
                                format!(
                                    "Actor '{}' {} '{}' weight {w} outside -1.5..=1.5",
                                    rec.editor_id, map_name, name
                                ),
                            );
                        }
                    }
                }
                let _ = &mind.packages;
                for opt_tex in [skin_albedo_path, skin_normal_path, skin_sss_path] {
                    if let Some(tp) = opt_tex {
                        check_vfs_asset(tp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                    }
                }
                if let Some(sp) = skeleton_path {
                    check_vfs_asset(sp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                for (slot, entry) in body_meshes {
                    if !ALLOWED_ACTOR_BODY_MESH_SLOTS.contains(&slot.as_str()) {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Actor '{}' body_meshes slot '{}' is not in allowed slots {:?}",
                                rec.editor_id, slot, ALLOWED_ACTOR_BODY_MESH_SLOTS
                            ),
                        );
                    }
                    check_vfs_asset(entry.path(), &rec.winning_plugin, &rec.editor_id, &mut errors);
                    if let Some(cs) = entry.cloth_sim() {
                        let subj = format!("Actor '{}' body_meshes['{}']", rec.editor_id, slot);
                        validate_cloth_sim_cfg(cs, &subj, &rec.winning_plugin, &rec.editor_id, &mut errors);
                    }
                }
                if let Some(ap) = anim_rules_path {
                    check_vfs_asset(ap, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                for outfit_item in starting_outfit {
                    check_typed_ref(
                        outfit_item,
                        RecordType::Item,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                }
                for (pname, part) in body_parts {
                    check_part_elements(
                        pname,
                        &part.material_mg,
                        &part.surface_coat_mg,
                        &element_table,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                    for opt_map in [&part.diffuse_map, &part.normal_map, &part.pbr_map, &part.emissive_map] {
                        if let Some(mp) = opt_map {
                            check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                        }
                    }
                }
            }
            ResolvedRecordData::Skeleton { skeleton_path, .. } => {
                check_vfs_asset(skeleton_path, &rec.winning_plugin, &rec.editor_id, &mut errors);
            }
            ResolvedRecordData::Animation {
                clip_name,
                duration_s,
                clip_path,
                ..
            } => {
                if clip_name.trim().is_empty() {
                    push_err(
                        &mut errors,
                        "E_ANIM_CLIP_NAME",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Animation '{}' must specify a non-empty clip_name", rec.editor_id),
                    );
                }
                if *duration_s <= 0.0 {
                    push_err(
                        &mut errors,
                        "E_ANIM_DURATION",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Animation '{}' duration_s must be > 0, got {duration_s}", rec.editor_id),
                    );
                }
                if let Some(cp) = clip_path {
                    check_vfs_asset(cp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
            }
            ResolvedRecordData::Monster {
                mesh_path,
                parts,
                data_path,
                ..
            } => {
                check_vfs_asset(mesh_path, &rec.winning_plugin, &rec.editor_id, &mut errors);
                if parts.is_empty() {
                    push_err(
                        &mut errors,
                        "E_RECIPE_EMPTY",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Monster '{}' must define at least one part composition", rec.editor_id),
                    );
                }
                for (pname, part) in parts {
                    check_part_elements(
                        pname,
                        &part.material_mg,
                        &part.surface_coat_mg,
                        &element_table,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                    for opt_map in [&part.diffuse_map, &part.normal_map, &part.pbr_map, &part.emissive_map] {
                        if let Some(mp) = opt_map {
                            check_vfs_asset(mp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                        }
                    }
                }
                if let Some(dp) = data_path {
                    check_vfs_asset(dp, &rec.winning_plugin, &rec.editor_id, &mut errors);
                    if let Ok(raw_json) = vfs.read_to_string(dp) {
                        match serde_json::from_str::<serde_json::Value>(&raw_json) {
                            Ok(val) => {
                                entity_data.insert(rec.editor_id.clone(), val);
                            }
                            Err(e) => {
                                push_err(
                                    &mut errors,
                                    "E_DATA_JSON_INVALID",
                                    &rec.winning_plugin,
                                    Path::new(&rec.editor_id),
                                    format!("Invalid JSON data asset '{dp}' for '{}': {e}", rec.editor_id),
                                );
                            }
                        }
                    }
                }
            }
            ResolvedRecordData::Light { .. } => {}
            ResolvedRecordData::Particle { definition, .. } => {
                check_particle_emitter(
                    definition,
                    &rec.winning_plugin,
                    &rec.editor_id,
                    &mut errors,
                );
                if let Some(sub_id) = definition.substance.as_deref() {
                    check_typed_ref(sub_id, RecordType::Substance, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if let Some(impact_id) = definition.impact_emitter.as_deref() {
                    check_typed_ref(impact_id, RecordType::Particle, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
            }
            ResolvedRecordData::Substance { definition, .. } => {
                check_substance(
                    definition,
                    &element_table,
                    &rec.winning_plugin,
                    &rec.editor_id,
                    &mut errors,
                );
            }
            ResolvedRecordData::Soundscape {
                ambient_clip_path,
                music_clip_path,
                volume,
                crossfade_s,
                ..
            } => {
                for clip_path in [ambient_clip_path, music_clip_path].into_iter().flatten() {
                    check_vfs_asset(clip_path, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if !volume.is_finite() || !(0.0..=1.0).contains(volume) {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Soundscape '{}' volume must be between 0 and 1", rec.editor_id),
                    );
                }
                if !crossfade_s.is_finite() || *crossfade_s < 0.0 {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Soundscape '{}' crossfade_s must be >= 0", rec.editor_id),
                    );
                }
            }
            ResolvedRecordData::Sound {
                clip_path,
                pitch_jitter,
                max_distance_m,
                volume,
                category,
                ..
            } => {
                check_vfs_asset(clip_path, &rec.winning_plugin, &rec.editor_id, &mut errors);
                if !pitch_jitter.is_finite() || !(0.0..=1.0).contains(pitch_jitter) {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Sound '{}' pitch_jitter must be between 0 and 1", rec.editor_id),
                    );
                }
                if !max_distance_m.is_finite() || *max_distance_m <= 0.0 {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Sound '{}' max_distance_m must be > 0", rec.editor_id),
                    );
                }
                if !volume.is_finite() || !(0.0..=1.0).contains(volume) {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Sound '{}' volume must be between 0 and 1", rec.editor_id),
                    );
                }
                if category.trim().is_empty() {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Sound '{}' category must not be empty", rec.editor_id),
                    );
                }
            }
            ResolvedRecordData::Cell {
                weather,
                location_grade,
                water_pool,
                soundscape,
                placed_refs,
                world_origin_m,
                linked_cells,
                monster_spawns,
                ..
            } => {
                if let Some(w) = weather {
                    check_ref(w, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if let Some(lg) = location_grade {
                    check_ref(lg, &rec.winning_plugin, &rec.editor_id, &mut errors);
                }
                if let Some(soundscape) = soundscape {
                    check_typed_ref(
                        soundscape,
                        RecordType::Soundscape,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                }
                let mut seen_ref_ids = std::collections::HashSet::new();
                for pr in placed_refs {
                    if !seen_ref_ids.insert(pr.ref_id.as_str()) {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Cell '{}' contains duplicate placed_ref ref_id '{}'",
                                rec.editor_id, pr.ref_id
                            ),
                        );
                    }
                    check_ref(&pr.base, &rec.winning_plugin, &rec.editor_id, &mut errors);
                    if let Some(warp) = &pr.door_warp {
                        check_typed_ref(
                            &warp.target_cell,
                            RecordType::Cell,
                            &rec.winning_plugin,
                            &rec.editor_id,
                            &mut errors,
                        );
                    }
                }
                for linked in linked_cells {
                    check_typed_ref(
                        linked,
                        RecordType::Cell,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                }
                if !linked_cells.is_empty() && world_origin_m.is_none() {
                    push_err(
                        &mut errors,
                        "E_SCHEMA_INVALID",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!(
                            "Cell '{}' links {} neighbor(s) but has no world_origin_m frame",
                            rec.editor_id,
                            linked_cells.len()
                        ),
                    );
                }
                if let Some(wp) = water_pool {
                    for flora in &wp.floating_flora {
                        check_vfs_asset(
                            &flora.mesh_path,
                            &rec.winning_plugin,
                            &rec.editor_id,
                            &mut errors,
                        );
                        if flora.count > 512 {
                            push_err(
                                &mut errors,
                                "E_SCHEMA_INVALID",
                                &rec.winning_plugin,
                                Path::new(&rec.editor_id),
                                format!(
                                    "Cell '{}' floating_flora '{}' count {} exceeds 512",
                                    rec.editor_id, flora.id, flora.count
                                ),
                            );
                        }
                        if !flora.scale_range[0].is_finite()
                            || !flora.scale_range[1].is_finite()
                            || flora.scale_range[0] <= 0.0
                            || flora.scale_range[1] < flora.scale_range[0]
                        {
                            push_err(
                                &mut errors,
                                "E_SCHEMA_INVALID",
                                &rec.winning_plugin,
                                Path::new(&rec.editor_id),
                                format!(
                                    "Cell '{}' floating_flora '{}' invalid scale_range {:?}",
                                    rec.editor_id, flora.id, flora.scale_range
                                ),
                            );
                        }
                    }
                }
                for spawn in monster_spawns {
                    check_typed_ref(
                        &spawn.monster_id,
                        RecordType::Monster,
                        &rec.winning_plugin,
                        &rec.editor_id,
                        &mut errors,
                    );
                    if !spawn.interval_range_s[0].is_finite()
                        || !spawn.interval_range_s[1].is_finite()
                        || spawn.interval_range_s[0] <= 0.0
                        || spawn.interval_range_s[1] < spawn.interval_range_s[0]
                    {
                        push_err(
                            &mut errors,
                            "E_SCHEMA_INVALID",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Cell '{}' monster_spawns '{}' invalid interval_range_s {:?}",
                                rec.editor_id, spawn.monster_id, spawn.interval_range_s
                            ),
                        );
                    }
                }
            }
            ResolvedRecordData::Weather {
                precipitation_element: Some(sym),
                ..
            } => {
                if element_table.index_of(sym).is_none() {
                    push_err(
                        &mut errors,
                        "E_ELEMENT_UNKNOWN",
                        &rec.winning_plugin,
                        Path::new(&rec.editor_id),
                        format!("Unknown precipitation element '{sym}' in '{}'", rec.editor_id),
                    );
                }
            }
            ResolvedRecordData::Grade {
                ambient_rgb,
                accent_rgb,
                ..
            } => {
                for c in ambient_rgb.iter().chain(accent_rgb.iter()) {
                    if !(*c >= 0.0 && *c <= 1.0) {
                        push_err(
                            &mut errors,
                            "E_PBR_BOUNDS",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!("Grade RGB channel {c} outside 0..=1 in '{}'", rec.editor_id),
                        );
                    }
                }
            }
            ResolvedRecordData::Article { blocks, .. } => {
                for block in blocks {
                    if block.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Article '{}' block '{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, block.id
                            ),
                        );
                    }
                }
            }
            ResolvedRecordData::Map { pins, .. } => {
                for pin in pins {
                    if pin.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Map '{}' pin '{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, pin.id
                            ),
                        );
                    }
                }
            }
            ResolvedRecordData::Board { nodes, edges, .. } => {
                for node in nodes {
                    if node.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Board '{}' node '{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, node.id
                            ),
                        );
                    }
                }
                for edge in edges {
                    if edge.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Board '{}' edge '{}->{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, edge.from, edge.to
                            ),
                        );
                    }
                }
            }
            _ => {}
        }
    }

    let plugins: Vec<CompiledPluginInfo> = loaded_plugins
        .iter()
        .map(|lp| CompiledPluginInfo {
            id: lp.manifest.id.clone(),
            kind: lp.manifest.kind,
            version: lp.manifest.version.clone(),
            author: lp.manifest.author.clone(),
            masters: lp.manifest.masters.clone(),
            slot_display: lp.slot_display.clone(),
            full_slot: lp.full_slot,
            light_slot: lp.light_slot,
            record_count: plugin_record_counts
                .get(&lp.manifest.id)
                .copied()
                .unwrap_or(0),
        })
        .collect();

    // Load and validate LightPlacer attachment rules across enabled plugins
    let mut light_placer_rules: Vec<LightPlacerRule> = Vec::new();
    for lp in &loaded_plugins {
        let mut by_rel_lp: BTreeMap<PathBuf, PathBuf> = BTreeMap::new();
        let mut lp_ok = true;
        for pdir in &lp.dirs {
            let lp_dir = pdir.join("light_placer");
            if !lp_dir.is_dir() { continue; }
            let mut layer_lp = Vec::new();
            if let Err(e) = collect_yaml_files(&lp_dir, true, &mut layer_lp) {
                push_err(&mut errors, "E_LIGHT_PLACER_IO", &lp.manifest.id, &lp_dir, e);
                lp_ok = false;
                break;
            }
            for f in layer_lp {
                let rel = f.strip_prefix(pdir).unwrap_or(&f).to_path_buf();
                by_rel_lp.insert(rel, f);
            }
        }
        if !lp_ok { continue; }
        let lp_files: Vec<PathBuf> = by_rel_lp.into_values().collect();
        for lpf in lp_files {
            match fs::read_to_string(&lpf) {
                Ok(raw) => match serde_yaml::from_str::<LightPlacerFile>(&raw) {
                    Ok(parsed) => {
                        for rule in parsed.rules {
                            for att in &rule.lights {
                                match active_by_editor.get(&att.light) {
                                    None => push_err(
                                        &mut errors,
                                        "E_DANGLING_REF",
                                        &lp.manifest.id,
                                        &lpf,
                                        format!("LightPlacer references missing Light '{}'", att.light),
                                    ),
                                    Some(found) if found.deleted => push_err(
                                        &mut errors,
                                        "E_UDR_DELETED_REF",
                                        &lp.manifest.id,
                                        &lpf,
                                        format!("UDR error: LightPlacer references deleted Light '{}'", att.light),
                                    ),
                                    Some(found) if found.record_type != RecordType::Light => push_err(
                                        &mut errors,
                                        "E_LIGHT_TYPE",
                                        &lp.manifest.id,
                                        &lpf,
                                        format!("LightPlacer '{}' target '{}' is not a Light record", lpf.display(), att.light),
                                    ),
                                    Some(_) => {}
                                }
                            }
                            light_placer_rules.push(rule);
                        }
                    }
                    Err(e) => push_err(&mut errors, "E_PARSE_ERROR", &lp.manifest.id, &lpf, format!("Invalid light_placer YAML: {e}")),
                },
                Err(e) => push_err(&mut errors, "E_LIGHT_PLACER_IO", &lp.manifest.id, &lpf, e.to_string()),
            }
        }
    }

    // Load, compile-check, and pack <plugin>/scripts/**/*.rhai in load order
    let mut script_map: BTreeMap<String, oasis_core::scripts::ScriptAsset> = BTreeMap::new();
    let rhai_engine = rhai::Engine::new();
    for lp in &loaded_plugins {
        let mut by_rel_sc: BTreeMap<PathBuf, (PathBuf, PathBuf)> = BTreeMap::new();
        let mut sc_ok = true;
        for pdir in &lp.dirs {
            let scripts_dir = pdir.join("scripts");
            if !scripts_dir.is_dir() { continue; }
            let mut layer_sc = Vec::new();
            if let Err(e) = collect_rhai_files(&scripts_dir, &mut layer_sc) {
                push_err(&mut errors, "E_SCRIPT_IO", &lp.manifest.id, &scripts_dir, e);
                sc_ok = false;
                break;
            }
            for f in layer_sc {
                let rel = f.strip_prefix(pdir).unwrap_or(&f).to_path_buf();
                by_rel_sc.insert(rel, (pdir.clone(), f));
            }
        }
        if !sc_ok { continue; }
        for (base_pdir, rf) in by_rel_sc.into_values() {

            match fs::read_to_string(&rf) {
                Ok(raw) => match rhai_engine.compile(&raw) {
                    Ok(ast) => {
                        let file_stem = rf
                            .file_stem()
                            .and_then(|s| s.to_str())
                            .unwrap_or("");
                        let mut events: std::collections::BTreeSet<String> = std::collections::BTreeSet::new();
                        for f in ast.iter_functions() {
                            events.insert(f.name.to_string());
                        }
                        match oasis_core::scripts::derive_script_header(
                            &lp.manifest.id,
                            file_stem,
                            &raw,
                            events.into_iter().collect(),
                        ) {
                            Ok(header) => {
                                let rel_path = rf
                                    .strip_prefix(&base_pdir)
                                    .unwrap_or(&rf)
                                    .to_string_lossy()
                                    .replace('\\', "/");
                                let id = header.id.clone();
                                script_map.insert(
                                    id,
                                    oasis_core::scripts::ScriptAsset {
                                        header,
                                        source: raw.clone(),
                                        plugin_id: lp.manifest.id.clone(),
                                        rel_path,
                                        blake3: oasis_core::scripts::hash_script_source(&raw),
                                    },
                                );
                            }
                            Err(e) => push_err(&mut errors, "E_SCRIPT_HEADER", &lp.manifest.id, &rf, e),
                        }
                    }
                    Err(e) => {
                        push_err(
                            &mut errors,
                            "E_SCRIPT_SYNTAX",
                            &lp.manifest.id,
                            &rf,
                            format!("Rhai compile error in '{}': {e}", rf.display()),
                        );
                    }
                },
                Err(e) => push_err(&mut errors, "E_SCRIPT_IO", &lp.manifest.id, &rf, e.to_string()),
            }
        }
    }

    // Validate script attachments on Object, Item, Actor, and PlacedRef
    for rec in &resolved_records {
        if rec.deleted || rec.disabled {
            continue;
        }
        let validate_att = |errors: &mut Vec<LintDiagnostic>,
                            att: &oasis_core::scripts::ScriptAttachment,
                            owner_label: &str| {
            if !script_map.contains_key(&att.id) {
                push_err(
                    errors,
                    "E_SCRIPT_MISSING",
                    &rec.winning_plugin,
                    Path::new(&rec.editor_id),
                    format!("{owner_label} attaches missing script '{}'", att.id),
                );
            }
        };
        match &rec.data {
            ResolvedRecordData::Object { scripts, .. }
            | ResolvedRecordData::Prefab { scripts, .. } => {
                for att in scripts {
                    validate_att(&mut errors, att, &format!("Object '{}'", rec.editor_id));
                }
            }
            ResolvedRecordData::Item { scripts, .. } => {
                for att in scripts {
                    validate_att(&mut errors, att, &format!("Item '{}'", rec.editor_id));
                }
            }
            ResolvedRecordData::Actor { scripts, .. }
            | ResolvedRecordData::Monster { scripts, .. } => {
                for att in scripts {
                    validate_att(&mut errors, att, &format!("Entity '{}'", rec.editor_id));
                }
            }
            ResolvedRecordData::Cell { placed_refs, .. } => {
                for pr in placed_refs {
                    if pr.disabled || pr.scripts.is_empty() {
                        continue;
                    }
                    for att in &pr.scripts {
                        validate_att(
                            &mut errors,
                            att,
                            &format!("PlacedRef '{}' ({})", pr.ref_id, rec.editor_id),
                        );
                    }
                }
            }
            ResolvedRecordData::Article { blocks, .. } => {
                for block in blocks {
                    if block.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Article '{}' block '{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, block.id
                            ),
                        );
                    }
                }
            }
            ResolvedRecordData::Map { pins, .. } => {
                for pin in pins {
                    if pin.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Map '{}' pin '{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, pin.id
                            ),
                        );
                    }
                }
            }
            ResolvedRecordData::Board { nodes, edges, .. } => {
                for node in nodes {
                    if node.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Board '{}' node '{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, node.id
                            ),
                        );
                    }
                }
                for edge in edges {
                    if edge.visibility.iter().any(|v| v == "gm_only") {
                        push_err(
                            &mut errors,
                            "E_GM_ONLY_LEAK",
                            &rec.winning_plugin,
                            Path::new(&rec.editor_id),
                            format!(
                                "Board '{}' edge '{}->{}' carries 'gm_only' visibility and cannot be packed into world.opak",
                                rec.editor_id, edge.from, edge.to
                            ),
                        );
                    }
                }
            }
            _ => {}
        }
    }
    let scripts: Vec<oasis_core::scripts::ScriptAsset> = script_map.into_values().collect();

    let ok = errors.is_empty();
    let report = ValidationReport {
        ok,
        errors,
        warnings,
        plugins: plugins.clone(),
        record_count: resolved_records.len(),
    };

    let payload = if ok {
        Some(OpakPayload {
            plugins,
            elements: element_table,
            records: resolved_records,
            vfs_assets: vfs.manifest(),
            light_placer_rules,
            scripts,
            entity_data,
        })
    } else {
        None
    };

    (report, payload)
}

pub fn build_opak(loadorder_path: &Path, output_opak: &Path) -> BuildReport {
    let t0 = Instant::now();
    let (validation, payload_opt) = compile_plugins(loadorder_path);

    let mut record_counts = BTreeMap::new();
    let mut blake3 = String::new();
    let mut ok = validation.ok;

    if let Some(payload) = payload_opt {
        for rec in &payload.records {
            let key = format!("{:?}", rec.record_type);
            *record_counts.entry(key).or_insert(0) += 1;
        }
        match OpakArchive::write_to_file(output_opak, &payload) {
            Ok(h) => blake3 = h,
            Err(_) => ok = false,
        }
    }

    BuildReport {
        ok,
        opak_path: output_opak.display().to_string(),
        blake3,
        compile_ms: t0.elapsed().as_millis(),
        record_counts,
        validation,
    }
}

pub fn init_audio_assets(plugins_dir: &Path) -> Result<(), String> {
    let ambience_dir = plugins_dir.join("sanctuary.oesp/sound/ambience");
    let effects_dir = plugins_dir.join("core.oesm/sound/effects");
    fs::create_dir_all(&ambience_dir)
        .map_err(|e| format!("Failed creating {}: {e}", ambience_dir.display()))?;
    fs::create_dir_all(&effects_dir)
        .map_err(|e| format!("Failed creating {}: {e}", effects_dir.display()))?;

    let ambience_dest = ambience_dir.join("pool_water.wav");
    if !ambience_dest.is_file() {
        let ambience_samples = pool_ambience_samples(22_050 * 4);
        oasis_core::texture_gen::write_if_changed_atomic(
            &ambience_dest,
            &encode_pcm16_wav(&ambience_samples, 22_050),
        )?;
    }

    for (name, samples) in [
        ("barefoot_slap.wav", barefoot_slap_samples(22_050)),
        ("water_wade.wav", wade_samples(22_050)),
        ("door_latch_creak.wav", door_creak_samples(22_050)),
        ("bow_twang.wav", bow_twang_samples(22_050)),
    ] {
        let dest = effects_dir.join(name);
        if !dest.is_file() {
            oasis_core::texture_gen::write_if_changed_atomic(
                &dest,
                &encode_pcm16_wav(&samples, 22_050),
            )?;
        }
    }

    Ok(())
}

fn encode_pcm16_wav(samples: &[f32], sample_rate: u32) -> Vec<u8> {
    let data_len = (samples.len() * 2) as u32;
    let mut wav = Vec::with_capacity(44 + data_len as usize);
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(36 + data_len).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&16u32.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&sample_rate.to_le_bytes());
    wav.extend_from_slice(&(sample_rate * 2).to_le_bytes());
    wav.extend_from_slice(&2u16.to_le_bytes());
    wav.extend_from_slice(&16u16.to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&data_len.to_le_bytes());
    for sample in samples {
        let pcm = (sample.clamp(-1.0, 1.0) * i16::MAX as f32).round() as i16;
        wav.extend_from_slice(&pcm.to_le_bytes());
    }
    wav
}

fn noise_sample(state: &mut u32) -> f32 {
    *state ^= *state << 13;
    *state ^= *state >> 17;
    *state ^= *state << 5;
    (*state as f32 / u32::MAX as f32) * 2.0 - 1.0
}

fn pool_ambience_samples(count: usize) -> Vec<f32> {
    let mut rng = 0x71A2_9D43;
    let mut filtered_noise = 0.0f32;
    let edge = (22_050.0 * 0.12) as usize;
    (0..count)
        .map(|i| {
            filtered_noise += (noise_sample(&mut rng) - filtered_noise) * 0.035;
            let t = i as f32 / 22_050.0;
            let ripple = (t * 2.0 * std::f32::consts::PI * 0.23).sin();
            let harmonics = (t * 2.0 * std::f32::consts::PI * 73.0).sin() * 0.12
                + (t * 2.0 * std::f32::consts::PI * 117.0).sin() * 0.07;
            let edge_gain = ((i.min(count - 1 - i)) as f32 / edge as f32).clamp(0.0, 1.0);
            (filtered_noise * (0.32 + ripple * 0.05) + harmonics) * edge_gain * 0.34
        })
        .collect()
}

fn barefoot_slap_samples(sample_rate: u32) -> Vec<f32> {
    let count = (sample_rate as f32 * 0.16) as usize;
    let mut rng = 0x5EED_1021;
    let mut low_noise = 0.0f32;
    (0..count)
        .map(|i| {
            let t = i as f32 / sample_rate as f32;
            let noise = noise_sample(&mut rng);
            low_noise += (noise - low_noise) * 0.22;
            let envelope = (1.0 - t / 0.16).max(0.0).powf(3.2);
            let slap = (noise - low_noise) * 0.22;
            let soft_body =
                (t * 2.0 * std::f32::consts::PI * 145.0).sin() * 0.10 * (-12.0 * t).exp();
            (slap + soft_body) * envelope * 0.42
        })
        .collect()
}

fn wade_samples(sample_rate: u32) -> Vec<f32> {
    let count = (sample_rate as f32 * 0.52) as usize;
    let mut rng = 0xA17E_44D9;
    let mut filtered_noise = 0.0f32;
    (0..count)
        .map(|i| {
            let t = i as f32 / sample_rate as f32;
            let env = (1.0 - t / 0.52).max(0.0).powf(2.2);
            filtered_noise += (noise_sample(&mut rng) - filtered_noise) * 0.17;
            let bubble = (t * 2.0 * std::f32::consts::PI * (155.0 + 80.0 * t)).sin() * 0.18;
            (filtered_noise * 0.8 + bubble) * env * 0.7
        })
        .collect()
}

fn door_creak_samples(sample_rate: u32) -> Vec<f32> {
    let count = (sample_rate as f32 * 0.92) as usize;
    let mut rng = 0xD00F_3A11;
    (0..count)
        .map(|i| {
            let t = i as f32 / sample_rate as f32;
            let env = (1.0 - t / 0.92).max(0.0).powf(1.7);
            let freq = 210.0 - 125.0 * t + (t * 2.0 * std::f32::consts::PI * 1.8).sin() * 18.0;
            let creak = (t * 2.0 * std::f32::consts::PI * freq).sin() * 0.52;
            (creak + noise_sample(&mut rng) * 0.13) * env * 0.68
        })
        .collect()
}

fn bow_twang_samples(sample_rate: u32) -> Vec<f32> {
    let count = (sample_rate as f32 * 0.48) as usize;
    (0..count)
        .map(|i| {
            let t = i as f32 / sample_rate as f32;
            let env = (-8.5 * t).exp();
            let fundamental = (t * 2.0 * std::f32::consts::PI * 370.0).sin();
            let overtone = (t * 2.0 * std::f32::consts::PI * 740.0).sin() * 0.32;
            (fundamental + overtone) * env * 0.62
        })
        .collect()
}

pub fn record_type_dir_name(rt: RecordType) -> &'static str {
    match rt {
        RecordType::Object => "objects",
        RecordType::Item => "items",
        RecordType::Actor => "actors",
        RecordType::Skeleton => "skeletons",
        RecordType::Physics => "physics",
        RecordType::Animation => "animations",
        RecordType::Monster => "monsters",
        RecordType::Light => "lights",
        RecordType::Particle => "particles",
        RecordType::Substance => "substances",
        RecordType::Soundscape => "soundscapes",
        RecordType::Sound => "sound_effects",
        RecordType::Prefab => "prefabs",
        RecordType::Cell => "cells",
        RecordType::Weather => "weathers",
        RecordType::Grade => "grades",
        RecordType::Wind => "winds",
        RecordType::Shader => "shaders",
        RecordType::Article => "articles",
        RecordType::Map => "maps",
        RecordType::Board => "boards",
        RecordType::Quest => "quests",
        RecordType::Scene => "scenes",
    }
}

/// Export the single-source-of-truth machine-readable schema for Oasis plugins,
/// records, VFS asset roots, interface configs, Rhai host API, and validation codes.
pub fn export_schema_json() -> serde_json::Value {
    serde_json::json!({
        "schema_version": 1,
        "record_types": [
            { "type": "Object", "dir": "objects" },
            { "type": "Item", "dir": "items" },
            { "type": "Actor", "dir": "actors" },
            { "type": "Skeleton", "dir": "skeletons" },
            { "type": "Physics", "dir": "physics" },
            { "type": "Animation", "dir": "animations" },
            { "type": "Monster", "dir": "monsters" },
            { "type": "Light", "dir": "lights" },
            { "type": "Particle", "dir": "particles" },
            { "type": "Substance", "dir": "substances" },
            { "type": "Soundscape", "dir": "soundscapes" },
            { "type": "Sound", "dir": "sound_effects" },
            { "type": "Prefab", "dir": "prefabs" },
            { "type": "Cell", "dir": "cells" },
            { "type": "Weather", "dir": "weathers" },
            { "type": "Grade", "dir": "grades" },
            { "type": "Wind", "dir": "winds" },
            { "type": "Shader", "dir": "shaders" },
            { "type": "Article", "dir": "articles" },
            { "type": "Map", "dir": "maps" },
            { "type": "Board", "dir": "boards" },
            { "type": "Quest", "dir": "quests" },
            { "type": "Scene", "dir": "scenes" }
        ],
        "vfs_asset_roots": [
            "meshes", "animations", "textures", "morphs", "shaders", "materials",
            "light_placer", "scripts", "sound", "interface", "data"
        ],
        "interface_configs": {
            "controls.yaml": { "schema_version": 1, "fields": ["schema_version", "bindings", "gamepad"] },
            "dialogue_camera.yaml": { "schema_version": 1 },
            "selection.yaml": { "schema_version": 1 },
            "audio_mixer.yaml": { "schema_version": 1, "fields": ["schema_version", "master", "sfx", "ambient", "dialogue", "ui"], "gain_range": [0.0, 2.0] },
            "physics_config.yaml": { "schema_version": 1, "fields": ["schema_version", "tick_hz", "gravity_mps2", "solver_iterations", "sleep_linear_threshold", "sleep_angular_threshold"] }
        },
        "authoring_record_schema": {
            "type": "object",
            "additionalProperties": false,
            "required": ["record_type", "data"],
            "properties": {
                "record_type": { "type": "string" },
                "local_id": { "type": "integer", "minimum": 1 },
                "editor_id": { "type": "string", "pattern": "^[a-z][a-z0-9_]*:[a-z0-9_]+$" },
                "override": { "type": "string" },
                "disabled": { "type": "boolean" },
                "deleted": { "type": "boolean" },
                "data": { "type": "object" }
            }
        },
        "plugin_manifest_schema": {
            "type": "object",
            "required": ["schema_version", "id", "kind", "version", "author", "masters", "description"],
            "properties": {
                "schema_version": { "const": 1 },
                "id": { "type": "string", "pattern": "^[a-z][a-z0-9_]*$" },
                "kind": { "enum": ["master", "plugin"] },
                "version": { "type": "string" },
                "author": { "type": "string" },
                "masters": { "type": "array", "items": { "type": "string" } },
                "description": { "type": "string" }
            }
        },
        "loadorder_schema": {
            "type": "object",
            "required": ["schema_version", "plugins"],
            "properties": {
                "schema_version": { "const": 1 },
                "active_plugin": { "type": "string" },
                "plugins": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["path", "enabled"],
                        "properties": {
                            "path": { "type": "string" },
                            "enabled": { "type": "boolean" }
                        }
                    }
                }
            }
        },
        "save_delta_schema": {
            "schema_version": 1,
            "extension": ".osav",
            "fields": [
                "schema_version", "cell_id", "tick", "seed", "player_ref_id",
                "player_hp", "player_sp", "player_mp", "entity_transforms",
                "spawned_entities", "despawned_refs", "light_states",
                "world_flags", "quest_stages", "inventories",
                "completed_scenes", "visited_topics", "equipped_apparel"
            ]
        },
        "shader_features": [
            "DetailMaps", "FurShells", "HeatHaze", "ReverseZ",
            "TruePBR", "WetnessEffects", "CameraFX", "StylizedToon"
        ],
        "record_protocols": {
            "Shader": {
                "StylizedToon": [
                    "shadow_size", "shadow_blend", "shadow_tint_rgb",
                    "rim_strength", "skin_blush_strength", "water_caustic_strength"
                ]
            },
            "Cell": {
                "water_pool.floating_flora": [
                    "id", "mesh_path", "count", "scale_range",
                    "drift_speed_mps", "bob_amplitude_m", "wake_push_radius_m", "pigment_rgb"
                ],
                "monster_spawns": [
                    "monster_id", "interval_range_s", "max_alive", "spawn_zone", "aggro_companions"
                ]
            },
            "Item": ["apparel_slot", "worn_mesh_path", "hide_slots", "cloth_sim", "jiggle_enabled"],
            "Actor": [
                "scale",
                "body_morphs",
                "studio_body_sliders",
                "studio_face_sliders",
                "body_meshes",
                "skeleton_path",
                "starting_outfit"
            ],
            "Skeleton": ["skeleton_path"],
            "modular_slots": {
                "actor_body_meshes": [
                    "body", "head", "head_mount", "hair", "upper_body", "lower_body", "footwear", "outfit",
                    "eyes", "lashes", "brows", "eyebrows", "mouth", "facial_hair", "ears",
                    "cap", "hat", "back", "wings", "tail", "pelvis", "genital", "pelvis_attachment"
                ],
                "item_apparel_slot": [
                    "head", "head_mount", "hair", "upper_body", "lower_body", "footwear", "outfit",
                    "torso", "swimwear", "waist_wrap", "eyebrows", "brows",
                    "facial_hair", "ears", "back", "wings", "tail", "pelvis", "pelvis_attachment"
                ],
                "cloth_sim_pin_modes": ["waistband_y", "bone_weight", "top_ring", "socket_y"],
                "cloth_sim_collider_groups": [
                    "pelvis", "thighs", "calves", "torso", "head", "neck", "chest", "arms"
                ]
            }
        },
        "rhai_host_api": [
            "script_id()", "param(key)", "param(key, default)",
            "get(field)", "get(field, target)", "set(field, val)", "set(field, target, val)",
            "add_activator(spec)", "play_sfx(sfx_id)",
            "spawn_entity(base_editor_id, pos[, rot_deg])", "despawn_entity(ref_id)", "despawn(ref_id)",
            "teleport(ref_id, pos)", "set_pos(ref_id, pos)", "find_refs(pos, radius_m)",
            "emit(event_name, payload)",
            "schedule_timer(timer_id, delay_s, script_id, fn_name[, params])", "cancel_timer(timer_id)",
            "set_quest_stage(quest_id, stage)", "get_quest_stage(quest_id)",
            "set_flag(flag, enabled)", "has_flag(flag)",
            "load_cell(cell_id[, pos, yaw_deg])", "notify(message[, duration_s])",
            "play_anim(ref_id, clip_name)", "set_light(ref_id, enabled)", "set_weather(weather_id)",
            "give_item(target_ref, item_id, qty)", "take_item(target_ref, item_id, qty)",
            "transfer_item(from_ref, to_ref, item_id, qty)", "item_count(target_ref, item_id)",
            "equip_apparel(actor_ref, item_id)", "unequip_apparel(actor_ref, slot)", "wearing_apparel(actor_ref, slot)"
        ],
        "validation_error_codes": [
            "E_ANIM_CLIP_NAME", "E_ANIM_DURATION", "E_ASSET_MISSING", "E_ASSET_PATH",
            "E_COLLIDER_DYNAMIC_COUNT", "E_COLLIDER_INVALID", "E_CYCLIC_MASTER",
            "E_DANGLING_REF", "E_DATA_JSON_INVALID", "E_DUPLICATE_EDITOR_ID",
            "E_DUPLICATE_LOCAL_ID", "E_DUPLICATE_OVERRIDE", "E_DUPLICATE_PLUGIN",
            "E_ELEMENTS", "E_ELEMENTS_IO", "E_ELEMENTS_MISSING", "E_ELEMENT_UNKNOWN",
            "E_FORM_ID", "E_FULL_SLOT_OVERFLOW", "E_GM_ONLY_LEAK",
            "E_LIGHT_ID_OVERFLOW", "E_LIGHT_PLACER_IO", "E_LIGHT_SLOT_OVERFLOW",
            "E_LIGHT_TYPE", "E_LOADORDER_IO", "E_MASTER_ORDER", "E_MISSING_MASTER",
            "E_OVERRIDE_TYPE_MISMATCH", "E_PARSE_ERROR", "E_PARTICLE_INVALID",
            "E_PBR_BOUNDS", "E_PLUGIN_IO", "E_PLUGIN_MISSING", "E_RECIPE_EMPTY",
            "E_RECORD_ID_MISSING", "E_RECORD_IO", "E_REF_TYPE_MISMATCH",
            "E_SCHEMA_INVALID", "E_SCRIPT_HEADER", "E_SCRIPT_IO", "E_SCRIPT_MISSING",
            "E_SCRIPT_SYNTAX", "E_SUBSTANCE_INVALID", "E_UDR_DELETED_REF", "E_VFS"
        ]
    })
}

fn guard_writable_plugin_dir(plugin_dir: &Path, allow_base_edit: bool) -> Result<(), String> {
    if allow_base_edit {
        return Ok(());
    }
    let norm = plugin_dir.to_string_lossy().replace('\\', "/");
    if norm.contains("/packages/") || norm.starts_with("packages/") {
        return Err(format!(
            "Refusing to write inside immutable packages/ directory '{}'; target data/oasis/plugins/<plugin>/ or set allow_base_edit=true explicitly",
            plugin_dir.display()
        ));
    }
    Ok(())
}

fn valid_plugin_id(id: &str) -> bool {
    let mut chars = id.chars();
    let Some(first) = chars.next() else { return false };
    first.is_ascii_lowercase() && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}

fn form_slug(editor_id: &str) -> String {
    editor_id
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c.to_ascii_lowercase() } else { '_' })
        .collect()
}

/// Scaffold a clean Oasis plugin directory (`plugin.yaml` + standard VFS subdirs).
/// Fails loud if `plugin.yaml` already exists or `id` is invalid.
pub fn init_plugin(
    plugin_dir: &Path,
    id: &str,
    kind: PluginKind,
    masters: &[String],
    author: Option<&str>,
    description: Option<&str>,
    register_loadorder: Option<&Path>,
    allow_base_edit: bool,
) -> Result<serde_json::Value, String> {
    guard_writable_plugin_dir(plugin_dir, allow_base_edit)?;
    if !valid_plugin_id(id) {
        return Err(format!(
            "Invalid plugin id '{id}': must match ^[a-z][a-z0-9_]*$"
        ));
    }
    let manifest_path = plugin_dir.join("plugin.yaml");
    if manifest_path.exists() {
        return Err(format!(
            "Plugin manifest already exists at {}",
            manifest_path.display()
        ));
    }
    for sub in [
        "records",
        "scripts",
        "meshes",
        "animations",
        "textures",
        "morphs",
        "shaders",
        "sound",
        "interface",
    ] {
        fs::create_dir_all(plugin_dir.join(sub))
            .map_err(|e| format!("Failed creating {}: {e}", plugin_dir.join(sub).display()))?;
    }
    let manifest = PluginManifest {
        schema_version: 1,
        id: id.to_string(),
        kind,
        version: "0.1.0".to_string(),
        author: author.unwrap_or("Oasis Author").to_string(),
        masters: masters.to_vec(),
        description: description
            .unwrap_or("Oasis plugin scaffolded via forge-pack.")
            .to_string(),
    };
    let yaml = serde_yaml::to_string(&manifest)
        .map_err(|e| format!("Failed serializing plugin.yaml: {e}"))?;
    fs::write(&manifest_path, yaml)
        .map_err(|e| format!("Failed writing {}: {e}", manifest_path.display()))?;

    let mut registered_in = None;
    if let Some(lo_path) = register_loadorder {
        guard_writable_plugin_dir(lo_path, allow_base_edit)?;
        let plugin_name = plugin_dir
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or_else(|| format!("Invalid plugin dir name: {}", plugin_dir.display()))?
            .to_string();
        let mut lo: LoadOrderFile = if lo_path.is_file() {
            let raw = fs::read_to_string(lo_path)
                .map_err(|e| format!("Failed reading {}: {e}", lo_path.display()))?;
            serde_yaml::from_str(&raw)
                .map_err(|e| format!("Invalid {}: {e}", lo_path.display()))?
        } else {
            LoadOrderFile {
                schema_version: 1,
                active_plugin: Some(plugin_name.clone()),
                plugins: Vec::new(),
            }
        };
        if !lo.plugins.iter().any(|p| p.path == plugin_name) {
            lo.plugins.push(oasis_core::records::LoadOrderEntry {
                path: plugin_name.clone(),
                enabled: true,
            });
        }
        if lo.active_plugin.is_none() {
            lo.active_plugin = Some(plugin_name);
        }
        if let Some(par) = lo_path.parent() {
            fs::create_dir_all(par)
                .map_err(|e| format!("Failed creating {}: {e}", par.display()))?;
        }
        let lo_yaml = serde_yaml::to_string(&lo)
            .map_err(|e| format!("Failed serializing loadorder.yaml: {e}"))?;
        fs::write(lo_path, lo_yaml)
            .map_err(|e| format!("Failed writing {}: {e}", lo_path.display()))?;
        registered_in = Some(lo_path.display().to_string());
    }

    Ok(serde_json::json!({
        "ok": true,
        "plugin_dir": plugin_dir.display().to_string(),
        "manifest_path": manifest_path.display().to_string(),
        "id": manifest.id,
        "kind": manifest.kind,
        "masters": manifest.masters,
        "registered_loadorder": registered_in,
    }))
}

fn next_free_local_id(plugin_dir: &Path) -> u32 {
    let mut max_id = 255u32;
    let rdir = plugin_dir.join("records");
    if !rdir.is_dir() {
        return 256;
    }
    let mut stack = vec![rdir];
    while let Some(d) = stack.pop() {
        let Ok(rd) = fs::read_dir(&d) else { continue };
        for ent in rd.flatten() {
            let p = ent.path();
            if p.is_dir() {
                stack.push(p);
            } else if p.extension().and_then(|e| e.to_str()) == Some("yaml") {
                if let Ok(raw) = fs::read_to_string(&p) {
                    if let Ok(rec) = serde_yaml::from_str::<AuthoringRecord>(&raw) {
                        if let Some(lid) = rec.local_id {
                            max_id = max_id.max(lid);
                        }
                    }
                }
            }
        }
    }
    max_id.saturating_add(1)
}

/// Write or update a YAML record (new definition or override) inside `plugin_dir`.
pub fn save_form_yaml(
    plugin_dir: &Path,
    record_type: RecordType,
    editor_id: &str,
    data: serde_json::Value,
    create: bool,
    local_id: Option<u32>,
    disabled: Option<bool>,
    allow_base_edit: bool,
) -> Result<serde_json::Value, String> {
    guard_writable_plugin_dir(plugin_dir, allow_base_edit)?;
    if !data.is_object() {
        return Err("Form 'data' must be a JSON object".to_string());
    }
    let dir = plugin_dir.join("records").join(record_type_dir_name(record_type));
    fs::create_dir_all(&dir)
        .map_err(|e| format!("Failed creating {}: {e}", dir.display()))?;
    let file_path = dir.join(format!("{}.yaml", form_slug(editor_id)));

    let existing = if file_path.is_file() {
        let raw = fs::read_to_string(&file_path)
            .map_err(|e| format!("Failed reading {}: {e}", file_path.display()))?;
        serde_yaml::from_str::<AuthoringRecord>(&raw).ok()
    } else {
        None
    };

    let rec = if create {
        let lid = local_id
            .or_else(|| existing.as_ref().and_then(|r| r.local_id))
            .unwrap_or_else(|| next_free_local_id(plugin_dir));
        AuthoringRecord {
            record_type,
            local_id: Some(lid),
            editor_id: Some(editor_id.to_string()),
            override_target: None,
            disabled,
            deleted: None,
            data,
        }
    } else {
        AuthoringRecord {
            record_type,
            local_id: None,
            editor_id: None,
            override_target: Some(editor_id.to_string()),
            disabled,
            deleted: None,
            data,
        }
    };

    let yaml = serde_yaml::to_string(&rec)
        .map_err(|e| format!("Failed serializing record YAML: {e}"))?;
    fs::write(&file_path, yaml)
        .map_err(|e| format!("Failed writing {}: {e}", file_path.display()))?;

    Ok(serde_json::json!({
        "ok": true,
        "file": file_path.display().to_string(),
        "editor_id": editor_id,
        "record_type": record_type,
        "mode": if create { "create" } else { "override" },
        "local_id": rec.local_id,
    }))
}

/// Remove an override YAML record matching `editor_id` from `plugin_dir/records/`.
pub fn revert_form_yaml(
    plugin_dir: &Path,
    editor_id: &str,
    allow_base_edit: bool,
) -> Result<serde_json::Value, String> {
    guard_writable_plugin_dir(plugin_dir, allow_base_edit)?;
    let rdir = plugin_dir.join("records");
    if !rdir.is_dir() {
        return Err(format!("No records directory in {}", plugin_dir.display()));
    }
    let mut stack = vec![rdir];
    while let Some(d) = stack.pop() {
        let Ok(rd) = fs::read_dir(&d) else { continue };
        for ent in rd.flatten() {
            let p = ent.path();
            if p.is_dir() {
                stack.push(p);
            } else if p.extension().and_then(|e| e.to_str()) == Some("yaml") {
                if let Ok(raw) = fs::read_to_string(&p) {
                    if let Ok(rec) = serde_yaml::from_str::<AuthoringRecord>(&raw) {
                        let matches = rec.override_target.as_deref() == Some(editor_id)
                            || rec.editor_id.as_deref() == Some(editor_id);
                        if matches {
                            fs::remove_file(&p)
                                .map_err(|e| format!("Failed removing {}: {e}", p.display()))?;
                            return Ok(serde_json::json!({
                                "ok": true,
                                "removed": p.display().to_string(),
                                "editor_id": editor_id,
                            }));
                        }
                    }
                }
            }
        }
    }
    Err(format!(
        "No record or override for '{}' found in {}",
        editor_id,
        plugin_dir.display()
    ))
}

/// Insert or update a `PlacedRef` inside a Cell YAML record in `plugin_dir`.
pub fn update_cell_ref_yaml(
    plugin_dir: &Path,
    cell_id: &str,
    ref_id: &str,
    base: Option<&str>,
    position: Option<[f32; 3]>,
    rotation_deg: Option<[f32; 3]>,
    scale: Option<f32>,
    disabled: Option<bool>,
    allow_base_edit: bool,
) -> Result<serde_json::Value, String> {
    guard_writable_plugin_dir(plugin_dir, allow_base_edit)?;
    let cells_dir = plugin_dir.join("records/cells");
    fs::create_dir_all(&cells_dir)
        .map_err(|e| format!("Failed creating {}: {e}", cells_dir.display()))?;
    let file_path = cells_dir.join(format!("{}.yaml", form_slug(cell_id)));

    let mut rec = if file_path.is_file() {
        let raw = fs::read_to_string(&file_path)
            .map_err(|e| format!("Failed reading {}: {e}", file_path.display()))?;
        serde_yaml::from_str::<AuthoringRecord>(&raw)
            .map_err(|e| format!("Invalid cell YAML {}: {e}", file_path.display()))?
    } else {
        AuthoringRecord {
            record_type: RecordType::Cell,
            local_id: None,
            editor_id: None,
            override_target: Some(cell_id.to_string()),
            disabled: None,
            deleted: None,
            data: serde_json::json!({ "placed_refs": [] }),
        }
    };

    let data_obj = rec
        .data
        .as_object_mut()
        .ok_or("Cell record data must be an object")?;
    let refs_val = data_obj
        .entry("placed_refs".to_string())
        .or_insert_with(|| serde_json::Value::Array(Vec::new()));
    let refs = refs_val
        .as_array_mut()
        .ok_or("Cell placed_refs must be an array")?;

    if let Some(existing) = refs
        .iter_mut()
        .find(|r| r.get("ref_id").and_then(|v| v.as_str()) == Some(ref_id))
    {
        let obj = existing.as_object_mut().ok_or("PlacedRef must be an object")?;
        if let Some(b) = base {
            obj.insert("base".to_string(), serde_json::json!(b));
        }
        if let Some(pos) = position {
            obj.insert("position".to_string(), serde_json::json!(pos));
        }
        if let Some(rot) = rotation_deg {
            obj.insert("rotation_deg".to_string(), serde_json::json!(rot));
        }
        if let Some(sc) = scale {
            obj.insert("scale".to_string(), serde_json::json!(sc));
        }
        if let Some(dis) = disabled {
            obj.insert("disabled".to_string(), serde_json::json!(dis));
        }
    } else {
        let base_id = base.ok_or_else(|| {
            format!("Creating new cell ref '{ref_id}' requires 'base' editor_id")
        })?;
        let mut entry = serde_json::json!({
            "ref_id": ref_id,
            "base": base_id,
            "position": position.unwrap_or([0.0, 0.0, 0.0]),
            "rotation_deg": rotation_deg.unwrap_or([0.0, 0.0, 0.0]),
            "scale": scale.unwrap_or(1.0),
        });
        if let Some(dis) = disabled {
            entry["disabled"] = serde_json::json!(dis);
        }
        refs.push(entry);
    }

    let yaml = serde_yaml::to_string(&rec)
        .map_err(|e| format!("Failed serializing cell YAML: {e}"))?;
    fs::write(&file_path, yaml)
        .map_err(|e| format!("Failed writing {}: {e}", file_path.display()))?;

    Ok(serde_json::json!({
        "ok": true,
        "file": file_path.display().to_string(),
        "cell_id": cell_id,
        "ref_id": ref_id,
    }))
}


#[cfg(test)]
mod builder_tests {
    use super::*;

    #[test]
    fn compiles_minimal_synthetic_plugin_into_valid_opak() {
        let root = std::env::temp_dir().join(format!("oasis_synth_build_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("synth.oesm");
        std::fs::create_dir_all(plug.join("records/cells")).unwrap();
        std::fs::write(
            plug.join("plugin.yaml"),
            "schema_version: 1\nid: synth\nkind: master\nversion: 0.1.0\nauthor: Test\ndescription: Synthetic\n",
        ).unwrap();
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        ).unwrap();
        std::fs::write(
            plug.join("records/cells/synth_cell_room.yaml"),
            "record_type: Cell\nlocal_id: 256\neditor_id: synth:cell_room\ndata:\n  display_name: Room\n  interior: true\n  ambient_temp_k: 293.15\n  bounds_m: [8.0, 4.0, 8.0]\n  placed_refs: []\n",
        ).unwrap();
        let lo = root.join("loadorder.yaml");
        std::fs::write(&lo, "schema_version: 1\nactive_plugin: synth.oesm\nplugins:\n  - path: synth.oesm\n    enabled: true\n").unwrap();
        let opak = root.join("out.opak");
        let rep = build_opak(&lo, &opak);
        assert!(rep.ok, "synthetic build failed: {:?}", rep.validation.errors);
        assert!(opak.is_file());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn schema_export_plugin_scaffold_and_form_crud_work() {
        let schema = export_schema_json();
        assert_eq!(schema["schema_version"], 1);
        assert!(schema["record_types"].as_array().unwrap().len() >= 23);
        assert!(schema["rhai_host_api"].as_array().unwrap().iter().any(|v| v == "load_cell(cell_id[, pos, yaw_deg])"));

        // Guard must block writes into immutable packages/ paths
        let bad = init_plugin(
            Path::new("packages/oasis/plugins/should_fail.oesp"),
            "should_fail",
            PluginKind::Plugin,
            &[],
            None,
            None,
            None,
            false,
        );
        assert!(bad.is_err());

        let root = std::env::temp_dir().join(format!("oasis_scaffold_cap_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("mod_alpha.oesm");
        let lo = root.join("loadorder.yaml");
        let res = init_plugin(
            &plug,
            "mod_alpha",
            PluginKind::Master,
            &[],
            Some("Synth"),
            Some("Synthetic scaffold"),
            Some(&lo),
            false,
        )
        .expect("init_plugin");
        assert_eq!(res["ok"], true);
        assert!(plug.join("plugin.yaml").is_file());
        assert!(lo.is_file());

        // Add minimal elements.yaml + Cell + Object via save_form_yaml & update_cell_ref_yaml
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Object,
            "mod_alpha:obj_crate",
            serde_json::json!({
                "display_name": "Crate",
                "mesh_archetype": "box",
                "dimensions_m": [1.0, 1.0, 1.0],
                "parts": { "body": { "material_mg": { "Si": 100000 } } }
            }),
            true,
            None,
            None,
            false,
        )
        .expect("save object");
        save_form_yaml(
            &plug,
            RecordType::Cell,
            "mod_alpha:cell_start",
            serde_json::json!({
                "display_name": "Start",
                "interior": true,
                "ambient_temp_k": 293.15,
                "bounds_m": [8.0, 4.0, 8.0],
                "placed_refs": []
            }),
            true,
            None,
            None,
            false,
        )
        .expect("save cell");
        update_cell_ref_yaml(
            &plug,
            "mod_alpha:cell_start",
            "crate_01",
            Some("mod_alpha:obj_crate"),
            Some([1.0, 0.0, 2.0]),
            None,
            Some(1.0),
            None,
            false,
        )
        .expect("update cell ref");

        let opak = root.join("mod_alpha.opak");
        let rep = build_opak(&lo, &opak);
        assert!(rep.ok, "scaffold build failed: {:?}", rep.validation.errors);

        let rev = revert_form_yaml(&plug, "mod_alpha:obj_crate", false).expect("revert form");
        assert_eq!(rev["ok"], true);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn validates_flora_monster_spawns_apparel_and_stylized_toon_schema() {
        let schema = export_schema_json();
        assert!(schema["shader_features"].as_array().unwrap().iter().any(|v| v == "StylizedToon"));
        assert!(schema["rhai_host_api"].as_array().unwrap().iter().any(|v| v == "equip_apparel(actor_ref, item_id)"));
        assert!(schema["rhai_host_api"].as_array().unwrap().iter().any(|v| v == "unequip_apparel(actor_ref, slot)"));
        assert!(schema["rhai_host_api"].as_array().unwrap().iter().any(|v| v == "wearing_apparel(actor_ref, slot)"));
        assert!(schema["record_protocols"]["Cell"].get("water_pool.floating_flora").is_some());
        assert!(schema["record_protocols"]["Cell"].get("monster_spawns").is_some());
        assert!(schema["record_protocols"]["Item"].as_array().unwrap().iter().any(|v| v == "apparel_slot"));
        assert!(schema["record_protocols"]["Item"].as_array().unwrap().iter().any(|v| v == "worn_mesh_path"));
        assert!(schema["record_protocols"]["Actor"].as_array().unwrap().iter().any(|v| v == "starting_outfit"));
        assert!(schema["record_protocols"]["Actor"].as_array().unwrap().iter().any(|v| v == "body_morphs"));
        assert!(schema["record_protocols"]["Actor"].as_array().unwrap().iter().any(|v| v == "studio_body_sliders"));
        assert!(schema["record_protocols"]["Actor"].as_array().unwrap().iter().any(|v| v == "studio_face_sliders"));
        assert!(schema["record_protocols"]["Actor"].as_array().unwrap().iter().any(|v| v == "body_meshes"));
        assert!(schema["record_protocols"]["Actor"].as_array().unwrap().iter().any(|v| v == "skeleton_path"));
        assert!(schema["record_protocols"]["Skeleton"].as_array().unwrap().iter().any(|v| v == "skeleton_path"));
        assert!(schema["record_protocols"]["modular_slots"].get("actor_body_meshes").is_some());

        let root = std::env::temp_dir().join(format!("oasis_proto_lint_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("synth_proto.oesm");
        let lo = root.join("loadorder.yaml");
        init_plugin(&plug, "synth_proto", PluginKind::Master, &[], None, None, Some(&lo), false)
            .expect("init_plugin");
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        ).unwrap();
        let box_glb = oasis_core::mesh_gen::gen_plush_cushion_glb().to_glb_bytes();
        std::fs::create_dir_all(plug.join("meshes/props")).unwrap();
        std::fs::write(plug.join("meshes/props/petal.glb"), &box_glb).unwrap();
        std::fs::write(plug.join("meshes/props/tunic_worn.glb"), &box_glb).unwrap();
        std::fs::write(plug.join("meshes/props/slime.glb"), &box_glb).unwrap();

        save_form_yaml(
            &plug,
            RecordType::Shader,
            "synth_proto:fx_stylized_toon",
            serde_json::json!({
                "feature": "StylizedToon",
                "enabled": false,
                "settings": { "shadow_size": 0.35, "shadow_blend": 0.08 }
            }),
            true,
            Some(3336),
            None,
            false,
        ).unwrap();

        // Invalid worn_mesh_path, starting_outfit non-Item ref, flora count > 512, bad monster_spawns interval
        save_form_yaml(
            &plug,
            RecordType::Object,
            "synth_proto:obj_not_item",
            serde_json::json!({
                "mesh_archetype": "box",
                "dimensions_m": [0.5, 0.5, 0.5],
                "parts": { "body": { "material_mg": { "Si": 10000 } } }
            }),
            true,
            None,
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_tunic",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "torso",
                "worn_mesh_path": "meshes/props/missing_worn.glb"
            }),
            true,
            None,
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Actor,
            "synth_proto:actor_hero",
            serde_json::json!({
                "archetype": "humanoid",
                "height_m": 1.7,
                "mind": { "controller": "reflex", "default_posture": "standing", "packages": [] },
                "body_parts": { "body": { "material_mg": { "Si": 50000 } } },
                "starting_outfit": ["synth_proto:obj_not_item", "synth_proto:missing_item"]
            }),
            true,
            None,
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Cell,
            "synth_proto:cell_basin",
            serde_json::json!({
                "interior": true,
                "ambient_temp_k": 295.0,
                "bounds_m": [10.0, 4.0, 10.0],
                "water_pool": {
                    "center": [0.0, -0.4, 0.0],
                    "size": [6.0, 0.8, 6.0],
                    "temp_k": 308.0,
                    "clarity": 0.9,
                    "floating_flora": [
                        { "id": "petals", "mesh_path": "meshes/props/missing_petal.glb", "count": 600, "scale_range": [1.5, 0.5] }
                    ]
                },
                "monster_spawns": [
                    { "monster_id": "synth_proto:obj_not_item", "interval_range_s": [120.0, 60.0] }
                ]
            }),
            true,
            None,
            None,
            false,
        ).unwrap();

        let (bad_rep, _) = compile_plugins(&lo);
        let codes: Vec<&str> = bad_rep.errors.iter().map(|e| e.code.as_str()).collect();
        assert!(codes.contains(&"E_ASSET_MISSING"), "expected E_ASSET_MISSING in {:?}", bad_rep.errors);
        assert!(codes.contains(&"E_REF_TYPE_MISMATCH"), "expected E_REF_TYPE_MISMATCH in {:?}", bad_rep.errors);
        assert!(codes.contains(&"E_DANGLING_REF"), "expected E_DANGLING_REF in {:?}", bad_rep.errors);
        assert!(codes.contains(&"E_SCHEMA_INVALID"), "expected E_SCHEMA_INVALID in {:?}", bad_rep.errors);

        // Fix records and verify clean compile
        save_form_yaml(
            &plug,
            RecordType::Monster,
            "synth_proto:monster_blob",
            serde_json::json!({
                "species_kind": "slime",
                "mesh_path": "meshes/props/slime.glb",
                "dimensions_m": [0.5, 0.4, 0.5],
                "max_hp": 40.0,
                "attack_damage": 5.0,
                "move_speed_mps": 2.0,
                "accent_hex": "#55CCFF",
                "description": "Synthetic blob",
                "parts": { "body": { "material_mg": { "Si": 20000 } } }
            }),
            true,
            None,
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_tunic",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "torso",
                "worn_mesh_path": "meshes/props/tunic_worn.glb"
            }),
            true,
            Some(101),
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Actor,
            "synth_proto:actor_hero",
            serde_json::json!({
                "archetype": "humanoid",
                "height_m": 1.7,
                "mind": { "controller": "reflex", "default_posture": "standing", "packages": [] },
                "body_parts": { "body": { "material_mg": { "Si": 50000 } } },
                "starting_outfit": ["synth_proto:item_tunic"]
            }),
            true,
            Some(201),
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Cell,
            "synth_proto:cell_basin",
            serde_json::json!({
                "interior": true,
                "ambient_temp_k": 295.0,
                "bounds_m": [10.0, 4.0, 10.0],
                "water_pool": {
                    "center": [0.0, -0.4, 0.0],
                    "size": [6.0, 0.8, 6.0],
                    "temp_k": 308.0,
                    "clarity": 0.9,
                    "floating_flora": [
                        { "id": "petals", "mesh_path": "meshes/props/petal.glb", "count": 12, "scale_range": [0.85, 1.2] }
                    ]
                },
                "monster_spawns": [
                    { "monster_id": "synth_proto:monster_blob", "interval_range_s": [60.0, 120.0], "max_alive": 2 }
                ]
            }),
            true,
            Some(401),
            None,
            false,
        ).unwrap();

        let (ok_rep, _) = compile_plugins(&lo);
        assert!(ok_rep.errors.is_empty(), "expected clean compile, got {:?}", ok_rep.errors);

        // Reject invalid Actor.body_meshes slot and invalid Item.apparel_slot
        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_bad_slot",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "bogus_slot",
                "worn_mesh_path": "meshes/props/tunic_worn.glb"
            }),
            true,
            Some(102),
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Actor,
            "synth_proto:actor_bad_slot",
            serde_json::json!({
                "archetype": "humanoid",
                "height_m": 1.7,
                "mind": { "controller": "reflex", "default_posture": "standing", "packages": [] },
                "body_parts": { "body": { "material_mg": { "Si": 50000 } } },
                "body_meshes": { "bad_part_slot": "meshes/props/tunic_worn.glb" }
            }),
            true,
            Some(202),
            None,
            false,
        ).unwrap();
        let (slot_bad_rep, _) = compile_plugins(&lo);
        let slot_errs: Vec<&str> = slot_bad_rep.errors.iter().map(|e| e.code.as_str()).collect();
        assert_eq!(slot_errs.iter().filter(|&&c| c == "E_SCHEMA_INVALID").count(), 2, "got {:?}", slot_bad_rep.errors);

        // Accept valid studio_body_sliders / studio_face_sliders in -1.5..=1.5 and reject > 1.5
        save_form_yaml(
            &plug,
            RecordType::Actor,
            "synth_proto:actor_sliders_bad",
            serde_json::json!({
                "archetype": "humanoid",
                "height_m": 1.7,
                "mind": { "controller": "reflex", "default_posture": "standing", "packages": [] },
                "body_parts": { "body": { "material_mg": { "Si": 50000 } } },
                "studio_body_sliders": { "shoulder_width": 1.8 },
                "studio_face_sliders": { "elf_ears": -1.25 }
            }),
            true,
            Some(203),
            None,
            false,
        ).unwrap();
        let (slider_bad_rep, _) = compile_plugins(&lo);
        assert!(
            slider_bad_rep.errors.iter().any(|e| e.code == "E_PBR_BOUNDS" && e.message.contains("studio_body_sliders")),
            "expected out-of-range studio_body_sliders error, got {:?}",
            slider_bad_rep.errors
        );
        save_form_yaml(
            &plug,
            RecordType::Actor,
            "synth_proto:actor_sliders_bad",
            serde_json::json!({
                "archetype": "humanoid",
                "height_m": 1.7,
                "mind": { "controller": "reflex", "default_posture": "standing", "packages": [] },
                "body_parts": { "body": { "material_mg": { "Si": 50000 } } },
                "studio_body_sliders": { "shoulder_width": 1.25 },
                "studio_face_sliders": { "elf_ears": -1.25 }
            }),
            true,
            Some(203),
            None,
            false,
        ).unwrap();

        // Accept valid eyebrows/pelvis_attachment + hide_slots, reject invalid hide_slots entry
        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_bad_slot",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "lower_body",
                "worn_mesh_path": "meshes/props/tunic_worn.glb",
                "hide_slots": ["pelvis", "pelvis_attachment", "genital"]
            }),
            true,
            Some(102),
            None,
            false,
        ).unwrap();
        save_form_yaml(
            &plug,
            RecordType::Actor,
            "synth_proto:actor_bad_slot",
            serde_json::json!({
                "archetype": "humanoid",
                "height_m": 1.7,
                "mind": { "controller": "reflex", "default_posture": "standing", "packages": [] },
                "body_parts": { "body": { "material_mg": { "Si": 50000 } } },
                "body_meshes": {
                    "eyebrows": "meshes/props/tunic_worn.glb",
                    "head_mount": "meshes/props/tunic_worn.glb",
                    "back": "meshes/props/tunic_worn.glb",
                    "tail": "meshes/props/tunic_worn.glb",
                    "pelvis": "meshes/props/tunic_worn.glb",
                    "pelvis_attachment": "meshes/props/tunic_worn.glb"
                }
            }),
            true,
            Some(202),
            None,
            false,
        ).unwrap();
        let (slot_ok_rep, _) = compile_plugins(&lo);
        assert!(slot_ok_rep.errors.is_empty(), "expected valid eyebrows/pelvis_attachment/hide_slots, got {:?}", slot_ok_rep.errors);

        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_bad_hide",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "outfit",
                "worn_mesh_path": "meshes/props/tunic_worn.glb",
                "hide_slots": ["bogus_hidden_slot"]
            }),
            true,
            Some(103),
            None,
            false,
        ).unwrap();
        let (bad_hide_rep, _) = compile_plugins(&lo);
        assert!(bad_hide_rep.errors.iter().any(|e| e.code == "E_SCHEMA_INVALID"));

        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_bad_hide",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "waist_wrap",
                "worn_mesh_path": "meshes/props/tunic_worn.glb",
                "cloth_sim": {
                    "enabled": true,
                    "pin_mode": "waistband_y",
                    "pin_threshold": 0.955,
                    "collider_groups": ["pelvis", "thighs", "calves"]
                }
            }),
            true,
            Some(103),
            None,
            false,
        ).unwrap();
        let (cloth_ok_rep, _) = compile_plugins(&lo);
        assert!(cloth_ok_rep.errors.is_empty(), "expected valid cloth_sim, got {:?}", cloth_ok_rep.errors);

        save_form_yaml(
            &plug,
            RecordType::Item,
            "synth_proto:item_bad_cloth",
            serde_json::json!({
                "item_class": "Armor",
                "mesh_archetype": "armor",
                "dimensions_m": [0.4, 0.6, 0.2],
                "parts": { "body": { "material_mg": { "Si": 10000 } } },
                "apparel_slot": "waist_wrap",
                "worn_mesh_path": "meshes/props/tunic_worn.glb",
                "cloth_sim": {
                    "enabled": true,
                    "pin_mode": "invalid_pin_mode",
                    "collider_groups": ["bogus_collider"]
                }
            }),
            true,
            Some(104),
            None,
            false,
        ).unwrap();
        let (bad_cloth_rep, _) = compile_plugins(&lo);
        let cloth_errs = bad_cloth_rep.errors.iter().filter(|e| e.code == "E_SCHEMA_INVALID").count();
        assert_eq!(cloth_errs, 2, "expected 2 cloth_sim errors, got {:?}", bad_cloth_rep.errors);

        let _ = std::fs::remove_dir_all(&root);
    }
}
