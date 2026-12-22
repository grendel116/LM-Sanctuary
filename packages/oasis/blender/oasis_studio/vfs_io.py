"""VFS & Load-Order Discovery for Oasis Studio (zero external dependencies)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import mini_yaml

ASSET_ROOTS = (
    "meshes",
    "animations",
    "textures",
    "morphs",
    "shaders",
    "materials",
    "light_placer",
    "scripts",
    "sound",
    "interface",
    "data",
)


@dataclass
class VfsContext:
    repo_root: Path
    loadorder_path: Path
    active_plugin: str
    plugin_layers: list[tuple[str, str, list[Path]]]  # (folder, plugin_id, [base_dir, user_override_dir])
    is_isolated_loadorder: bool


def default_repo_root() -> Path:
    env_r = os.environ.get("OASIS_REPO_ROOT", "").strip()
    if env_r and Path(env_r).is_dir():
        return Path(env_r).resolve()
    # packages/oasis/blender/oasis_studio/vfs_io.py -> repo root is parents[4]
    return Path(__file__).resolve().parents[4]


def _plugin_id_from_dirs(folder: str, dirs: list[Path]) -> str:
    pid = folder.split(".")[0]
    for d in dirs:
        mf = d / "plugin.yaml"
        if mf.is_file():
            mdoc = mini_yaml.load_file(mf) or {}
            if mdoc.get("id"):
                return str(mdoc["id"])
    return pid


def build_vfs_context(
    repo_root: str | Path | None = None,
    loadorder_path: str | Path | None = None,
    plugin_dirs: list[str | Path] | str | None = None,
) -> VfsContext:
    rr = Path(repo_root).resolve() if repo_root else default_repo_root()
    user_lo = (rr / "data" / "oasis" / "plugins" / "loadorder.yaml").resolve()
    pkg_lo = (rr / "packages" / "oasis" / "plugins" / "loadorder.yaml").resolve()
    isolated = False
    if loadorder_path and str(loadorder_path).strip():
        lo = Path(loadorder_path).resolve()
        isolated = lo not in (user_lo, pkg_lo)
    else:
        lo = user_lo if user_lo.is_file() else pkg_lo

    explicit_dirs: list[Path] = []
    if plugin_dirs:
        raw_list = json.loads(plugin_dirs) if isinstance(plugin_dirs, str) else list(plugin_dirs)
        for p in raw_list:
            cand = Path(str(p)).resolve()
            if cand.is_dir() and cand not in explicit_dirs:
                explicit_dirs.append(cand)

    lo_doc = (mini_yaml.load_file(lo) or {}) if lo.is_file() else {}
    active = str(lo_doc.get("active_plugin") or "").strip()
    plugins_cfg = lo_doc.get("plugins") or []

    layers: list[tuple[str, str, list[Path]]] = []
    if explicit_dirs:
        by_folder: dict[str, list[Path]] = {}
        order: list[str] = []
        for d in explicit_dirs:
            folder = d.name
            if folder not in by_folder:
                by_folder[folder] = []
                order.append(folder)
            by_folder[folder].append(d)
        for folder in order:
            dirs = by_folder[folder]
            layers.append((folder, _plugin_id_from_dirs(folder, dirs), dirs))
    else:
        if not lo.is_file():
            raise FileNotFoundError(f"loadorder.yaml not found: {lo}")
        for entry in plugins_cfg:
            if not isinstance(entry, dict) or not entry.get("enabled", True):
                continue
            folder = str(entry.get("path") or "").strip()
            if not folder:
                continue
            dirs: list[Path] = []
            if isolated:
                cand = lo.parent / folder
                if cand.is_dir():
                    dirs.append(cand)
            else:
                pkg_d = rr / "packages" / "oasis" / "plugins" / folder
                usr_d = rr / "data" / "oasis" / "plugins" / folder
                if pkg_d.is_dir():
                    dirs.append(pkg_d)
                if usr_d.is_dir() and usr_d.resolve() != pkg_d.resolve():
                    dirs.append(usr_d)
            if not dirs:
                continue
            layers.append((folder, _plugin_id_from_dirs(folder, dirs), dirs))

    if not active and layers:
        active = layers[-1][0]
    return VfsContext(
        repo_root=rr,
        loadorder_path=lo,
        active_plugin=active,
        plugin_layers=layers,
        is_isolated_loadorder=isolated,
    )


def build_vfs_context_from_scene(scene: Any) -> VfsContext:
    st = scene.oasis_studio
    raw_pdirs = getattr(st, "plugin_dirs_json", "") or ""
    pdirs = json.loads(raw_pdirs) if raw_pdirs.strip() else None
    return build_vfs_context(st.repo_root or None, st.loadorder_path or None, pdirs)


def resolve_vfs(ctx: VfsContext, vpath: str) -> Path | None:
    clean = str(vpath or "").replace("\\", "/").lstrip("/")
    if not clean:
        return None
    parts = clean.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        return None
    for _folder, _pid, dirs in reversed(ctx.plugin_layers):
        for d in reversed(dirs):
            cand = d / Path(*parts)
            if cand.is_file():
                return cand
    return None


def list_vfs_assets(
    ctx: VfsContext,
    prefix: str,
    suffixes: tuple[str, ...] = (".glb",),
) -> list[dict[str, Any]]:
    clean_pre = str(prefix or "").replace("\\", "/").strip("/")
    low_sufs = tuple(s.lower() for s in suffixes)
    winners: dict[str, dict[str, Any]] = {}
    for folder, pid, dirs in ctx.plugin_layers:
        for d in dirs:
            root = d / Path(*clean_pre.split("/")) if clean_pre else d
            if not root.is_dir():
                continue
            for f in sorted(root.rglob("*")):
                if not f.is_file():
                    continue
                if low_sufs and not f.name.lower().endswith(low_sufs):
                    continue
                vp = f.relative_to(d).as_posix()
                winners[vp] = {
                    "virtual_path": vp,
                    "disk_path": f,
                    "winning_plugin": pid,
                    "plugin_folder": folder,
                    "name": f.stem,
                }
    return [winners[k] for k in sorted(winners)]


def resolve_target_plugin_dir(
    ctx: VfsContext,
    *,
    target_plugin_folder: str | None = None,
) -> tuple[str, Path, bool]:
    folder = (target_plugin_folder or ctx.active_plugin).strip()
    is_master = folder.lower().endswith(".oesm")
    if is_master:
        raise PermissionError(
            f"Master plugin '{folder}' is read-only in Oasis Studio; exports must target an active .oesp plugin."
        )
    if ctx.is_isolated_loadorder:
        dest = ctx.loadorder_path.parent / folder
    else:
        dest = ctx.repo_root / "data" / "oasis" / "plugins" / folder
    norm = dest.as_posix()
    if "/packages/" in norm:
        raise PermissionError(f"Refusing to write inside immutable packages/ directory: {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    pid = folder.split(".")[0]
    for f, p, _ in ctx.plugin_layers:
        if f == folder:
            pid = p
            break
    return pid, dest, is_master


def load_vfs_records(ctx: VfsContext) -> dict[str, dict[str, Any]]:
    """Load merged records across plugin_layers in load order without hitting the Flask server."""
    records: dict[str, dict[str, Any]] = {}
    for _folder, pid, dirs in ctx.plugin_layers:
        for d in dirs:
            rec_root = d / "records"
            if not rec_root.is_dir():
                continue
            files = sorted(
                f for f in rec_root.rglob("*")
                if f.is_file() and f.suffix.lower() in (".yaml", ".yml")
            )
            for f in files:
                parsed = mini_yaml.load_file(f)
                docs = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
                for doc in docs:
                    if not isinstance(doc, dict):
                        continue
                    rtype = str(doc.get("record_type") or "").strip()
                    data = doc.get("data")
                    data_dict = dict(data) if isinstance(data, dict) else {}
                    ov = str(doc.get("override") or "").strip()
                    eid = str(doc.get("editor_id") or "").strip()
                    if ov:
                        if ov in records:
                            records[ov]["data"] = {**records[ov]["data"], **data_dict}
                            records[ov]["winning_plugin"] = pid
                            records[ov]["source_path"] = f
                            if "disabled" in doc:
                                records[ov]["disabled"] = bool(doc["disabled"])
                            if "deleted" in doc:
                                records[ov]["deleted"] = bool(doc["deleted"])
                        else:
                            records[ov] = {
                                "editor_id": ov,
                                "record_type": rtype,
                                "defining_plugin": "",
                                "winning_plugin": pid,
                                "local_id": None,
                                "data": data_dict,
                                "source_path": f,
                                "disabled": bool(doc.get("disabled", False)),
                                "deleted": bool(doc.get("deleted", False)),
                            }
                    elif eid:
                        records[eid] = {
                            "editor_id": eid,
                            "record_type": rtype,
                            "defining_plugin": pid,
                            "winning_plugin": pid,
                            "local_id": doc.get("local_id"),
                            "data": data_dict,
                            "source_path": f,
                            "disabled": bool(doc.get("disabled", False)),
                            "deleted": bool(doc.get("deleted", False)),
                        }
    return records


def find_animation_record_for_clip(
    ctx: VfsContext,
    clip_vpath: str,
    clip_name: str = "",
) -> dict[str, Any] | None:
    """Resolve the existing Animation record matching clip_path (or clip_name fallback)."""
    norm_vp = str(clip_vpath or "").replace("\\", "/").lstrip("/").lower()
    norm_name = str(clip_name or "").strip().lower()
    records = load_vfs_records(ctx)
    by_name: dict[str, Any] | None = None
    for rec in records.values():
        if rec.get("deleted") or str(rec.get("record_type") or "") != "Animation":
            continue
        rdata = rec.get("data") or {}
        rc_path = str(rdata.get("clip_path") or "").replace("\\", "/").lstrip("/").lower()
        if norm_vp and rc_path == norm_vp:
            return rec
        rc_name = str(rdata.get("clip_name") or "").strip().lower()
        if norm_name and rc_name == norm_name and by_name is None:
            by_name = rec
    return by_name


def next_plugin_local_id(plugin_dir: Path) -> int:
    """Return next unused integer local_id inside plugin_dir/records."""
    rec_root = plugin_dir / "records"
    max_id = 99
    if rec_root.is_dir():
        for f in rec_root.rglob("*"):
            if not f.is_file() or f.suffix.lower() not in (".yaml", ".yml"):
                continue
            parsed = mini_yaml.load_file(f)
            docs = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
            for doc in docs:
                if isinstance(doc, dict) and doc.get("local_id") is not None:
                    try:
                        max_id = max(max_id, int(doc["local_id"]))
                    except (TypeError, ValueError):
                        pass
    return max_id + 1


def load_neck_seam_contract(ctx: VfsContext) -> dict[str, Any] | None:
    p = resolve_vfs(ctx, "morphs/actors/humanoid/neck_seam_contract.json")
    if p is None or not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def load_merged_morph_bank(ctx: VfsContext) -> dict[str, Any]:
    """Load core_bodyslide.yaml + .npz and merge any .oesp morph extensions in load order."""
    yaml_assets = list_vfs_assets(ctx, "morphs/actors/humanoid", suffixes=(".yaml", ".yml"))
    # Ensure core_bodyslide.yaml is processed first, then any additional .oesp banks
    yaml_assets.sort(key=lambda a: (0 if a["name"] == "core_bodyslide" else 1, a["virtual_path"]))

    targets_by_id: dict[str, dict[str, Any]] = {}
    head_deltas: dict[str, np.ndarray] = {}
    body_deltas: dict[str, np.ndarray] = {}
    eyes_deltas: dict[str, np.ndarray] = {}
    merged_groups: dict[str, list[dict[str, Any]]] = {"bodyslide": [], "face": []}
    group_map: dict[tuple[str, str], dict[str, Any]] = {}
    head_seam_indices: list[int] = []
    body_seam_indices: list[int] = []
    head_vcount = 0
    body_vcount = 0
    eyes_vcount = 0

    for asset in yaml_assets:
        doc = mini_yaml.load_file(asset["disk_path"])
        if not isinstance(doc, dict) or "targets" not in doc:
            continue
        npz_vp = str(doc.get("npz_path") or "")
        npz_disk = resolve_vfs(ctx, npz_vp) if npz_vp else asset["disk_path"].with_suffix(".npz")
        if npz_disk is None or not npz_disk.is_file():
            continue
        npz = np.load(npz_disk)
        hd = npz["head_deltas"].astype(np.float32) if "head_deltas" in npz.files else None
        bd = npz["body_deltas"].astype(np.float32) if "body_deltas" in npz.files else None
        ed = npz["eyes_deltas"].astype(np.float32) if "eyes_deltas" in npz.files else None

        if not head_seam_indices and doc.get("head_seam_indices"):
            head_seam_indices = [int(x) for x in doc["head_seam_indices"]]
        if not body_seam_indices and doc.get("body_seam_indices"):
            body_seam_indices = [int(x) for x in doc["body_seam_indices"]]
        if hd is not None and not head_vcount:
            head_vcount = int(hd.shape[1])
        if bd is not None and not body_vcount:
            body_vcount = int(bd.shape[1])
        if ed is not None and not eyes_vcount:
            eyes_vcount = int(ed.shape[1])

        for t in doc.get("targets") or []:
            tid = str(t["id"])
            idx = int(t["index"])
            targets_by_id[tid] = dict(t)
            if hd is not None and idx < len(hd):
                head_deltas[tid] = hd[idx]
            if bd is not None and idx < len(bd):
                body_deltas[tid] = bd[idx]
            if ed is not None and idx < len(ed):
                eyes_deltas[tid] = ed[idx]

        s_groups = doc.get("slider_groups") or {}
        for tab_key in ("bodyslide", "face"):
            for grp in s_groups.get(tab_key) or []:
                gid = str(grp.get("id") or "custom")
                glabel = str(grp.get("label") or gid)
                g_key = (tab_key, gid)
                if g_key not in group_map:
                    g_entry = {"id": gid, "label": glabel, "sliders": []}
                    group_map[g_key] = g_entry
                    merged_groups[tab_key].append(g_entry)
                existing_sids = {s["id"]: i for i, s in enumerate(group_map[g_key]["sliders"])}
                for sl in grp.get("sliders") or []:
                    sid = str(sl["id"])
                    if sid in existing_sids:
                        group_map[g_key]["sliders"][existing_sids[sid]] = dict(sl)
                    else:
                        group_map[g_key]["sliders"].append(dict(sl))

    return {
        "targets": targets_by_id,
        "head_deltas": head_deltas,
        "body_deltas": body_deltas,
        "eyes_deltas": eyes_deltas,
        "slider_groups": merged_groups,
        "head_seam_indices": head_seam_indices,
        "body_seam_indices": body_seam_indices,
        "head_vertex_count": head_vcount,
        "body_vertex_count": body_vcount,
        "eyes_vertex_count": eyes_vcount,
    }
