"""Pure-Python two-tier plugin VFS, zero-YAML .glb auto-discovery, and YAML record store."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import shutil
import struct
from typing import Any
import zipfile

import yaml

from oasis.record_io import RECORD_FOLDERS, plugin_record_path, record_folder, safe_record_stem
from shell.paths import OASIS_PLUGINS_DIR, OASIS_USER_PLUGINS_DIR, ROOT_DIR

DEFAULT_CELL_ID = "sanctuary:cell_sanctuary_pool"
ASSET_ROOTS = (
    "meshes",
    "animations",
    "textures",
    "light_placer",
    "shaders",
    "materials",
    "scripts",
    "sound",
    "interface",
    "data",
)
MODEL_SUFFIXES = (".glb", ".vrm")


def _clean_rel_posix(raw: str) -> str:
    return str(raw or "").replace("\\", "/").strip().lstrip("/")


def _is_default_plugins_root(plugins_dir: Path, user_plugins_dir: Path | None = None) -> bool:
    if user_plugins_dir is not None:
        return user_plugins_dir.resolve() != plugins_dir.resolve()
    return plugins_dir.resolve() == OASIS_PLUGINS_DIR.resolve()


def _writable_loadorder_path(plugins_dir: Path, user_plugins_dir: Path) -> Path:
    return (user_plugins_dir / "loadorder.yaml") if _is_default_plugins_root(plugins_dir, user_plugins_dir) else (plugins_dir / "loadorder.yaml")


def plugin_layers(folder_name: str, plugins_dir: Path = OASIS_PLUGINS_DIR, user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR) -> list[Path]:
    if not folder_name:
        return []
    roots = [plugins_dir, user_plugins_dir] if _is_default_plugins_root(plugins_dir, user_plugins_dir) else [plugins_dir]
    return [r / folder_name for r in roots if (r / folder_name).is_dir()]


def has_valid_plugin_dir(folder_name: str, plugins_dir: Path = OASIS_PLUGINS_DIR, user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR) -> bool:
    for pdir in plugin_layers(folder_name, plugins_dir, user_plugins_dir):
        if (pdir / "plugin.yaml").is_file():
            return True
        if folder_name.lower().endswith((".oesm", ".oesp", ".oesl")):
            try:
                if any(pdir.iterdir()):
                    return True
            except OSError:
                pass
    return False


def read_plugin_manifest(plugin_dir: Path) -> dict[str, Any]:
    manifest_path = plugin_dir / "plugin.yaml"
    if not manifest_path.is_file():
        return {}
    try:
        parsed = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def plugin_id_of(plugin_dir: Path) -> str:
    manifest = read_plugin_manifest(plugin_dir)
    return str(manifest.get("id") or plugin_dir.stem).strip()


def plugin_namespace_for_folder(
    folder_name: str,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> str:
    for layer in reversed(plugin_layers(folder_name, plugins_dir, user_plugins_dir)):
        pid = plugin_id_of(layer)
        if pid:
            return pid.split(".", 1)[0].lower()
    return folder_name.split(".", 1)[0].lower()


def discover_plugin_folders(
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    shipped_lo = plugins_dir / "loadorder.yaml"
    two_tier = _is_default_plugins_root(plugins_dir, user_plugins_dir)
    if two_tier and shipped_lo.is_file():
        shipped = yaml.safe_load(shipped_lo.read_text(encoding="utf-8")) or {}
        for entry in shipped.get("plugins") or []:
            folder = str(entry.get("path") or "").strip() if isinstance(entry, dict) else ""
            if folder and folder not in seen and has_valid_plugin_dir(folder, plugins_dir, user_plugins_dir):
                seen.add(folder)
                ordered.append(folder)

    roots = [plugins_dir, user_plugins_dir] if two_tier else [plugins_dir]
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            folder = child.name
            if folder in seen:
                continue
            if (child / "plugin.yaml").is_file() or (
                folder.lower().endswith((".oesm", ".oesp", ".oesl")) and any(child.iterdir())
            ):
                seen.add(folder)
                ordered.append(folder)
    return ordered


def reconcile_loadorder(
    loadorder_path: Path | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> Path:
    shipped_lo_path = plugins_dir / "loadorder.yaml"
    two_tier = _is_default_plugins_root(plugins_dir, user_plugins_dir)
    target_lo = loadorder_path or (
        (user_plugins_dir / "loadorder.yaml")
        if two_tier and (user_plugins_dir / "loadorder.yaml").is_file()
        else shipped_lo_path
    )
    if target_lo.is_dir():
        raise ValueError(f"Expected loadorder.yaml file path, got directory: {target_lo}")

    raw_target = target_lo.read_text(encoding="utf-8") if target_lo.is_file() else ""
    lo_data = yaml.safe_load(raw_target) if raw_target else {}
    if not isinstance(lo_data, dict):
        lo_data = {}

    raw_entries = list(lo_data.get("plugins") or [])
    discovered = discover_plugin_folders(plugins_dir, user_plugins_dir)
    shipped_lo: dict[str, Any] = {}
    if two_tier and shipped_lo_path.is_file() and target_lo.resolve() != shipped_lo_path.resolve():
        parsed_shipped = yaml.safe_load(shipped_lo_path.read_text(encoding="utf-8"))
        if isinstance(parsed_shipped, dict):
            shipped_lo = parsed_shipped
    shipped_enabled_by_path = {
        str(e.get("path") or "").strip(): bool(e.get("enabled", True))
        for e in (shipped_lo.get("plugins") or [])
        if isinstance(e, dict) and str(e.get("path") or "").strip()
    }

    cleaned: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        folder = str(entry.get("path") or "").strip()
        if not folder or folder in seen_paths or not has_valid_plugin_dir(folder, plugins_dir, user_plugins_dir):
            continue
        seen_paths.add(folder)
        enabled = True if folder == "core.oesm" else bool(entry.get("enabled", True))
        cleaned.append({"path": folder, "enabled": enabled})

    missing = [folder for folder in discovered if folder not in seen_paths]
    if missing:
        if "core.oesm" in missing:
            cleaned.insert(0, {"path": "core.oesm", "enabled": True})
            seen_paths.add("core.oesm")
        if "sanctuary.oesp" in missing:
            core_idx = next((i for i, e in enumerate(cleaned) if e["path"] == "core.oesm"), -1)
            cleaned.insert(
                core_idx + 1,
                {"path": "sanctuary.oesp", "enabled": shipped_enabled_by_path.get("sanctuary.oesp", True)},
            )
            seen_paths.add("sanctuary.oesp")
        for folder in missing:
            if folder not in seen_paths:
                cleaned.append({"path": folder, "enabled": shipped_enabled_by_path.get(folder, True)})
                seen_paths.add(folder)

    core_entries = [e for e in cleaned if e["path"] == "core.oesm"]
    other_entries = [e for e in cleaned if e["path"] != "core.oesm"]
    cleaned = core_entries + other_entries

    enabled_folders = [e["path"] for e in cleaned if e.get("enabled")]
    cur_active = str(lo_data.get("active_plugin") or "").strip()
    active_valid = False
    if cur_active:
        for e in cleaned:
            if not e.get("enabled"):
                continue
            folder = e["path"]
            layers = plugin_layers(folder, plugins_dir, user_plugins_dir)
            top_id = plugin_id_of(layers[-1]) if layers else ""
            if folder == cur_active or (top_id and top_id == cur_active):
                cur_active = folder
                active_valid = True
                break
    if not active_valid:
        shipped_active = str(shipped_lo.get("active_plugin") or "").strip()
        non_masters = [f for f in enabled_folders if not f.endswith(".oesm")]
        if shipped_active and shipped_active in enabled_folders:
            cur_active = shipped_active
        elif "sanctuary.oesp" in enabled_folders:
            cur_active = "sanctuary.oesp"
        elif non_masters:
            cur_active = non_masters[-1]
        elif enabled_folders:
            cur_active = enabled_folders[-1]
        else:
            cur_active = ""

    next_lo: dict[str, Any] = {
        "schema_version": int(lo_data.get("schema_version") or 1),
        "plugins": cleaned,
    }
    if cur_active:
        next_lo["active_plugin"] = cur_active

    changed = (
        cleaned != raw_entries
        or cur_active != str(lo_data.get("active_plugin") or "").strip()
        or int(lo_data.get("schema_version") or 0) != next_lo["schema_version"]
    )
    if changed and (cleaned or raw_entries):
        dest = (
            target_lo
            if target_lo.is_file() and (not two_tier or target_lo.resolve() != shipped_lo_path.resolve())
            else _writable_loadorder_path(plugins_dir, user_plugins_dir)
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(yaml.safe_dump(next_lo, sort_keys=False), encoding="utf-8")
        return dest
    return target_lo


def inspect_glb_header(glb_path: Path) -> dict[str, Any]:
    """Read binary GLB/VRM header JSON chunk without external dependencies."""
    raw = glb_path.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError(f"Not a valid binary GLB/VRM file: {glb_path}")
    _magic, version, _total_len = struct.unpack_from("<III", raw, 0)
    chunk_len, chunk_type = struct.unpack_from("<II", raw, 12)
    if chunk_type != 0x4E4F534A or 20 + chunk_len > len(raw):
        raise ValueError(f"Missing GLTF JSON chunk in: {glb_path}")
    gltf = json.loads(raw[20 : 20 + chunk_len].decode("utf-8"))

    accessors = gltf.get("accessors") or []
    meshes = gltf.get("meshes") or []
    nodes = gltf.get("nodes") or []
    skins = gltf.get("skins") or []
    animations = gltf.get("animations") or []

    min_v = [float("inf"), float("inf"), float("inf")]
    max_v = [float("-inf"), float("-inf"), float("-inf")]
    vertex_count = 0
    morph_names: list[str] = []

    for mesh in meshes:
        extras = mesh.get("extras") or {}
        if isinstance(extras.get("targetNames"), list):
            for tn in extras["targetNames"]:
                name_str = str(tn).strip()
                if name_str and name_str not in morph_names:
                    morph_names.append(name_str)
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            pos_idx = attrs.get("POSITION")
            if isinstance(pos_idx, int) and 0 <= pos_idx < len(accessors):
                acc = accessors[pos_idx]
                vertex_count += int(acc.get("count") or 0)
                lo = acc.get("min")
                hi = acc.get("max")
                if isinstance(lo, list) and len(lo) >= 3 and isinstance(hi, list) and len(hi) >= 3:
                    for axis in range(3):
                        min_v[axis] = min(min_v[axis], float(lo[axis]))
                        max_v[axis] = max(max_v[axis], float(hi[axis]))

    if min_v[0] == float("inf"):
        min_v = [-0.25, 0.0, -0.25]
        max_v = [0.25, 0.5, 0.25]

    dims = [round(max(0.05, max_v[i] - min_v[i]), 4) for i in range(3)]
    joint_count = sum(len(s.get("joints") or []) for s in skins if isinstance(s, dict))
    anim_names = [str(a.get("name") or f"clip_{idx}") for idx, a in enumerate(animations)]
    is_vrm = glb_path.suffix.lower() == ".vrm" or "VRM" in (gltf.get("extensions") or {}) or "VRMC_vrm" in (gltf.get("extensions") or {})

    return {
        "version": int(version),
        "bytes": len(raw),
        "mesh_count": len(meshes),
        "node_count": len(nodes),
        "vertex_count": vertex_count,
        "has_skin": bool(skins),
        "joint_count": joint_count,
        "morph_targets": morph_names,
        "animations": anim_names,
        "is_vrm": is_vrm,
        "aabb": {"min": [round(x, 4) for x in min_v], "max": [round(x, 4) for x in max_v]},
        "dimensions_m": dims,
    }


def _collect_referenced_paths(records: dict[str, dict[str, Any]]) -> set[str]:
    refs: set[str] = set()
    for rec in records.values():
        data = rec.get("data") or {}
        if not isinstance(data, dict):
            continue
        for key in ("mesh_path", "skeleton_path", "clip_path"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                refs.add(_clean_rel_posix(val).lower())
        bm = data.get("body_meshes")
        if isinstance(bm, dict):
            for val in bm.values():
                if isinstance(val, str) and val.strip():
                    refs.add(_clean_rel_posix(val).lower())
    return refs


def _infer_auto_glb_record(
    rel_posix: str,
    plugin_folder: str,
    ns: str,
    full_path: Path,
) -> dict[str, Any] | None:
    low = rel_posix.lower()
    if low.startswith("meshes/actors/edited/"):
        return None
    try:
        info = inspect_glb_header(full_path)
    except Exception:
        return None

    parts = Path(rel_posix).parts
    stem = safe_record_stem(Path(rel_posix).stem)
    category = safe_record_stem(parts[1]) if len(parts) > 2 else safe_record_stem(parts[0])

    if low.startswith("animations/"):
        record_type = "Animation"
        editor_id = f"{ns}:anim_{stem}"
        data: dict[str, Any] = {
            "clip_path": rel_posix,
            "animations": info["animations"],
            "auto_discovered": True,
        }
    elif low.startswith("meshes/actors/") or info["is_vrm"]:
        record_type = "Actor"
        editor_id = f"{ns}:actor_{stem}"
        data = {
            "mesh_path": rel_posix,
            "dimensions_m": info["dimensions_m"],
            "aabb": info["aabb"],
            "has_skin": info["has_skin"],
            "morph_targets": info["morph_targets"],
            "auto_discovered": True,
        }
    elif low.startswith(("meshes/monsters/", "meshes/creatures/")):
        record_type = "Monster"
        editor_id = f"{ns}:monster_{stem}"
        data = {
            "mesh_path": rel_posix,
            "dimensions_m": info["dimensions_m"],
            "aabb": info["aabb"],
            "colliders": ["auto_jolt"],
            "auto_discovered": True,
        }
    elif low.startswith(("meshes/items/", "meshes/weapons/", "meshes/armor/", "meshes/potions/")):
        record_type = "Item"
        editor_id = f"{ns}:item_{stem}"
        data = {
            "mesh_path": rel_posix,
            "mesh_archetype": category,
            "dimensions_m": info["dimensions_m"],
            "aabb": info["aabb"],
            "colliders": ["auto_jolt"],
            "auto_discovered": True,
        }
    else:
        record_type = "Object"
        cat_prefix = category if category and category != "meshes" else "object"
        editor_id = f"{ns}:{cat_prefix}_{stem}"
        data = {
            "mesh_path": rel_posix,
            "mesh_archetype": category or "prop",
            "dimensions_m": info["dimensions_m"],
            "aabb": info["aabb"],
            "colliders": ["auto_jolt"],
            "auto_discovered": True,
        }

    return {
        "record_type": record_type,
        "local_id": 0,
        "editor_id": editor_id,
        "source_plugin": plugin_folder,
        "auto_discovered": True,
        "file_path": rel_posix,
        "data": data,
    }


def _repo_relpath(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def scan_two_tier_catalog(
    loadorder_path: Path | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
    include_auto_glb: bool = True,
) -> dict[str, Any]:
    eff_lo = reconcile_loadorder(loadorder_path, plugins_dir, user_plugins_dir)
    lo_doc = yaml.safe_load(eff_lo.read_text(encoding="utf-8")) if eff_lo.is_file() else {}
    if not isinstance(lo_doc, dict):
        lo_doc = {}

    plugins_entries = list(lo_doc.get("plugins") or [])
    active_plugin = str(lo_doc.get("active_plugin") or "").strip()

    records: dict[str, dict[str, Any]] = {}
    tombstones: set[str] = set()
    scripts: list[dict[str, Any]] = []
    scripts_by_id: dict[str, dict[str, Any]] = {}
    vfs_assets: dict[str, dict[str, Any]] = {}
    load_order_meta: list[dict[str, Any]] = []

    for slot_idx, entry in enumerate(plugins_entries):
        if not isinstance(entry, dict):
            continue
        folder = str(entry.get("path") or "").strip()
        enabled = bool(entry.get("enabled", True))
        layers = plugin_layers(folder, plugins_dir, user_plugins_dir)
        manifest = read_plugin_manifest(layers[-1]) if layers else {}
        pid = str(manifest.get("id") or folder.split(".", 1)[0]).strip()
        ns = pid.split(".", 1)[0].lower()

        plugin_rec_count = 0
        if enabled:
            for layer in layers:
                records_dir = layer / "records"
                if records_dir.is_dir():
                    for ypath in sorted(records_dir.rglob("*.yaml")):
                        try:
                            doc = yaml.safe_load(ypath.read_text(encoding="utf-8"))
                        except Exception:
                            continue
                        if not isinstance(doc, dict):
                            continue
                        ed = str(doc.get("editor_id") or "").strip()
                        rt = str(doc.get("record_type") or "").strip()
                        if not ed or not rt:
                            continue
                        if doc.get("deleted") is True:
                            tombstones.add(ed)
                            records.pop(ed, None)
                            continue
                        tombstones.discard(ed)
                        plugin_rec_count += 1
                        records[ed] = {
                            "record_type": rt,
                            "local_id": int(doc.get("local_id") or 0),
                            "editor_id": ed,
                            "data": copy.deepcopy(doc.get("data") or {}),
                            "source_plugin": folder,
                            "source_file": _repo_relpath(ypath),
                            "source_layer": "data" if (user_plugins_dir.exists() and layer.is_relative_to(user_plugins_dir)) else "packages",
                            "auto_discovered": False,
                        }

                for asset_root in ASSET_ROOTS:
                    rdir = layer / asset_root
                    if not rdir.is_dir():
                        continue
                    for fpath in sorted(rdir.rglob("*")):
                        if not fpath.is_file():
                            continue
                        suf = fpath.suffix.lower()
                        if suf.startswith(".blend") and suf != ".blend":
                            continue
                        rel = fpath.relative_to(layer).as_posix()
                        vfs_assets[rel] = {
                            "path": rel,
                            "plugin": folder,
                            "namespace": ns,
                            "abs_path": str(fpath),
                            "bytes": fpath.stat().st_size,
                        }
                        if asset_root == "scripts" and suf in (".rhai", ".gd"):
                            sid = f"{ns}:{fpath.stem}"
                            scripts_by_id[sid] = {
                                "id": sid,
                                "plugin": folder,
                                "path": rel,
                                "source": fpath.read_text(encoding="utf-8", errors="replace"),
                            }

        load_order_meta.append(
            {
                "slot": f"0x{slot_idx:02X}" if enabled else "OFF",
                "folder": folder,
                "id": pid,
                "enabled": enabled,
                "active": folder == active_plugin or pid == active_plugin,
                "kind": str(manifest.get("kind") or ("master" if folder.endswith(".oesm") else "patch")),
                "version": str(manifest.get("version") or "0.1.0"),
                "record_count": plugin_rec_count,
            }
        )

    auto_glb_count = 0
    if include_auto_glb:
        referenced = _collect_referenced_paths(records)
        for rel, asset in sorted(vfs_assets.items()):
            low = rel.lower()
            if not low.endswith(MODEL_SUFFIXES):
                continue
            if not (low.startswith("meshes/") or low.startswith("animations/")):
                continue
            if low in referenced:
                continue
            auto_rec = _infer_auto_glb_record(rel, asset["plugin"], asset["namespace"], Path(asset["abs_path"]))
            if not auto_rec:
                continue
            ed = auto_rec["editor_id"]
            if ed in tombstones or ed in records:
                continue
            records[ed] = auto_rec
            auto_glb_count += 1

    scripts = sorted(scripts_by_id.values(), key=lambda s: s["id"])
    return {
        "ok": True,
        "active_plugin": active_plugin,
        "loadorder_path": str(eff_lo),
        "plugins": load_order_meta,
        "records": records,
        "records_list": sorted(records.values(), key=lambda r: (r["record_type"], r["editor_id"])),
        "scripts": scripts,
        "vfs_assets": vfs_assets,
        "record_count": len(records),
        "auto_glb_count": auto_glb_count,
    }


def resolve_vfs_asset(
    virtual_path: str,
    loadorder_path: Path | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> Path | None:
    cleaned = _clean_rel_posix(virtual_path)
    if not cleaned:
        raise ValueError("Empty virtual asset path")
    parts = cleaned.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        raise ValueError(f"Invalid virtual asset path: {virtual_path}")
    if parts[0] not in ASSET_ROOTS:
        raise ValueError(f"Virtual path must start with one of {ASSET_ROOTS}: {virtual_path}")

    eff_lo = reconcile_loadorder(loadorder_path, plugins_dir, user_plugins_dir)
    lo = yaml.safe_load(eff_lo.read_text(encoding="utf-8")) or {}
    winner: Path | None = None
    for entry in lo.get("plugins") or []:
        if not isinstance(entry, dict) or not entry.get("enabled"):
            continue
        for layer in plugin_layers(str(entry.get("path") or ""), plugins_dir, user_plugins_dir):
            candidate = layer / Path(*parts)
            if candidate.is_file():
                winner = candidate
    return winner


def validate_loadorder(
    loadorder_path: Path | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> dict[str, Any]:
    if loadorder_path is not None and Path(loadorder_path).is_dir():
        raise ValueError(f"Expected loadorder.yaml file path, got directory: {loadorder_path}")
    cat = scan_two_tier_catalog(loadorder_path, plugins_dir, user_plugins_dir)
    errors: list[str] = []
    warnings: list[str] = []

    records = cat["records"]
    for ed, rec in records.items():
        rt = rec["record_type"]
        if rt not in RECORD_FOLDERS:
            errors.append(f"{ed}: unsupported record_type '{rt}'")
        data = rec.get("data") or {}
        if rt == "Cell":
            for ref in data.get("placed_refs") or []:
                base = str((ref or {}).get("base") or "").strip()
                if base and base not in records:
                    warnings.append(f"{ed} ref '{ref.get('ref_id')}': unresolved base '{base}'")
        mesh_rel = str(data.get("mesh_path") or "").strip()
        if mesh_rel:
            resolved = resolve_vfs_asset(mesh_rel, Path(cat["loadorder_path"]), plugins_dir, user_plugins_dir)
            if resolved is None:
                warnings.append(f"{ed}: missing mesh_path '{mesh_rel}'")
            elif resolved.suffix.lower() in MODEL_SUFFIXES:
                try:
                    inspect_glb_header(resolved)
                except Exception as exc:
                    errors.append(f"{ed}: invalid GLB '{mesh_rel}': {exc}")

    return {
        "ok": len(errors) == 0,
        "loadorder_path": cat["loadorder_path"],
        "active_plugin": cat["active_plugin"],
        "plugins": cat["plugins"],
        "record_count": cat["record_count"],
        "auto_glb_count": cat["auto_glb_count"],
        "validation": {"errors": errors, "warnings": warnings},
    }


def _active_writable_plugin_dir(
    loadorder_path: Path | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
    plugin_override: str | None = None,
) -> tuple[str, Path]:
    eff_lo = reconcile_loadorder(loadorder_path, plugins_dir, user_plugins_dir)
    lo = yaml.safe_load(eff_lo.read_text(encoding="utf-8")) or {}
    folder = str(plugin_override or lo.get("active_plugin") or "").strip()
    if not folder:
        for entry in reversed(lo.get("plugins") or []):
            if isinstance(entry, dict) and entry.get("enabled"):
                folder = str(entry.get("path") or "").strip()
                if folder:
                    break
    if not folder:
        folder = "sanctuary.oesp"
    base_root = user_plugins_dir if _is_default_plugins_root(plugins_dir, user_plugins_dir) else plugins_dir
    out_dir = base_root / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    if not (out_dir / "plugin.yaml").is_file():
        pid = folder.split(".", 1)[0]
        kind = "master" if folder.endswith(".oesm") else "patch"
        (out_dir / "plugin.yaml").write_text(
            yaml.safe_dump({"schema_version": 1, "id": pid, "kind": kind, "version": "0.1.0"}, sort_keys=False),
            encoding="utf-8",
        )
    return folder, out_dir


def _next_local_id(plugin_dir: Path) -> int:
    highest = 1
    records_dir = plugin_dir / "records"
    if records_dir.is_dir():
        for yp in records_dir.rglob("*.yaml"):
            try:
                doc = yaml.safe_load(yp.read_text(encoding="utf-8")) or {}
                highest = max(highest, int(doc.get("local_id") or 0))
            except Exception:
                pass
    return highest + 1


def save_form_override(
    editor_id: str,
    record_type: str,
    data: dict[str, Any],
    *,
    local_id: int | None = None,
    plugin_folder: str | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> dict[str, Any]:
    folder, pdir = _active_writable_plugin_dir(None, plugins_dir, user_plugins_dir, plugin_folder)
    record_folder(record_type)  # validate record_type
    out_path = plugin_record_path(pdir, editor_id, record_type)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    existing_id = 0
    if out_path.is_file():
        try:
            existing = yaml.safe_load(out_path.read_text(encoding="utf-8")) or {}
            existing_id = int(existing.get("local_id") or 0)
        except Exception:
            existing_id = 0

    lid = int(local_id) if local_id else (existing_id or _next_local_id(pdir))
    clean_data = copy.deepcopy(data if isinstance(data, dict) else {})
    clean_data.pop("auto_discovered", None)
    payload = {
        "record_type": record_type,
        "local_id": lid,
        "editor_id": editor_id,
        "data": clean_data,
    }
    out_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return {"ok": True, "editor_id": editor_id, "record_type": record_type, "plugin": folder, "path": str(out_path)}


def place_cell_reference(
    cell_id: str,
    base_id: str,
    position: list[float],
    rotation_deg: list[float] | None = None,
    scale: float = 1.0,
    ref_id: str | None = None,
    *,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> dict[str, Any]:
    cat = scan_two_tier_catalog(None, plugins_dir, user_plugins_dir)
    cell = cat["records"].get(cell_id)
    if not cell or cell.get("record_type") != "Cell":
        raise ValueError(f"Cell not found: {cell_id}")
    if base_id not in cat["records"]:
        raise ValueError(f"Base Form or GLB asset not found: {base_id}")

    cell_data = copy.deepcopy(cell.get("data") or {})
    refs = list(cell_data.get("placed_refs") or [])
    existing_ids = {str(r.get("ref_id") or "") for r in refs if isinstance(r, dict)}

    clean_ref = str(ref_id or "").strip()
    if not clean_ref:
        stem = safe_record_stem(base_id.split(":", 1)[-1])
        idx = 1
        while f"{stem}_{idx:02d}" in existing_ids:
            idx += 1
        clean_ref = f"{stem}_{idx:02d}"

    new_ref = {
        "ref_id": clean_ref,
        "base": base_id,
        "position": [round(float(position[0]), 4), round(float(position[1]), 4), round(float(position[2]), 4)],
        "rotation_deg": [round(float(x), 3) for x in (rotation_deg or [0.0, 0.0, 0.0])[:3]],
        "scale": round(float(scale), 4),
        "disabled": False,
        "plane": 0,
        "is_roof": False,
        "state_open": False,
    }
    replaced = False
    for i, item in enumerate(refs):
        if isinstance(item, dict) and str(item.get("ref_id") or "") == clean_ref:
            refs[i] = new_ref
            replaced = True
            break
    if not replaced:
        refs.append(new_ref)
    cell_data["placed_refs"] = refs

    saved = save_form_override(
        cell_id,
        "Cell",
        cell_data,
        local_id=int(cell.get("local_id") or 0) or None,
        plugins_dir=plugins_dir,
        user_plugins_dir=user_plugins_dir,
    )
    # Materialize auto-discovered GLB record strictly on placement in Cell
    base_rec = cat["records"][base_id]
    if base_rec.get("auto_discovered"):
        save_form_override(
            base_id,
            base_rec["record_type"],
            base_rec["data"],
            plugins_dir=plugins_dir,
            user_plugins_dir=user_plugins_dir,
        )
    return {"ok": True, "cell_id": cell_id, "ref": new_ref, "saved_cell": saved["path"]}


def update_cell_reference(
    cell_id: str,
    ref_id: str,
    *,
    position: list[float] | None = None,
    rotation_deg: list[float] | None = None,
    scale: float | None = None,
    disabled: bool | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> dict[str, Any]:
    cat = scan_two_tier_catalog(None, plugins_dir, user_plugins_dir)
    cell = cat["records"].get(cell_id)
    if not cell or cell.get("record_type") != "Cell":
        raise ValueError(f"Cell not found: {cell_id}")
    cell_data = copy.deepcopy(cell.get("data") or {})
    refs = list(cell_data.get("placed_refs") or [])
    target = next((r for r in refs if isinstance(r, dict) and str(r.get("ref_id") or "") == ref_id), None)
    if target is None:
        raise ValueError(f"Ref '{ref_id}' not found in cell '{cell_id}'")
    if position is not None:
        target["position"] = [round(float(x), 4) for x in position[:3]]
    if rotation_deg is not None:
        target["rotation_deg"] = [round(float(x), 3) for x in rotation_deg[:3]]
    if scale is not None:
        target["scale"] = round(float(scale), 4)
    if disabled is not None:
        target["disabled"] = bool(disabled)
    cell_data["placed_refs"] = refs
    save_form_override(
        cell_id,
        "Cell",
        cell_data,
        local_id=int(cell.get("local_id") or 0) or None,
        plugins_dir=plugins_dir,
        user_plugins_dir=user_plugins_dir,
    )
    return {"ok": True, "cell_id": cell_id, "ref": target}


def remove_cell_reference(
    cell_id: str,
    ref_id: str,
    *,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> dict[str, Any]:
    cat = scan_two_tier_catalog(None, plugins_dir, user_plugins_dir)
    cell = cat["records"].get(cell_id)
    if not cell or cell.get("record_type") != "Cell":
        raise ValueError(f"Cell not found: {cell_id}")
    cell_data = copy.deepcopy(cell.get("data") or {})
    refs = list(cell_data.get("placed_refs") or [])
    new_refs = [r for r in refs if not (isinstance(r, dict) and str(r.get("ref_id") or "") == ref_id)]
    if len(new_refs) == len(refs):
        raise ValueError(f"Ref '{ref_id}' not found in cell '{cell_id}'")
    cell_data["placed_refs"] = new_refs
    save_form_override(
        cell_id,
        "Cell",
        cell_data,
        local_id=int(cell.get("local_id") or 0) or None,
        plugins_dir=plugins_dir,
        user_plugins_dir=user_plugins_dir,
    )
    return {"ok": True, "cell_id": cell_id, "removed_ref_id": ref_id}


def import_glb_pack(
    source_path: Path,
    category: str = "furniture",
    *,
    plugin_folder: str | None = None,
    plugins_dir: Path = OASIS_PLUGINS_DIR,
    user_plugins_dir: Path = OASIS_USER_PLUGINS_DIR,
) -> dict[str, Any]:
    """Import loose .glb/.vrm files, directories, or .zip packs into meshes/<category>/ with zero YAML written."""
    src = Path(source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source asset path not found: {src}")
    folder, pdir = _active_writable_plugin_dir(None, plugins_dir, user_plugins_dir, plugin_folder)
    cat_slug = safe_record_stem(category) or "furniture"
    dest_dir = pdir / "meshes" / cat_slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    ns = plugin_namespace_for_folder(folder, plugins_dir, user_plugins_dir)

    imported: list[dict[str, Any]] = []
    if src.is_file() and src.suffix.lower() in MODEL_SUFFIXES:
        targets = [src]
        for f in targets:
            out = dest_dir / f.name
            shutil.copy2(f, out)
            rel = out.relative_to(pdir).as_posix()
            rec = _infer_auto_glb_record(rel, folder, ns, out)
            imported.append({"path": rel, "editor_id": rec["editor_id"] if rec else "", "bytes": out.stat().st_size})
    elif src.is_dir():
        for f in sorted(src.rglob("*")):
            if f.is_file() and f.suffix.lower() in MODEL_SUFFIXES:
                out = dest_dir / f.name
                shutil.copy2(f, out)
                rel = out.relative_to(pdir).as_posix()
                rec = _infer_auto_glb_record(rel, folder, ns, out)
                imported.append({"path": rel, "editor_id": rec["editor_id"] if rec else "", "bytes": out.stat().st_size})
    elif src.is_file() and src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                low = member.filename.lower()
                if not low.endswith(MODEL_SUFFIXES):
                    continue
                fname = Path(member.filename).name
                if not fname or fname.startswith("."):
                    continue
                out = dest_dir / fname
                with zf.open(member, "r") as src_stream:
                    out.write_bytes(src_stream.read())
                rel = out.relative_to(pdir).as_posix()
                rec = _infer_auto_glb_record(rel, folder, ns, out)
                imported.append({"path": rel, "editor_id": rec["editor_id"] if rec else "", "bytes": out.stat().st_size})
    else:
        raise ValueError(f"Unsupported import source (expected .glb, .vrm, directory, or .zip): {src}")

    return {"ok": True, "plugin": folder, "category": cat_slug, "count": len(imported), "imported": imported}
