use crate::records::LoadOrderFile;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

const ASSET_ROOTS: &[&str] = &[
    "meshes",
    "animations",
    "textures",
    "shaders",
    "materials",
    "light_placer",
    "scripts",
    "sound",
    "interface",
    "data",
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VfsAssetSummary {
    pub virtual_path: String,
    pub winning_plugin: String,
    pub overridden_plugins: Vec<String>,
    pub byte_len: u64,
}

#[derive(Debug, Clone)]
pub struct VfsEntry {
    pub virtual_path: String,
    pub disk_path: PathBuf,
    pub defining_plugin: String,
    pub winning_plugin: String,
    pub overridden_plugins: Vec<String>,
    pub byte_len: u64,
}

#[derive(Debug, Clone, Default)]
pub struct OasisVfs {
    pub plugins_root: PathBuf,
    entries: BTreeMap<String, VfsEntry>,
}

fn normalize_virtual_path(raw: &str) -> Result<String, String> {
    let cleaned = raw.trim().replace('\\', "/");
    let trimmed = cleaned.trim_start_matches('/');
    if trimmed.is_empty() {
        return Err("Empty virtual asset path".to_string());
    }
    for seg in trimmed.split('/') {
        if seg.is_empty() || seg == "." || seg == ".." {
            return Err(format!("Unsafe virtual asset path '{raw}'"));
        }
    }
    Ok(trimmed.to_string())
}

fn collect_files_recursive(dir: &Path, out: &mut Vec<PathBuf>) -> Result<(), String> {
    let mut items: Vec<PathBuf> = fs::read_dir(dir)
        .map_err(|e| format!("Failed to read asset dir {}: {e}", dir.display()))?
        .filter_map(|r| r.ok().map(|e| e.path()))
        .collect();
    items.sort();
    for p in items {
        if p.is_dir() {
            collect_files_recursive(&p, out)?;
        } else if p.is_file() {
            out.push(p);
        }
    }
    Ok(())
}

pub fn resolve_plugin_roots(loadorder_path: &Path) -> Vec<PathBuf> {
    let lo_dir = loadorder_path.parent().unwrap_or_else(|| Path::new(".")).to_path_buf();
    let norm = lo_dir.to_string_lossy().replace('\\', "/");
    if let Some(prefix) = norm.strip_suffix("data/oasis/plugins") {
        let shipped = PathBuf::from(format!("{prefix}packages/oasis/plugins"));
        let mut out = Vec::new();
        if shipped.is_dir() { out.push(shipped); }
        out.push(lo_dir);
        return out;
    }
    if let Some(prefix) = norm.strip_suffix("packages/oasis/plugins") {
        let user = PathBuf::from(format!("{prefix}data/oasis/plugins"));
        let mut out = vec![lo_dir];
        if user.is_dir() { out.push(user); }
        return out;
    }
    vec![lo_dir]
}

impl OasisVfs {
    pub fn from_loadorder(loadorder_path: &Path) -> Result<Self, String> {
        let raw = fs::read_to_string(loadorder_path)
            .map_err(|e| format!("Failed to read {}: {e}", loadorder_path.display()))?;
        let lo: LoadOrderFile = serde_yaml::from_str(&raw)
            .map_err(|e| format!("Invalid loadorder.yaml: {e}"))?;
        let roots = resolve_plugin_roots(loadorder_path);
        let primary_root = roots.first().cloned().unwrap_or_else(|| PathBuf::from("."));
        let mut mounted = Vec::new();
        for entry in lo.plugins.into_iter().filter(|p| p.enabled) {
            let plugin_id = entry
                .path
                .split(['/', '\\'])
                .next()
                .unwrap_or(&entry.path)
                .trim_end_matches(".oesm")
                .trim_end_matches(".oesp")
                .trim_end_matches(".oesl")
                .to_string();
            for root in &roots {
                let plugin_dir = root.join(&entry.path);
                if plugin_dir.is_dir() {
                    mounted.push((plugin_id.clone(), plugin_dir));
                }
            }
        }
        Self::from_plugin_dirs(primary_root, &mounted)
    }

    pub fn from_plugin_dirs(
        plugins_root: PathBuf,
        mounted_plugins: &[(String, PathBuf)],
    ) -> Result<Self, String> {
        let mut entries: BTreeMap<String, VfsEntry> = BTreeMap::new();
        for (plugin_id, plugin_dir) in mounted_plugins {
            for asset_root in ASSET_ROOTS {
                let sub = plugin_dir.join(asset_root);
                if !sub.is_dir() {
                    continue;
                }
                let mut files = Vec::new();
                collect_files_recursive(&sub, &mut files)?;
                for file in files {
                    let rel = file
                        .strip_prefix(plugin_dir)
                        .map_err(|e| e.to_string())?
                        .to_string_lossy()
                        .replace('\\', "/");
                    let vpath = normalize_virtual_path(&rel)?;
                    let byte_len = fs::metadata(&file).map(|m| m.len()).unwrap_or(0);
                    if let Some(existing) = entries.get_mut(&vpath) {
                        existing.overridden_plugins.push(existing.winning_plugin.clone());
                        existing.winning_plugin = plugin_id.clone();
                        existing.disk_path = file;
                        existing.byte_len = byte_len;
                    } else {
                        entries.insert(
                            vpath.clone(),
                            VfsEntry {
                                virtual_path: vpath,
                                disk_path: file,
                                defining_plugin: plugin_id.clone(),
                                winning_plugin: plugin_id.clone(),
                                overridden_plugins: Vec::new(),
                                byte_len,
                            },
                        );
                    }
                }
            }
        }
        Ok(Self {
            plugins_root,
            entries,
        })
    }

    pub fn resolve(&self, virtual_path: &str) -> Result<Option<&VfsEntry>, String> {
        let norm = normalize_virtual_path(virtual_path)?;
        Ok(self.entries.get(&norm))
    }

    pub fn read_to_string(&self, virtual_path: &str) -> Result<String, String> {
        let entry = self
            .resolve(virtual_path)?
            .ok_or_else(|| format!("VFS asset '{virtual_path}' not found"))?;
        fs::read_to_string(&entry.disk_path)
            .map_err(|e| format!("Failed to read VFS asset '{}': {e}", entry.disk_path.display()))
    }

    pub fn read_bytes(&self, virtual_path: &str) -> Result<Vec<u8>, String> {
        let entry = self
            .resolve(virtual_path)?
            .ok_or_else(|| format!("VFS asset '{virtual_path}' not found"))?;
        fs::read(&entry.disk_path)
            .map_err(|e| format!("Failed to read VFS binary '{}': {e}", entry.disk_path.display()))
    }

    pub fn manifest(&self) -> Vec<VfsAssetSummary> {
        self.entries
            .values()
            .map(|e| VfsAssetSummary {
                virtual_path: e.virtual_path.clone(),
                winning_plugin: e.winning_plugin.clone(),
                overridden_plugins: e.overridden_plugins.clone(),
                byte_len: e.byte_len,
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn vfs_resolves_overrides_and_rejects_traversal() {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let root = std::env::temp_dir().join(format!("oasis_vfs_test_{nanos}"));
        let p1 = root.join("core.oesm");
        let p2 = root.join("patch.oesl");
        fs::create_dir_all(p1.join("meshes/furniture")).unwrap();
        fs::create_dir_all(p2.join("meshes/furniture")).unwrap();
        fs::write(p1.join("meshes/furniture/cushion.obj"), "v 0 0 0\n").unwrap();
        fs::write(p2.join("meshes/furniture/cushion.obj"), "v 1 1 1\n").unwrap();

        let vfs = OasisVfs::from_plugin_dirs(
            root.clone(),
            &[("core".into(), p1), ("patch".into(), p2)],
        )
        .unwrap();

        let entry = vfs.resolve("meshes/furniture/cushion.obj").unwrap().unwrap();
        assert_eq!(entry.winning_plugin, "patch");
        assert_eq!(entry.overridden_plugins, vec!["core".to_string()]);
        assert_eq!(vfs.read_to_string("meshes/furniture/cushion.obj").unwrap(), "v 1 1 1\n");
        assert!(vfs.resolve("../secret.txt").is_err());
        let _ = fs::remove_dir_all(root);
    }
}
