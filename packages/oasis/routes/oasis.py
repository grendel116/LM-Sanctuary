"""Flask Blueprint for Oasis Builder, VFS asset server, and standalone oasis-game launcher."""

from __future__ import annotations

import atexit
import io
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import requests
import yaml
from flask import Blueprint, Response, jsonify, request

from shell.paths import OASIS_DATA_DIR, OASIS_DIR, OASIS_PLUGINS_DIR, OASIS_USER_PLUGINS_DIR, ROOT_DIR, SANCTUARY_LOGS_DIR
from oasis.record_io import plugin_record_path

oasis_bp = Blueprint("oasis", __name__, url_prefix="/api/oasis")

# Module attributes (not default args) so callers/tests can redirect them; functions read them at call time.
PLUGINS_DIR = OASIS_PLUGINS_DIR
USER_PLUGINS_DIR = OASIS_USER_PLUGINS_DIR
LOADORDER_PATH = PLUGINS_DIR / "loadorder.yaml"


def _is_default_plugins_root() -> bool:
    return PLUGINS_DIR.resolve() == OASIS_PLUGINS_DIR.resolve()


def _has_valid_plugin_dir(folder_name: str) -> bool:
    for pdir in _plugin_layers(folder_name):
        if (pdir / "plugin.yaml").is_file():
            return True
        if folder_name.lower().endswith((".oesm", ".oesp", ".oesl")):
            try:
                if any(pdir.iterdir()):
                    return True
            except OSError:
                pass
    return False


def _discover_plugin_folders_on_disk() -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    if _is_default_plugins_root() and LOADORDER_PATH.is_file():
        shipped = yaml.safe_load(LOADORDER_PATH.read_text(encoding="utf-8")) or {}
        for entry in shipped.get("plugins") or []:
            folder = str(entry.get("path") or "").strip() if isinstance(entry, dict) else ""
            if folder and folder not in seen and _has_valid_plugin_dir(folder):
                seen.add(folder)
                ordered.append(folder)

    roots = [PLUGINS_DIR, USER_PLUGINS_DIR] if _is_default_plugins_root() else [PLUGINS_DIR]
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


def _reconcile_loadorder_file(target_lo: Path) -> Path:
    raw_target = target_lo.read_text(encoding="utf-8") if target_lo.is_file() else ""
    lo_data = yaml.safe_load(raw_target) if raw_target else {}
    if not isinstance(lo_data, dict):
        lo_data = {}

    raw_entries = list(lo_data.get("plugins") or [])
    discovered = _discover_plugin_folders_on_disk()
    shipped_lo: dict[str, Any] = {}
    if _is_default_plugins_root() and LOADORDER_PATH.is_file() and target_lo.resolve() != LOADORDER_PATH.resolve():
        parsed_shipped = yaml.safe_load(LOADORDER_PATH.read_text(encoding="utf-8"))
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
        if not folder or folder in seen_paths or not _has_valid_plugin_dir(folder):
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
            pdir = _primary_plugin_dir(folder)
            if folder == cur_active or (pdir is not None and _plugin_id_of(pdir) == cur_active):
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
            if target_lo.is_file() and (not _is_default_plugins_root() or target_lo.resolve() != LOADORDER_PATH.resolve())
            else _writable_loadorder_path()
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(yaml.safe_dump(next_lo, sort_keys=False), encoding="utf-8")
        return dest
    return target_lo


def _effective_loadorder_path(loadorder_path: Path | None = None) -> Path:
    if loadorder_path is not None:
        return loadorder_path
    base = (
        USER_PLUGINS_DIR / "loadorder.yaml"
        if _is_default_plugins_root() and (USER_PLUGINS_DIR / "loadorder.yaml").is_file()
        else LOADORDER_PATH
    )
    return _reconcile_loadorder_file(base)


def _plugin_layers(folder_name: str) -> list[Path]:
    if not folder_name:
        return []
    roots = [PLUGINS_DIR, USER_PLUGINS_DIR] if _is_default_plugins_root() else [PLUGINS_DIR]
    return [r / folder_name for r in roots if (r / folder_name).is_dir()]


def _writable_plugin_dir(folder_name: str) -> Path:
    base = USER_PLUGINS_DIR if _is_default_plugins_root() else PLUGINS_DIR
    return base / folder_name
ENGINE_DIR = OASIS_DIR / "engine"
TARGET_RELEASE_DIR = ENGINE_DIR / "target" / "release"
TARGET_DEBUG_DIR = ENGINE_DIR / "target" / "debug"
OPAK_PATH = OASIS_DATA_DIR / "world.opak"
DEFAULT_CELL_ID = "sanctuary:cell_sanctuary_pool"
GAME_IPC_PORT = int(os.getenv("OASIS_GAME_IPC_PORT", "5191"))
GAME_IPC_URL = f"http://127.0.0.1:{GAME_IPC_PORT}"

_GAME_LOCK = threading.Lock()
_GAME_PROC: subprocess.Popen[bytes] | None = None
_EVENTS_LOCK = threading.Lock()
_PROGRAM_ACTIVATION_EVENTS: list[dict[str, Any]] = []

_ASSET_ROOTS = ("meshes", "animations", "textures", "light_placer", "shaders", "materials", "scripts", "sound", "interface", "data")


def resolve_engine_binary(name: str) -> Path:
    exe = f"{name}.exe" if os.name == "nt" else name
    for folder in (TARGET_RELEASE_DIR, TARGET_DEBUG_DIR):
        candidate = folder / exe
        if candidate.is_file():
            return candidate
    found = shutil.which(exe)
    if found:
        return Path(found)
    rel_release = (
        TARGET_RELEASE_DIR.relative_to(ROOT_DIR).as_posix()
        if TARGET_RELEASE_DIR.is_relative_to(ROOT_DIR)
        else str(TARGET_RELEASE_DIR)
    )
    rel_debug = (
        TARGET_DEBUG_DIR.relative_to(ROOT_DIR).as_posix()
        if TARGET_DEBUG_DIR.is_relative_to(ROOT_DIR)
        else str(TARGET_DEBUG_DIR)
    )
    raise FileNotFoundError(
        f"Oasis engine binary '{exe}' not found in {rel_release} or {rel_debug}. "
        "Run `cargo build --release --workspace` inside packages/oasis/engine."
    )


def _run_cli_json(binary_name: str, args: list[str], timeout: float = 30.0) -> dict[str, Any]:
    exe = resolve_engine_binary(binary_name)
    proc = subprocess.run(
        [str(exe), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if not stdout:
        raise RuntimeError(f"{binary_name} exited {proc.returncode}: {stderr or 'no output'}")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{binary_name} returned invalid JSON: {exc}\n{stdout}") from exc
    if proc.returncode != 0 and data.get("ok") is not False:
        raise RuntimeError(f"{binary_name} failed ({proc.returncode}): {stderr or stdout}")
    return data


def validate_plugins(loadorder_path: Path | None = None) -> dict[str, Any]:
    return _run_cli_json("forge-pack", ["validate", str(_effective_loadorder_path(loadorder_path)), "--json"])


def _enabled_plugin_dirs(loadorder_path: Path | None = None) -> list[Path]:
    loadorder_path = _effective_loadorder_path(loadorder_path)
    if not loadorder_path.is_file():
        return []
    lo = yaml.safe_load(loadorder_path.read_text(encoding="utf-8")) or {}
    out: list[Path] = []
    for entry in lo.get("plugins") or []:
        if not entry.get("enabled"):
            continue
        out.extend(_plugin_layers(str(entry.get("path") or "")))
    return out


def _writable_compile_plugin_dirs(plugin_dir: Path | None) -> list[Path]:
    if plugin_dir is not None:
        return [plugin_dir]
    if _is_default_plugins_root():
        return [p for p in _enabled_plugin_dirs() if p.is_relative_to(USER_PLUGINS_DIR)]
    return _enabled_plugin_dirs()


def compile_plugin_animations(plugin_dir: Path | None = None) -> list[str]:
    """Compile .blend animation files newer than their per-animation YAML records in enabled plugins."""
    from oasis.forge3d import compile_animation_blend_to_yaml

    target_dirs = _writable_compile_plugin_dirs(plugin_dir)
    compiled: list[str] = []
    repo_root = OASIS_DIR.parents[1]
    for pdir in target_dirs:
        anim_dir = pdir / "animations"
        if not anim_dir.is_dir():
            continue
        anim_yaml_dir = pdir / "records" / "animations"
        for blend_path in sorted(anim_dir.glob("*.blend")):
            if blend_path.suffix.lower() != ".blend" or not blend_path.is_file():
                continue
            yaml_out = anim_yaml_dir / f"{blend_path.stem}.yaml"
            clip_stem = blend_path.stem.split("_anim_", 1)[-1]
            glb_out = anim_dir / f"{clip_stem}.glb"
            blend_mtime = blend_path.stat().st_mtime
            if yaml_out.is_file() and blend_mtime <= yaml_out.stat().st_mtime + 0.05:
                continue
            if not yaml_out.is_file() and glb_out.is_file() and blend_mtime <= glb_out.stat().st_mtime + 0.05:
                continue
            anim_yaml_dir.mkdir(parents=True, exist_ok=True)
            compile_animation_blend_to_yaml(blend_path, yaml_out, repo_root)
            compiled.append(blend_path.name)
    return compiled


compile_staged_animations = compile_plugin_animations


def compile_plugin_models(plugin_dir: Path | None = None) -> list[str]:
    """Compile any .blend model/actor files newer than their plugin GLBs."""
    from oasis.forge3d import compile_model_blend_to_glb

    target_dirs = _writable_compile_plugin_dirs(plugin_dir)
    compiled: list[str] = []
    repo_root = OASIS_DIR.parents[1]
    for pdir in target_dirs:
        blends_dir = pdir / "meshes" / "blends"
        if not blends_dir.is_dir():
            continue
        for blend_path in sorted(blends_dir.glob("*.blend")):
            if blend_path.suffix.lower() != ".blend" or not blend_path.is_file():
                continue
            candidates = list((pdir / "records").rglob(f"{blend_path.stem}.yaml"))
            if len(candidates) != 1:
                continue
            yaml_path = candidates[0]
            try:
                doc = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            data = doc.get("data") or {}
            target_glbs: list[Path] = []
            if isinstance(data.get("mesh_path"), str) and data["mesh_path"].strip():
                target_glbs.append(pdir / data["mesh_path"].strip().lstrip("/\\"))
            elif isinstance(data.get("body_meshes"), dict):
                for vp in data["body_meshes"].values():
                    if isinstance(vp, str) and vp.strip():
                        cand_glb = pdir / vp.strip().lstrip("/\\")
                        if cand_glb.is_file() or vp.strip().startswith("meshes/actors/edited/"):
                            target_glbs.append(cand_glb)
            if not target_glbs:
                continue
            blend_mtime = blend_path.stat().st_mtime
            if any((not gp.is_file()) or (blend_mtime > gp.stat().st_mtime + 0.05) for gp in target_glbs):
                compile_model_blend_to_glb(blend_path, repo_root)
                compiled.append(blend_path.name)
    return compiled


compile_staged_models = compile_plugin_models


def compile_world(
    loadorder_path: Path | None = None,
    output_opak: Path | None = None,
    *,
    export_blends: bool = False,
) -> dict[str, Any]:
    eff_default = _effective_loadorder_path()
    loadorder_path = loadorder_path or eff_default
    output_opak = output_opak or OPAK_PATH
    output_opak.parent.mkdir(parents=True, exist_ok=True)
    if export_blends and loadorder_path == eff_default:
        compile_plugin_animations()
        compile_plugin_models()
    return _run_cli_json("forge-pack", ["build", str(loadorder_path), "--out", str(output_opak), "--json"])


compile_world_pack = compile_world


def inspect_form(form_or_editor_id: str, opak_path: Path | None = None) -> dict[str, Any]:
    ensure_world_compiled()
    return _run_cli_json("forge-pack", ["inspect", str(opak_path or OPAK_PATH), form_or_editor_id, "--json"])


def run_headless_simulation(
    cell_id: str = DEFAULT_CELL_ID,
    ticks: int = 120,
    seed: int = 42,
    opak_path: Path | None = None,
) -> dict[str, Any]:
    ensure_world_compiled()
    return _run_cli_json(
        "oasis-sim",
        [
            "run",
            "--opak",
            str(opak_path or OPAK_PATH),
            "--cell",
            cell_id,
            "--ticks",
            str(ticks),
            "--seed",
            str(seed),
            "--json",
        ],
    )


def _latest_plugin_mtime() -> float:
    eff_lo = _effective_loadorder_path()
    latest = eff_lo.stat().st_mtime if eff_lo.is_file() else 0.0
    for pdir in _enabled_plugin_dirs():
        for path in pdir.rglob("*"):
            if path.is_file():
                suf = path.suffix.lower()
                if suf.startswith(".blend") and suf != ".blend":
                    continue
                latest = max(latest, path.stat().st_mtime)
    return latest


def ensure_world_compiled(force: bool = False, *, export_blends: bool = False) -> dict[str, Any] | None:
    if not force and not export_blends and OPAK_PATH.is_file():
        if OPAK_PATH.stat().st_mtime >= _latest_plugin_mtime():
            return None
    report = compile_world(export_blends=export_blends)
    if not report.get("ok"):
        raise RuntimeError(f"forge-pack build failed: {report.get('validation', {}).get('errors')}")
    return report


def _read_opak_payload(opak_path: Path | None = None) -> dict[str, Any]:
    opak_path = opak_path or OPAK_PATH
    ensure_world_compiled()
    raw = opak_path.read_bytes()
    if len(raw) < 44 or raw[:4] != b"OPAK":
        raise RuntimeError(f"Invalid .opak archive: {opak_path}")
    body_len = struct.unpack_from("<I", raw, 40)[0]
    return json.loads(raw[44 : 44 + body_len].decode("utf-8"))


def _resolve_vfs_file(virtual_path: str) -> Path | None:
    cleaned = str(virtual_path or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        raise ValueError("Empty virtual asset path")
    parts = cleaned.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        raise ValueError(f"Invalid virtual asset path: {virtual_path}")
    if parts[0] not in _ASSET_ROOTS:
        raise ValueError(f"Virtual path must start with one of {_ASSET_ROOTS}: {virtual_path}")

    lo = yaml.safe_load(_effective_loadorder_path().read_text(encoding="utf-8")) or {}
    winner: Path | None = None
    for entry in lo.get("plugins", []):
        if not entry.get("enabled"):
            continue
        for layer in _plugin_layers(str(entry["path"])):
            candidate = layer / Path(*parts)
            if candidate.is_file():
                winner = candidate
    return winner


def game_status_dict() -> dict[str, Any]:
    global _GAME_PROC
    with _GAME_LOCK:
        if _GAME_PROC is not None and _GAME_PROC.poll() is None:
            return {"running": True, "pid": _GAME_PROC.pid, "ipc_url": GAME_IPC_URL}
        _GAME_PROC = None
    try:
        r = requests.get(f"{GAME_IPC_URL}/health", timeout=0.25)
        if r.ok:
            return {"running": True, "pid": None, "ipc_url": GAME_IPC_URL}
    except requests.RequestException:
        pass
    return {"running": False, "pid": None, "ipc_url": GAME_IPC_URL}


def stop_game_process() -> dict[str, Any]:
    global _GAME_PROC
    with _GAME_LOCK:
        if _GAME_PROC is not None and _GAME_PROC.poll() is None:
            _GAME_PROC.terminate()
            try:
                _GAME_PROC.wait(timeout=3)
            except subprocess.TimeoutExpired:
                _GAME_PROC.kill()
        _GAME_PROC = None
    return {"running": False, "pid": None}


atexit.register(stop_game_process)


def launch_game_process(cell_id: str = DEFAULT_CELL_ID) -> dict[str, Any]:
    global _GAME_PROC
    ensure_world_compiled(export_blends=True)
    from oasis.slm_sidecar import ensure_slm_sidecar_started_async
    from shell.utils import lifecycle

    slm_boot = ensure_slm_sidecar_started_async()
    with _GAME_LOCK:
        if _GAME_PROC is not None and _GAME_PROC.poll() is None:
            return {"running": True, "pid": _GAME_PROC.pid, "ipc_url": GAME_IPC_URL, "slm": slm_boot}
        exe = resolve_engine_binary("oasis-game")
        sanctuary_url = os.getenv("SANCTUARY_BASE_URL", "http://127.0.0.1:5000")
        OASIS_DATA_DIR.mkdir(parents=True, exist_ok=True)
        SANCTUARY_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = SANCTUARY_LOGS_DIR / "oasis_game.log"
        log_f = log_path.open("wb")
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            # Explicitly pass SW_SHOWNORMAL (1) so lifecycle.py's pythonw Popen wrapper never injects SW_HIDE (0).
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 1
            popen_kwargs["startupinfo"] = si
        try:
            proc = subprocess.Popen(
                [
                    str(exe),
                    "--plugins",
                    str(_effective_loadorder_path().parent),
                    "--opak",
                    str(OPAK_PATH),
                    "--cell",
                    cell_id,
                    "--sanctuary-url",
                    sanctuary_url,
                    "--ipc-port",
                    str(GAME_IPC_PORT),
                ],
                cwd=str(OASIS_DIR.parents[1]),
                stdin=subprocess.DEVNULL,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
        finally:
            log_f.close()
        _GAME_PROC = lifecycle.track(proc)
        time.sleep(0.35)
        if _GAME_PROC.poll() is not None:
            rc = _GAME_PROC.returncode
            _GAME_PROC = None
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:].strip()
            raise RuntimeError(f"oasis-game exited immediately (code {rc}): {tail}")
        return {"running": True, "pid": _GAME_PROC.pid, "ipc_url": GAME_IPC_URL, "slm": slm_boot}


def _glb_morph_names(vpath: str) -> list[str]:
    path = _resolve_vfs_file(vpath)
    if path is None or not path.is_file():
        return []
    raw = path.read_bytes()
    if raw[:4] != b"glTF":
        raise ValueError(f"{vpath} is not a GLB")
    chunk_len = struct.unpack_from("<I", raw, 12)[0]
    gltf = json.loads(raw[20:20 + chunk_len])
    names: list[str] = []
    for mesh in gltf.get("meshes", []):
        for n in (mesh.get("extras") or {}).get("targetNames", []):
            if n not in names:
                names.append(n)
    return names


def _body_morphs_for_records(records: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Slider names per body mesh: the shape keys baked into the actor's GLB."""
    out: dict[str, list[str]] = {}
    for rec in records:
        if rec.get("record_type") != "Actor":
            continue
        meshes = (rec.get("data") or {}).get("body_meshes")
        mesh = meshes.get("body") if isinstance(meshes, dict) else None
        if mesh and mesh not in out:
            out[mesh] = _glb_morph_names(mesh)
    return out


def _clean_body_morphs(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        raise ValueError("body_morphs must be an object of name -> weight")
    return {str(k): max(0.0, min(1.0, float(v))) for k, v in raw.items() if v is not None}


def _repo_relpath(path: Path) -> str:
    repo_root = OASIS_DIR.parents[1]
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def index_record_source_files(loadorder_path: Path | None = None) -> dict[str, dict[str, str]]:
    """Map editor_id -> {'defining_file': ..., 'winning_file': ...} across enabled plugins."""
    lo_path = _effective_loadorder_path(loadorder_path)
    skip_dirs = {"light_placer", "meshes", "animations", "textures", "shaders", "interface", "materials", "scripts", "sound"}
    lo = yaml.safe_load(lo_path.read_text(encoding="utf-8")) or {}
    out: dict[str, dict[str, str]] = {}
    for entry in lo.get("plugins", []):
        if not entry.get("enabled"):
            continue
        for pdir in _plugin_layers(str(entry.get("path") or "")):
            yaml_files = sorted(
            p
            for p in list(pdir.rglob("*.yaml")) + list(pdir.rglob("*.yml"))
            if p.name not in ("plugin.yaml", "elements.yaml")
            and not any(part in skip_dirs for part in p.relative_to(pdir).parts[:-1])
        )
            for ypath in yaml_files:
                try:
                    parsed = yaml.safe_load(ypath.read_text(encoding="utf-8"))
                except Exception:
                    continue
                docs = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
                rel = _repo_relpath(ypath)
                for doc in docs:
                    if not isinstance(doc, dict):
                        continue
                    eid = str(doc.get("editor_id") or "").strip()
                    ovr = str(doc.get("override") or "").strip()
                    if eid:
                        slot = out.setdefault(eid, {"defining_file": rel, "winning_file": rel})
                        slot["winning_file"] = rel
                    elif ovr:
                        slot = out.setdefault(ovr, {"defining_file": rel, "winning_file": rel})
                        slot["winning_file"] = rel
    return out


def _read_plugin_manifest(plugin_dir: Path) -> dict[str, Any]:
    mpath = plugin_dir / "plugin.yaml"
    if mpath.is_file():
        data = yaml.safe_load(mpath.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict):
            return data
    return {}


def _plugin_id_of(plugin_dir: Path) -> str:
    mf = _read_plugin_manifest(plugin_dir)
    return str(mf.get("id") or plugin_dir.stem).strip()


def _primary_plugin_dir(folder_name: str) -> Path | None:
    layers = _plugin_layers(folder_name)
    return layers[0] if layers else None


def get_active_plugin_dir(loadorder_path: Path | None = None) -> Path:
    lo_path = _effective_loadorder_path(loadorder_path)
    lo = yaml.safe_load(lo_path.read_text(encoding="utf-8")) or {}
    plugins = lo.get("plugins") or []
    explicit = str(lo.get("active_plugin") or "").strip()
    if explicit:
        for entry in plugins:
            folder = str(entry.get("path") or "")
            if entry.get("enabled") and folder == explicit and _plugin_layers(folder):
                return _writable_plugin_dir(folder)
        for entry in plugins:
            if not entry.get("enabled"):
                continue
            folder = str(entry.get("path") or "")
            pdir = _primary_plugin_dir(folder)
            if pdir is not None and _plugin_id_of(pdir) == explicit:
                return _writable_plugin_dir(folder)
    enabled = [str(e.get("path") or "") for e in plugins if e.get("enabled") and _plugin_layers(str(e.get("path") or ""))]
    non_masters = [f for f in enabled if not f.endswith(".oesm")]
    if non_masters:
        return _writable_plugin_dir(non_masters[-1])
    if enabled:
        return _writable_plugin_dir(enabled[-1])
    return _writable_plugin_dir("sanctuary.oesp")


def _writable_loadorder_path() -> Path:
    if _is_default_plugins_root():
        USER_PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        return USER_PLUGINS_DIR / "loadorder.yaml"
    return LOADORDER_PATH


def list_loadorder_plugins(compiled_plugins: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], str]:
    lo = yaml.safe_load(_effective_loadorder_path().read_text(encoding="utf-8")) or {}
    active_dir = get_active_plugin_dir()
    active_folder = active_dir.name
    compiled_by_id = {str(p.get("id")): p for p in (compiled_plugins or []) if p.get("id")}
    entries: list[dict[str, Any]] = []
    for idx, entry in enumerate(lo.get("plugins") or []):
        folder = str(entry.get("path") or "").strip()
        if not folder:
            continue
        enabled = bool(entry.get("enabled", True))
        pdir = _primary_plugin_dir(folder) or (PLUGINS_DIR / folder)
        mf = _read_plugin_manifest(pdir)
        pid = str(mf.get("id") or pdir.stem).strip()
        cinfo = compiled_by_id.get(pid) or {}
        entries.append({
            "path": folder,
            "id": pid,
            "kind": str(cinfo.get("kind") or mf.get("kind") or "light"),
            "version": str(cinfo.get("version") or mf.get("version") or "0.1.0"),
            "author": str(cinfo.get("author") or mf.get("author") or ""),
            "description": str(mf.get("description") or ""),
            "masters": list(cinfo.get("masters") or mf.get("masters") or []),
            "enabled": enabled,
            "active": folder == active_folder,
            "load_index": idx,
            "slot_display": cinfo.get("slot_display") if enabled else "OFF",
            "full_slot": cinfo.get("full_slot"),
            "light_slot": cinfo.get("light_slot"),
            "record_count": int(cinfo.get("record_count") or 0),
        })
    return entries, active_folder


def active_override_relpath(editor_id: str, record_type: str = "Item") -> str:
    return _repo_relpath(plugin_record_path(get_active_plugin_dir(), editor_id, record_type))


staging_override_relpath = active_override_relpath


def _inspect_glb_metrics(path: Path) -> dict[str, Any] | None:
    """Return lightweight bounding box and node/mesh/bufferView metrics for a .glb file."""
    if path.suffix.lower() != ".glb" or not path.is_file():
        return None
    try:
        b = path.read_bytes()
        if len(b) < 20 or b[:4] != b"glTF":
            return None
        jlen = struct.unpack("<I", b[12:16])[0]
        j = json.loads(b[20 : 20 + jlen])
        meshes_list = j.get("meshes") or []
        out: dict[str, Any] = {
            "path": _repo_relpath(path),
            "bytes": len(b),
            "nodes": len(j.get("nodes") or []),
            "meshes": len(meshes_list),
            "primitives": sum(len(m.get("primitives") or []) for m in meshes_list),
            "missing_byte_offset_views": sum(1 for bv in (j.get("bufferViews") or []) if "byteOffset" not in bv),
        }
        for acc in j.get("accessors") or []:
            if acc.get("type") == "VEC3" and "min" in acc and "max" in acc:
                mn, mx = acc["min"], acc["max"]
                if len(mn) == 3 and len(mx) == 3:
                    out["min"] = [round(float(x), 4) for x in mn]
                    out["max"] = [round(float(x), 4) for x in mx]
                    out["dimensions_m"] = [round(float(b_) - float(a_), 4) for a_, b_ in zip(mn, mx)]
                    break
        return out
    except (OSError, ValueError, struct.error):
        return None


def inspect_form_detailed(form_or_editor_id: str, opak_path: Path | None = None) -> dict[str, Any]:
    rec = inspect_form(form_or_editor_id, opak_path=opak_path)
    eid = str(rec.get("editor_id") or "")
    rtype = str(rec.get("record_type") or "Item")
    src_map = index_record_source_files()
    src_info = src_map.get(eid, {})
    rec["defining_file"] = src_info.get("defining_file")
    rec["winning_file"] = src_info.get("winning_file")
    rec["active_file"] = active_override_relpath(eid, rtype)
    rec["staging_file"] = rec["active_file"]
    resolved_vfs: dict[str, str] = {}
    data = rec.get("data") or {}
    if isinstance(data.get("mesh_path"), str) and data["mesh_path"]:
        dp = _resolve_vfs_file(data["mesh_path"])
        if dp:
            resolved_vfs[data["mesh_path"]] = _repo_relpath(dp)
            mm = _inspect_glb_metrics(dp)
            if mm is not None:
                rec["mesh_metrics"] = mm
    if isinstance(data.get("clip_path"), str) and data["clip_path"]:
        dp = _resolve_vfs_file(data["clip_path"])
        if dp:
            resolved_vfs[data["clip_path"]] = _repo_relpath(dp)
    for mpath in (data.get("body_meshes") or {}).values() if isinstance(data.get("body_meshes"), dict) else ():
        if isinstance(mpath, str) and mpath:
            dp = _resolve_vfs_file(mpath)
            if dp:
                resolved_vfs[mpath] = _repo_relpath(dp)
    if resolved_vfs:
        rec["resolved_vfs_files"] = resolved_vfs
    return rec


def build_ck_catalog(cell_id: str = DEFAULT_CELL_ID) -> dict[str, Any]:
    from oasis.anim_io import load_skeleton_def, read_animation_form_tracks

    payload = _read_opak_payload()
    src_map = index_record_source_files()
    plugin_entries, active_plugin_folder = list_loadorder_plugins(payload.get("plugins", []))
    active_plugin_id = _plugin_id_of(_primary_plugin_dir(active_plugin_folder) or (PLUGINS_DIR / active_plugin_folder))
    skel_def = load_skeleton_def(_resolve_vfs_file)
    skeletons_by_path: dict[str, Any] = {"meshes/actors/humanoid/skeleton.glb": skel_def}
    records: list[dict[str, Any]] = []
    for r in payload.get("records", []):
        if r.get("deleted"):
            continue
        eid = str(r.get("editor_id") or "")
        rtype = str(r.get("record_type") or "Item")
        src_info = src_map.get(eid, {})
        rec_data = r.get("data") or {}
        if rtype == "Actor" and isinstance(rec_data.get("skeleton_path"), str):
            spath = rec_data["skeleton_path"].strip()
            if spath and spath not in skeletons_by_path:
                try:
                    skeletons_by_path[spath] = load_skeleton_def(_resolve_vfs_file, spath)
                except FileNotFoundError:
                    pass
        if rtype == "Animation" and not rec_data.get("tracks"):
            resolved_tracks = read_animation_form_tracks(r, _resolve_vfs_file, skel_def=skel_def)
            rec_data = {**rec_data, "tracks": resolved_tracks["tracks"]}
        enriched = {
            **r,
            "data": rec_data,
            "defining_file": src_info.get("defining_file"),
            "winning_file": src_info.get("winning_file"),
            "active_file": active_override_relpath(eid, rtype),
            "staging_file": active_override_relpath(eid, rtype),
        }
        records.append(enriched)
    return {
        "ok": True,
        "active_plugin": active_plugin_folder,
        "active_plugin_id": active_plugin_id,
        "plugins": plugin_entries,
        "elements": payload.get("elements", {}).get("elements", []),
        "records": records,
        "light_placer_rules": payload.get("light_placer_rules", []),
        "scripts": payload.get("scripts", []),
        "body_morphs": _body_morphs_for_records(records),
        "skeleton": skel_def,
        "skeletons": skeletons_by_path,
        "vfs_assets": payload.get("vfs_assets", []),
        "game": game_status_dict(),
    }


def _ensure_plugin_in_loadorder(folder_name: str, manifest: dict[str, Any]) -> None:
    pdir = _writable_plugin_dir(folder_name)
    pdir.mkdir(parents=True, exist_ok=True)
    manifest_path = pdir / "plugin.yaml"
    if not manifest_path.is_file():
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    eff_lo = _effective_loadorder_path()
    lo_data = yaml.safe_load(eff_lo.read_text(encoding="utf-8"))
    plugins = lo_data.get("plugins", [])
    if not any(p.get("path") == folder_name for p in plugins):
        plugins.append({"path": folder_name, "enabled": True})
        lo_data["plugins"] = plugins
        _writable_loadorder_path().write_text(yaml.safe_dump(lo_data, sort_keys=False), encoding="utf-8")


def _ensure_active_plugin() -> Path:
    plugin_dir = get_active_plugin_dir()
    plugin_dir.mkdir(parents=True, exist_ok=True)
    mpath = plugin_dir / "plugin.yaml"
    if not mpath.is_file():
        shipped_manifest = PLUGINS_DIR / plugin_dir.name / "plugin.yaml"
        if shipped_manifest.is_file():
            mpath.write_text(shipped_manifest.read_text(encoding="utf-8"), encoding="utf-8")
            return plugin_dir
        kind = "master" if plugin_dir.name.endswith(".oesm") else ("light" if plugin_dir.name.endswith(".oesl") else "adaptive")
        mf = {
            "schema_version": 1,
            "id": plugin_dir.stem,
            "kind": kind,
            "version": "0.1.0",
            "author": "User",
            "masters": ["core", "sanctuary"] if plugin_dir.stem not in ("core", "sanctuary") else (["core"] if plugin_dir.stem == "sanctuary" else []),
            "description": f"Oasis plugin ({plugin_dir.name}).",
        }
        mpath.write_text(yaml.safe_dump(mf, sort_keys=False), encoding="utf-8")
    return plugin_dir


_ensure_staging_plugin = _ensure_active_plugin


def _next_plugin_local_id(plugin_dir: Path) -> int:
    used: set[int] = set()
    scan_dirs = _plugin_layers(plugin_dir.name) or [plugin_dir]
    if plugin_dir not in scan_dirs and plugin_dir.is_dir():
        scan_dirs.append(plugin_dir)
    for sdir in scan_dirs:
      for ypath in list(sdir.rglob("*.yaml")) + list(sdir.rglob("*.yml")):
        if ypath.name in ("plugin.yaml", "elements.yaml"):
            continue
        parsed = yaml.safe_load(ypath.read_text(encoding="utf-8"))
        docs = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
        for doc in docs:
            if isinstance(doc, dict) and doc.get("local_id") is not None:
                try:
                    used.add(int(doc["local_id"]))
                except (TypeError, ValueError):
                    pass
    mf = _read_plugin_manifest(plugin_dir)
    is_pinned_light = str(mf.get("kind") or "").lower() == "light"
    limit = 0x1000 if is_pinned_light else 0x1000000
    for candidate in range(0x001, limit):
        if candidate not in used:
            return candidate
    raise ValueError(f"{plugin_dir.name} local_id space is exhausted")


_next_staging_local_id = _next_plugin_local_id


def _clean_record_data_for_yaml(data: Any, *, is_root: bool = True) -> Any:
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if is_root and k == "kind":
                continue
            if v is None:
                continue
            out[k] = _clean_record_data_for_yaml(v, is_root=False)
        return out
    if isinstance(data, list):
        return [_clean_record_data_for_yaml(item, is_root=False) for item in data]
    return data


def _clean_override_data_for_yaml(
    new_data: Any,
    prev_data: Any = None,
    *,
    is_root: bool = True,
) -> Any:
    """Clean edited Form data for YAML while preserving explicit null overrides on fields that had values."""
    if isinstance(new_data, dict):
        prev_dict = prev_data if isinstance(prev_data, dict) else {}
        out: dict[str, Any] = {}
        for k, v in new_data.items():
            if is_root and k == "kind":
                continue
            prev_v = prev_dict.get(k)
            if v is None:
                if prev_v is not None:
                    out[k] = None
                continue
            out[k] = _clean_override_data_for_yaml(v, prev_v, is_root=False)
        for pk, pv in prev_dict.items():
            if is_root and pk == "kind":
                continue
            if pk not in new_data and pv is not None:
                out[pk] = None
        return out
    if isinstance(new_data, list):
        return [_clean_record_data_for_yaml(item, is_root=False) for item in new_data]
    return new_data


def _rename_scalar(value: Any, old_id: str, new_id: str) -> Any:
    if value == old_id:
        return new_id
    if isinstance(value, list):
        return [_rename_scalar(item, old_id, new_id) for item in value]
    if isinstance(value, dict):
        return {
            (new_id if key == old_id else key): _rename_scalar(item, old_id, new_id)
            for key, item in value.items()
        }
    return value


def _iter_record_yaml_paths() -> list[Path]:
    paths: list[Path] = []
    seen_dirs: set[Path] = set()
    plugin_dirs = list(_enabled_plugin_dirs()) + (sorted(PLUGINS_DIR.iterdir()) if PLUGINS_DIR.is_dir() else [])
    for plugin_dir in plugin_dirs:
        if not plugin_dir.is_dir():
            continue
        resolved = plugin_dir.resolve()
        if resolved in seen_dirs:
            continue
        seen_dirs.add(resolved)
        records_root = plugin_dir / "records"
        scan_root = records_root if records_root.is_dir() else plugin_dir
        for ypath in list(scan_root.rglob("*.yaml")) + list(scan_root.rglob("*.yml")):
            if ypath.name in ("plugin.yaml", "elements.yaml"):
                continue
            paths.append(ypath)
    return paths


def _rename_editor_id_everywhere(old_id: str, new_id: str) -> int:
    """Rewrite every exact-match EditorID reference across all plugin record YAMLs.

    Exact scalar/key equality only — no substring or regex substitution. The defining
    record keeps its plugin slot and local_id, so its computed FormID cannot move.
    """
    rewritten = 0
    for ypath in _iter_record_yaml_paths():
        docs: Any = yaml.safe_load(ypath.read_text(encoding="utf-8"))
        doc_list = docs if isinstance(docs, list) else [docs]
        touched = False
        for doc in doc_list:
            if not isinstance(doc, dict):
                continue
            if doc.get("editor_id") == old_id:
                doc["editor_id"] = new_id
                touched = True
            fields = ("override",)
            for field in fields:
                if doc.get(field) == old_id:
                    doc[field] = new_id
                    touched = True
            if doc.get("data") is not None:
                renamed_data = _rename_scalar(doc["data"], old_id, new_id)
                if renamed_data != doc["data"]:
                    doc["data"] = renamed_data
                    touched = True
        if touched:
            ypath.write_text(yaml.safe_dump(docs, sort_keys=False), encoding="utf-8")
            rewritten += 1
    if rewritten == 0:
        raise ValueError(f"No record YAML references EditorID '{old_id}'; nothing renamed")
    return rewritten


def _safe_file_stem(editor_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in editor_id)


def _normalize_new_editor_id(raw_id: str) -> str:
    cleaned = str(raw_id or "").strip().lower()
    if not cleaned:
        raise ValueError("Missing 'editor_id'")
    if ":" not in cleaned:
        default_ns = _plugin_id_of(get_active_plugin_dir())
        cleaned = f"{default_ns}:{cleaned}"
    ns, local = cleaned.split(":", 1)
    if not ns or not local:
        raise ValueError(f"Invalid editor_id '{raw_id}': must be '<namespace>:<name>'")
    if not all(ch.isalnum() or ch in ("_", "-") for ch in ns) or not all(
        ch.isalnum() or ch in ("_", "-") for ch in local
    ):
        raise ValueError(f"Invalid editor_id '{raw_id}': only letters, digits, '_' and '-' are allowed")
    return f"{ns}:{local}"


def _unlink_plugin_blends(
    plugin_dir: Path,
    editor_id: str,
    *,
    include_animations: bool = True,
    include_models: bool = True,
) -> None:
    stem = _safe_file_stem(editor_id)
    dirs: list[Path] = []
    if include_animations:
        dirs.append(plugin_dir / "animations")
    if include_models:
        dirs.append(plugin_dir / "meshes" / "blends")
    for bdir in dirs:
        if bdir.is_dir():
            for blend_cand in bdir.glob(f"{stem}.blend*"):
                if blend_cand.is_file():
                    blend_cand.unlink()


_unlink_staged_blends = _unlink_plugin_blends


def _revert_plugin_record_files(plugin_dir: Path, editor_id: str) -> None:
    stem = _safe_file_stem(editor_id)
    records_dir = plugin_dir / "records"
    if records_dir.is_dir():
        for cand in list(records_dir.rglob(f"{stem}.yaml")) + list(records_dir.rglob(f"{stem}.yml")):
            if cand.is_file():
                doc = yaml.safe_load(cand.read_text(encoding="utf-8"))
                if isinstance(doc, dict) and doc.get("override") == editor_id:
                    cand.unlink()
    _unlink_plugin_blends(plugin_dir, editor_id)


_revert_staged_record_files = _revert_plugin_record_files


def _run_plugin_tx(mutator_fn, *, target_dir: Path | None = None):
    import shutil

    eff_lo = _effective_loadorder_path()
    orig_lo = eff_lo.read_bytes()
    pdir = target_dir or get_active_plugin_dir()
    had_dir = pdir.exists()
    snapshot: dict[Path, bytes] = {}
    if had_dir:
        for p in pdir.rglob("*"):
            if p.is_file():
                rel = p.relative_to(pdir)
                if rel.parts and (rel.parts[0] == "animations" or rel.parts[:2] == ("meshes", "blends")):
                    continue
                snapshot[rel] = p.read_bytes()

    def _restore() -> None:
        eff_lo.write_bytes(orig_lo)
        if pdir.exists():
            for child in list(pdir.iterdir()):
                if child.name == "animations":
                    continue
                if child.name == "meshes":
                    for sub in list(child.iterdir()):
                        if sub.name == "blends":
                            continue
                        if sub.is_dir():
                            shutil.rmtree(sub)
                        else:
                            sub.unlink()
                    continue
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        if had_dir:
            pdir.mkdir(parents=True, exist_ok=True)
            for rel, raw in snapshot.items():
                dest = pdir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)

    try:
        result = mutator_fn()
        build = compile_world()
        if not build.get("ok"):
            errs = build.get("validation", {}).get("errors") or []
            msg = "; ".join(f"{e.get('code', 'ERR')}: {e.get('message', '')}" for e in errs) or "Unknown validation error"
            _restore()
            raise ValueError(msg)
        return result
    except Exception:
        _restore()
        raise


_run_staging_tx = _run_plugin_tx


def _save_active_cell_ref(body: dict[str, Any]) -> dict[str, Any]:
    from oasis.forge3d import _load_existing_yaml_doc

    cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
    ref_id = str(body.get("ref_id") or "").strip()
    if not ref_id:
        raise ValueError("Missing 'ref_id'")

    payload = _read_opak_payload()
    cell_rec = next((r for r in payload.get("records", []) if r.get("editor_id") == cell_id), None)
    if not cell_rec:
        raise ValueError(f"Cell '{cell_id}' not found")

    plugin_dir = _ensure_active_plugin()
    active_id = _plugin_id_of(plugin_dir)

    safe_cell = _safe_file_stem(cell_id)
    cell_file = plugin_dir / "records" / "cells" / f"{safe_cell}.yaml"
    cell_file.parent.mkdir(parents=True, exist_ok=True)

    existing_refs: list[dict[str, Any]] = list(cell_rec.get("data", {}).get("placed_refs", []))
    updated = False
    for ref in existing_refs:
        if ref.get("ref_id") == ref_id:
            if "position" in body:
                ref["position"] = [float(x) for x in body["position"]]
            if "rotation_deg" in body:
                ref["rotation_deg"] = [float(x) for x in body["rotation_deg"]]
            if "scale" in body:
                ref["scale"] = float(body["scale"])
            if "body_morphs" in body:
                morphs = _clean_body_morphs(body["body_morphs"])
                if morphs:
                    ref["body_morphs"] = morphs
                else:
                    ref.pop("body_morphs", None)
            if "disabled" in body:
                ref["disabled"] = bool(body["disabled"])
            updated = True
            break

    if not updated:
        base_id = str(body.get("base") or "").strip()
        if not base_id:
            raise ValueError("Missing 'base' EditorID for newly placed reference")
        new_ref: dict[str, Any] = {
            "ref_id": ref_id,
            "base": base_id,
            "position": [float(x) for x in body.get("position", [0.0, 0.0, 0.0])],
            "rotation_deg": [float(x) for x in body.get("rotation_deg", [0.0, 0.0, 0.0])],
            "scale": float(body.get("scale", 1.0)),
            "disabled": bool(body.get("disabled", False)),
        }
        if body.get("body_morphs"):
            new_ref["body_morphs"] = _clean_body_morphs(body["body_morphs"])
        existing_refs.append(new_ref)

    if cell_rec.get("defining_plugin") == active_id:
        prev_doc = _load_existing_yaml_doc(cell_file) or {}
        full_cell = _clean_record_data_for_yaml(dict(cell_rec.get("data") or {}))
        full_cell["placed_refs"] = [_clean_record_data_for_yaml(r, is_root=False) for r in existing_refs]
        cell_doc: dict[str, Any] = {
            "record_type": "Cell",
            "local_id": prev_doc.get("local_id") or _next_plugin_local_id(plugin_dir),
            "editor_id": cell_id,
            "data": full_cell,
        }
    else:
        cell_doc = {
            "record_type": "Cell",
            "override": cell_id,
            "data": {"placed_refs": [_clean_record_data_for_yaml(r, is_root=False) for r in existing_refs]},
        }
    cell_file.write_text(yaml.safe_dump(cell_doc, sort_keys=False), encoding="utf-8")
    build = compile_world()
    if not build.get("ok"):
        raise RuntimeError(f"Failed to compile cell edit: {build.get('validation', {}).get('errors')}")
    return build_ck_catalog(cell_id=cell_id)


_save_staging_cell_ref = _save_active_cell_ref


def _mesh_min_y(mesh_path: str) -> float | None:
    if not mesh_path:
        return None
    resolved = _resolve_vfs_file(mesh_path)
    if not resolved:
        return None
    from oasis import forge3d

    info = forge3d.inspect_glb_bytes(resolved.read_bytes())
    bounds = info.get("bounds_min")
    return float(bounds[1]) if isinstance(bounds, list) and len(bounds) >= 2 else None


def _rebase_grounded_refs(editor_id: str, old_min_y: float | None, records: list[dict[str, Any]]) -> int:
    if old_min_y is None or abs(old_min_y) <= 1e-4:
        return 0
    changed = 0
    plugin_dir = _ensure_active_plugin()
    active_id = _plugin_id_of(plugin_dir)
    from oasis.forge3d import _load_existing_yaml_doc

    for record in records:
        if record.get("record_type") != "Cell" or record.get("deleted"):
            continue
        refs = [dict(ref) for ref in ((record.get("data") or {}).get("placed_refs") or [])]
        cell_changed = False
        for ref in refs:
            if ref.get("base") != editor_id:
                continue
            rotation = ref.get("rotation_deg") or [0.0, 0.0, 0.0]
            if abs(float(rotation[0])) > 1e-3 or abs(float(rotation[2])) > 1e-3:
                continue
            position = list(ref.get("position") or [0.0, 0.0, 0.0])
            position[1] = float(position[1]) + old_min_y * float(ref.get("scale") or 1.0)
            ref["position"] = position
            cell_changed = True
            changed += 1
        if not cell_changed:
            continue
        cell_file = (
            plugin_dir
            / "records"
            / "cells"
            / f"{_safe_file_stem(record.get('editor_id'))}.yaml"
        )
        cell_file.parent.mkdir(parents=True, exist_ok=True)
        clean_refs = [_clean_record_data_for_yaml(r, is_root=False) for r in refs]
        if record.get("defining_plugin") == active_id:
            prev_doc = _load_existing_yaml_doc(cell_file) or {}
            full_cell = _clean_record_data_for_yaml(dict(record.get("data") or {}))
            full_cell["placed_refs"] = clean_refs
            cell_doc: dict[str, Any] = {
                "record_type": "Cell",
                "local_id": prev_doc.get("local_id") or _next_plugin_local_id(plugin_dir),
                "editor_id": record.get("editor_id"),
                "data": full_cell,
            }
        else:
            cell_doc = {
                "record_type": "Cell",
                "override": record.get("editor_id"),
                "data": {"placed_refs": clean_refs},
            }
        cell_file.write_text(
            yaml.safe_dump(cell_doc, sort_keys=False),
            encoding="utf-8",
        )
    return changed


def _save_sparse_shader_override(feature: str, enabled: bool, settings: dict[str, Any]) -> dict[str, Any]:
    manifest = {
        "schema_version": 1,
        "id": "user_shader_overrides",
        "kind": "light",
        "version": "0.1.0",
        "author": "User",
        "masters": ["core", "sanctuary"],
        "description": "Live sparse Shaders Dock overrides saved from Oasis Builder.",
    }
    _ensure_plugin_in_loadorder("user_shader_overrides.oesl", manifest)

    safe_name = "".join(ch.lower() for ch in feature if ch.isalnum() or ch in ("_", "-")) or "feature"
    override_doc = {
        "record_type": "Shader",
        "local_id": 0x000100 + (sum(ord(c) for c in safe_name) % 0xE00),
        "editor_id": f"user_shader_overrides:fx_{safe_name}",
        "data": {
            "feature": feature,
            "enabled": bool(enabled),
            "settings": settings,
        },
    }
    target_yaml = PLUGINS_DIR / "user_shader_overrides.oesl" / "records" / "shaders" / f"{safe_name}.yaml"
    target_yaml.parent.mkdir(parents=True, exist_ok=True)
    target_yaml.write_text(yaml.safe_dump(override_doc, sort_keys=False), encoding="utf-8")

    build_report = compile_world()
    return {"ok": bool(build_report.get("ok")), "file": str(target_yaml), "build": build_report}


@oasis_bp.route("/status", methods=["GET"])
def oasis_status():
    try:
        ensure_world_compiled()
        return jsonify({"ok": True, "opak_path": str(OPAK_PATH), "game": game_status_dict()})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/scripts", methods=["GET"])
def oasis_scripts_list():
    try:
        payload = _read_opak_payload()
        return jsonify({"ok": True, "scripts": payload.get("scripts", [])})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/scripts/reload", methods=["POST"])
def oasis_scripts_reload():
    try:
        rep = compile_world_pack()
        if not rep.get("ok"):
            return jsonify({"ok": False, "error": "Script compilation failed", "report": rep}), 400
        payload = _read_opak_payload()
        return jsonify({"ok": True, "scripts": payload.get("scripts", []), "report": rep})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/scripts/save", methods=["POST"])
def oasis_scripts_save():
    try:
        body = request.get_json(silent=True) or {}
        script_id = str(body.get("script_id") or "").strip()
        source = body.get("source")
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        if not script_id or not isinstance(source, str):
            return jsonify({"ok": False, "error": "script_id and source are required"}), 400

        payload = _read_opak_payload()
        match = next(
            (s for s in payload.get("scripts", []) if (s.get("header") or {}).get("id") == script_id),
            None,
        )
        if not match:
            return jsonify({"ok": False, "error": f"Unknown script '{script_id}'"}), 404

        plugin_id = str(match.get("plugin_id") or "").strip()
        rel_path = str(match.get("rel_path") or "").strip()
        loadorder = yaml.safe_load(LOADORDER_PATH.read_text(encoding="utf-8")) or {}
        plugin_dir = None
        for entry in loadorder.get("plugins") or []:
            p = PLUGINS_DIR / str(entry.get("path") or "")
            manifest_path = p / "plugin.yaml"
            if manifest_path.is_file():
                mf = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
                if mf.get("id") == plugin_id:
                    plugin_dir = p.resolve()
                    break
        if plugin_dir is None:
            return jsonify({"ok": False, "error": f"Plugin directory for '{plugin_id}' not found"}), 404

        target = (plugin_dir / rel_path).resolve()
        plugins_root = PLUGINS_DIR.resolve()
        if not target.is_relative_to(plugins_root) or target.suffix.lower() != ".rhai":
            return jsonify({"ok": False, "error": "Invalid script path"}), 400

        prev_text = target.read_text(encoding="utf-8") if target.is_file() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        normalized = source.replace("\r\n", "\n")
        target.write_text(normalized, encoding="utf-8", newline="\n")
        try:
            rep = compile_world()
        except Exception as compile_exc:
            if prev_text is not None:
                target.write_text(prev_text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
            return jsonify({"ok": False, "error": str(compile_exc)}), 400
        if not rep.get("ok"):
            if prev_text is not None:
                target.write_text(prev_text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
            errs = ((rep.get("validation") or {}).get("errors") or [])
            msg = "; ".join(str(e.get("message") or e) for e in errs[:3]) or "Script compilation failed"
            return jsonify({"ok": False, "error": msg, "report": rep}), 400

        return jsonify({"ok": True, "script_id": script_id, **build_ck_catalog(cell_id=cell_id)})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/scripts/create", methods=["POST"])
def oasis_scripts_create():
    try:
        body = request.get_json(silent=True) or {}
        raw_name = str(body.get("name") or "").strip()
        if ":" in raw_name:
            raw_name = raw_name.split(":", 1)[1]
        stem = re.sub(r"[^a-z0-9_]+", "_", raw_name.lower()).strip("_")
        if not stem:
            return jsonify({"ok": False, "error": "Script name must contain [a-z0-9_]"}), 400
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()

        plugin_dir = _ensure_active_plugin()
        active_id = _plugin_id_of(plugin_dir)
        target = (plugin_dir / "scripts" / f"{stem}.rhai").resolve()
        if target.exists():
            return jsonify({"ok": False, "error": f"Script '{active_id}:{stem}' already exists"}), 409

        title = stem.replace("_", " ").title()
        default_source = f"// {title}\nfn on_interact(ctx) {{\n    \n}}\n"
        source = body.get("source")
        text = (source if isinstance(source, str) and source.strip() else default_source).replace("\r\n", "\n")

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        try:
            rep = compile_world()
        except Exception as compile_exc:
            if target.exists():
                target.unlink()
            return jsonify({"ok": False, "error": str(compile_exc)}), 400
        if not rep.get("ok"):
            if target.exists():
                target.unlink()
            errs = (rep.get("validation") or {}).get("errors") or []
            msg = "; ".join(str(e.get("message") or e) for e in errs[:3]) or "Script compilation failed"
            return jsonify({"ok": False, "error": msg, "report": rep}), 400

        return jsonify({"ok": True, "script_id": f"{active_id}:{stem}", **build_ck_catalog(cell_id=cell_id)})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/catalog", methods=["GET"])
def oasis_ck_catalog():
    try:
        cell_id = request.args.get("cell", DEFAULT_CELL_ID)
        return jsonify(build_ck_catalog(cell_id=cell_id))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/vfs/<path:virtual_path>", methods=["GET"])
def oasis_vfs_file(virtual_path: str):
    try:
        disk_path = _resolve_vfs_file(virtual_path)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    if disk_path is None:
        return jsonify({"ok": False, "error": f"VFS asset '{virtual_path}' not found"}), 404
    suffix = disk_path.suffix.lower()
    no_store = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    if suffix == ".glb":
        return Response(disk_path.read_bytes(), status=200, mimetype="model/gltf-binary", headers=no_store)
    if suffix == ".png":
        return Response(disk_path.read_bytes(), status=200, mimetype="image/png", headers=no_store)
    return Response(disk_path.read_text(encoding="utf-8"), status=200, mimetype="text/plain; charset=utf-8", headers=no_store)


_ALLOWED_CREATE_TYPES = {
    "Item",
    "Object",
    "Actor",
    "Monster",
    "Skeleton",
    "Physics",
    "Animation",
    "Light",
    "Prefab",
    "Particle",
    "Substance",
    "Soundscape",
    "Sound",
    "Weather",
    "Grade",
    "Wind",
    "Shader",
    "Cell",
    "Map",
    "Article",
    "Board",
    "Quest",
    "Scene",
}


def _mutate_ck_object(body: dict[str, Any]) -> dict[str, Any]:
    cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
    action = str(body.get("action") or "").strip().lower()
    payload = _read_opak_payload()
    all_records = payload.get("records", [])
    by_id = {r.get("editor_id"): r for r in all_records}

    if action == "create":
        record_type = str(body.get("record_type") or "").strip()
        if record_type not in _ALLOWED_CREATE_TYPES:
            raise ValueError(f"Unsupported record_type '{record_type}'")
        editor_id = _normalize_new_editor_id(body.get("editor_id") or "")
        if editor_id in by_id:
            raise ValueError(f"Editor ID '{editor_id}' already exists; choose a unique Editor ID")
        raw_data = body.get("data")
        if not isinstance(raw_data, dict):
            raise ValueError("'data' must be an object")
        clean_data = _clean_record_data_for_yaml(raw_data)

        def _do_create() -> str:
            plugin_dir = _ensure_active_plugin()
            del_path = plugin_dir / "records" / "deleted" / f"{_safe_file_stem(editor_id)}.yaml"
            if del_path.is_file():
                del_path.unlink()
            local_id = _next_plugin_local_id(plugin_dir)
            obj_path = plugin_record_path(plugin_dir, editor_id, record_type)
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "record_type": record_type,
                "local_id": local_id,
                "editor_id": editor_id,
                "data": clean_data,
            }
            obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            return editor_id

        created_id = _run_plugin_tx(_do_create)
        return {"created_editor_id": created_id, **build_ck_catalog(cell_id=cell_id)}

    if action == "copy":
        source_id = str(body.get("source_editor_id") or "").strip()
        src = by_id.get(source_id)
        if not src or src.get("deleted"):
            raise ValueError(f"Source record '{source_id}' not found")
        if src.get("record_type") == "Cell":
            raise ValueError(f"Cannot copy '{src.get('record_type')}' record from Object Window")

        active_ns = _plugin_id_of(get_active_plugin_dir())
        raw_new = body.get("new_editor_id")
        if raw_new:
            new_editor_id = _normalize_new_editor_id(str(raw_new))
            if new_editor_id in by_id:
                raise ValueError(f"Editor ID '{new_editor_id}' already exists; choose a unique Editor ID")
        else:
            short = source_id.split(":", 1)[-1]
            candidate = _normalize_new_editor_id(f"{active_ns}:{short}_copy")
            suffix = 2
            while candidate in by_id:
                candidate = _normalize_new_editor_id(f"{active_ns}:{short}_copy_{suffix}")
                suffix += 1
            new_editor_id = candidate

        clean_data = _clean_record_data_for_yaml(src.get("data") or {})
        rec_type = src["record_type"]

        def _do_copy() -> str:
            plugin_dir = _ensure_active_plugin()
            local_id = _next_plugin_local_id(plugin_dir)
            obj_path = plugin_record_path(plugin_dir, new_editor_id, rec_type)
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "record_type": rec_type,
                "local_id": local_id,
                "editor_id": new_editor_id,
                "data": clean_data,
            }
            obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            return new_editor_id

        created_id = _run_plugin_tx(_do_copy)
        return {"created_editor_id": created_id, **build_ck_catalog(cell_id=cell_id)}

    if action == "delete":
        editor_id = str(body.get("editor_id") or "").strip()
        target = by_id.get(editor_id)
        if not target or target.get("deleted"):
            raise ValueError(f"Record '{editor_id}' not found")
        if target.get("record_type") == "Cell":
            raise ValueError(f"Cannot delete '{target.get('record_type')}' record from Object Window")
        remove_placed_refs = bool(body.get("remove_placed_refs", True))

        def _do_delete() -> str:
            from oasis.forge3d import _load_existing_yaml_doc

            plugin_dir = _ensure_active_plugin()
            active_id = _plugin_id_of(plugin_dir)
            if remove_placed_refs:
                cells_dir = plugin_dir / "records" / "cells"
                cells_dir.mkdir(parents=True, exist_ok=True)
                for rec in all_records:
                    if rec.get("deleted") or rec.get("record_type") != "Cell":
                        continue
                    refs = list((rec.get("data") or {}).get("placed_refs") or [])
                    filtered = [_clean_record_data_for_yaml(pr, is_root=False) for pr in refs if pr.get("base") != editor_id]
                    if len(filtered) != len(refs):
                        cell_file = cells_dir / f"{_safe_file_stem(rec['editor_id'])}.yaml"
                        if rec.get("defining_plugin") == active_id:
                            prev_doc = _load_existing_yaml_doc(cell_file) or {}
                            full_cell = _clean_record_data_for_yaml(dict(rec.get("data") or {}))
                            full_cell["placed_refs"] = filtered
                            cell_doc: dict[str, Any] = {
                                "record_type": "Cell",
                                "local_id": prev_doc.get("local_id") or _next_plugin_local_id(plugin_dir),
                                "editor_id": rec["editor_id"],
                                "data": full_cell,
                            }
                        else:
                            cell_doc = {
                                "record_type": "Cell",
                                "override": rec["editor_id"],
                                "data": {"placed_refs": filtered},
                            }
                        cell_file.write_text(yaml.safe_dump(cell_doc, sort_keys=False), encoding="utf-8")

            records_dir = plugin_dir / "records"
            if records_dir.is_dir():
                for ypath in list(records_dir.rglob("*.yaml")) + list(records_dir.rglob("*.yml")):
                    parsed = yaml.safe_load(ypath.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict) and (
                        parsed.get("editor_id") == editor_id or parsed.get("override") == editor_id
                    ):
                        ypath.unlink()

            _unlink_plugin_blends(plugin_dir, editor_id)

            if target.get("defining_plugin") != active_id:
                del_dir = plugin_dir / "records" / "deleted"
                del_dir.mkdir(parents=True, exist_ok=True)
                del_path = del_dir / f"{_safe_file_stem(editor_id)}.yaml"
                del_doc = {
                    "record_type": target["record_type"],
                    "override": editor_id,
                    "deleted": True,
                    "data": {},
                }
                del_path.write_text(yaml.safe_dump(del_doc, sort_keys=False), encoding="utf-8")
            return editor_id

        deleted_id = _run_plugin_tx(_do_delete)
        return {"deleted_editor_id": deleted_id, **build_ck_catalog(cell_id=cell_id)}

    if action == "update":
        from oasis.forge3d import _load_existing_yaml_doc

        editor_id = str(body.get("editor_id") or "").strip()
        target = by_id.get(editor_id)
        if not target or target.get("deleted"):
            raise ValueError(f"Record '{editor_id}' not found")
        rec_type = str(target.get("record_type") or "")

        raw_data = body.get("data")
        if isinstance(raw_data, str):
            try:
                raw_data = json.loads(raw_data)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid Form JSON data: {exc}") from exc
        if not isinstance(raw_data, dict):
            raise ValueError("'data' must be a JSON object")

        has_disabled = "disabled" in body and body.get("disabled") is not None
        disabled_val = bool(body["disabled"]) if has_disabled else bool(target.get("disabled", False))

        def _do_update() -> str:
            plugin_dir = _ensure_active_plugin()
            active_id = _plugin_id_of(plugin_dir)
            obj_path = plugin_record_path(plugin_dir, editor_id, rec_type)
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            prev_doc = _load_existing_yaml_doc(obj_path)

            target_data = target.get("data") or {}
            mesh_changed = (
                raw_data.get("mesh_path") != target_data.get("mesh_path")
                or raw_data.get("body_meshes") != target_data.get("body_meshes")
            )
            _unlink_plugin_blends(
                plugin_dir,
                editor_id,
                include_animations=(rec_type == "Animation"),
                include_models=mesh_changed,
            )

            if target.get("defining_plugin") != active_id:
                clean_patch = _clean_override_data_for_yaml(raw_data, target.get("data") or {})
                doc: dict[str, Any] = {
                    "record_type": rec_type,
                    "override": editor_id,
                    "disabled": disabled_val,
                    "data": clean_patch,
                }
            else:
                clean_full = _clean_record_data_for_yaml(raw_data)
                local_id = (prev_doc or {}).get("local_id") or _next_plugin_local_id(plugin_dir)
                doc = {
                    "record_type": rec_type,
                    "local_id": local_id,
                    "editor_id": editor_id,
                    "disabled": disabled_val,
                    "data": clean_full,
                }
            obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            return editor_id

        updated_id = _run_plugin_tx(_do_update)
        return {"updated_editor_id": updated_id, **build_ck_catalog(cell_id=cell_id)}

    if action == "rename":
        old_id = str(body.get("editor_id") or "").strip()
        new_id = _normalize_new_editor_id(body.get("new_editor_id") or "")
        target = by_id.get(old_id)
        if not target or target.get("deleted"):
            raise ValueError(f"Record '{old_id}' not found")
        if new_id == old_id:
            raise ValueError("New Editor ID is identical to the current one")
        if new_id in by_id:
            raise ValueError(f"Editor ID '{new_id}' already exists; choose a unique Editor ID")
        if target.get("record_type") == "Cell":
            raise ValueError(f"Cannot rename '{target.get('record_type')}' record from Object Window")
        active_dir = get_active_plugin_dir()
        active_id = _plugin_id_of(active_dir)
        defining_file = plugin_record_path(active_dir, old_id, str(target.get("record_type") or ""))

        def _do_rename() -> str:
            _rename_editor_id_everywhere(old_id, new_id)
            if target.get("defining_plugin") == active_id and defining_file.is_file():
                new_defining = defining_file.with_name(f"{_safe_file_stem(new_id)}.yaml")
                if new_defining != defining_file:
                    defining_file.rename(new_defining)
            return new_id

        renamed_id = _run_plugin_tx(_do_rename)
        return {"renamed_editor_id": renamed_id, **build_ck_catalog(cell_id=cell_id)}

    if action == "revert":
        editor_id = str(body.get("editor_id") or "").strip()
        if not editor_id:
            raise ValueError("Missing 'editor_id'")

        def _do_revert_any() -> str:
            _revert_plugin_record_files(get_active_plugin_dir(), editor_id)
            return editor_id

        reverted_id = _run_plugin_tx(_do_revert_any)
        return {"reverted_editor_id": reverted_id, **build_ck_catalog(cell_id=cell_id)}

    raise ValueError(f"Unsupported ck/object action '{action}'; expected create, copy, update, revert, or delete")


@oasis_bp.route("/ck/cell_ref", methods=["POST"])
def oasis_ck_cell_ref():
    try:
        body = request.get_json(silent=True) or {}
        return jsonify(_save_staging_cell_ref(body))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/object", methods=["POST"])
def oasis_ck_object():
    try:
        body = request.get_json(silent=True) or {}
        return jsonify(_mutate_ck_object(body))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/status", methods=["GET"])
def oasis_ck_forge3d_status():
    try:
        from oasis.forge3d import get_forge3d_status

        return jsonify(get_forge3d_status())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/import_glb", methods=["POST"])
def oasis_ck_forge3d_import_glb():
    try:
        from oasis.forge3d import (
            _decode_b64,
            apply_forged_assets_to_record,
            extract_glb_textures,
            normalize_rgba_png_bytes,
            prepare_oasis_glb_bytes,
            short_content_hash,
            validate_glb_bytes,
            write_texture_maps_to_staging,
        )

        body = request.get_json(silent=True) or {}
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        payload = _read_opak_payload()
        all_records = payload.get("records", [])

        raw_eid = str(body.get("editor_id") or "").strip()
        existing = next((r for r in all_records if r.get("editor_id") == raw_eid and not r.get("deleted")), None)
        editor_id = raw_eid if existing else _normalize_new_editor_id(raw_eid)

        glb_raw: bytes | None = None
        auto_dims: list[float] | None = None
        maps: dict[str, bytes] = {}
        if body.get("glb_base64"):
            glb_raw = _decode_b64(str(body.get("glb_base64") or ""))
            _nv, auto_dims = validate_glb_bytes(glb_raw)
            maps.update(extract_glb_textures(glb_raw))

        maps_dict = body.get("maps") if isinstance(body.get("maps"), dict) else {}
        for dict_key, b64_key, suffix in (
            ("diffuse", "diffuse_png_base64", "d"),
            ("normal", "normal_png_base64", "n"),
            ("pbr", "pbr_png_base64", "pbr"),
            ("emissive", "emissive_png_base64", "e"),
        ):
            raw_b64 = maps_dict.get(dict_key) or body.get(b64_key)
            if raw_b64:
                maps[suffix] = normalize_rgba_png_bytes(_decode_b64(str(raw_b64)), suffix)

        if glb_raw is None and (not existing or not maps):
            raise ValueError("Provide a .glb mesh or at least one PNG texture map for an existing object")

        if glb_raw is not None:
            glb_raw, _, auto_dims, _ = prepare_oasis_glb_bytes(
                glb_raw,
                ground_y=bool(body.get("ground_y", True)),
            )
        dims_raw = body.get("dimensions_m")
        ex_dims = (existing.get("data") or {}).get("dimensions_m") if existing else None
        dims = (
            [float(x) for x in dims_raw[:3]]
            if isinstance(dims_raw, list) and len(dims_raw) >= 3
            else (ex_dims if existing and glb_raw is None else auto_dims)
        )
        item_class = str(body.get("item_class") or body.get("category") or "Furniture").strip()
        primary_el = str(body.get("primary_element") or "AlSi").strip()
        mass_mg = int(body.get("mass_mg") or 2500000)
        slug = _safe_file_stem(editor_id.split(":", 1)[-1])
        old_min_y = (
            _mesh_min_y(str((existing.get("data") or {}).get("mesh_path") or ""))
            if existing and bool(body.get("ground_y", True))
            else None
        )

        def _do_import() -> str:
            plugin_dir = _ensure_active_plugin()
            mesh_vpath: str | None = None
            if glb_raw is not None:
                existing_mesh = str(((existing or {}).get("data") or {}).get("mesh_path") or "").replace(chr(92), "/").lstrip("/")
                mesh_vpath = existing_mesh or f"meshes/{slug}.glb"
                mesh_disk = plugin_dir / Path(*mesh_vpath.split("/"))
                mesh_disk.parent.mkdir(parents=True, exist_ok=True)
                mesh_disk.write_bytes(glb_raw)

            vpaths = write_texture_maps_to_staging(plugin_dir, slug, maps)

            apply_forged_assets_to_record(
                editor_id=editor_id,
                item_class=item_class,
                primary_element=primary_el,
                mass_mg=mass_mg,
                dimensions_m=dims,
                mesh_vpath=mesh_vpath,
                diffuse_vpath=vpaths["d"],
                normal_vpath=vpaths["n"],
                pbr_vpath=vpaths["pbr"],
                emissive_vpath=vpaths["e"],
                existing_records=all_records,
                ensure_staging_fn=_ensure_active_plugin,
                next_local_id_fn=_next_plugin_local_id,
                safe_stem_fn=_safe_file_stem,
            )
            _rebase_grounded_refs(editor_id, old_min_y, all_records)
            return editor_id

        created_id = _run_plugin_tx(_do_import)
        return jsonify({"editor_id": created_id, "created_editor_id": created_id, **build_ck_catalog(cell_id=cell_id)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/bake_pbr", methods=["POST"])
def oasis_ck_forge3d_bake_pbr():
    """Headless Cycles PBR atlas bake for an existing Form's mesh (or staged .blend/.glb)."""
    try:
        import tempfile
        from oasis.forge3d import (
            _slug,
            apply_forged_assets_to_record,
            bake_pbr_maps_headless,
            prepare_oasis_glb_bytes,
            short_content_hash,
            write_texture_maps_to_staging,
        )
        from shell.paths import ROOT_DIR

        body = request.get_json(silent=True) or {}
        editor_id = str(body.get("editor_id") or "").strip()
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        if not editor_id:
            raise ValueError("editor_id is required")

        payload = _read_opak_payload()
        all_records = payload.get("records", [])
        existing = next((r for r in all_records if r.get("editor_id") == editor_id and not r.get("deleted")), None)
        if not existing:
            raise ValueError(f"Record '{editor_id}' not found")

        resolution = int(body.get("resolution") or 1024)
        ao_distance = float(body.get("ao_distance") or 0.45)
        samples = int(body.get("samples") or 32)
        repack_uvs = bool(body.get("repack_uvs", False))
        old_min_y = (
            _mesh_min_y(str((existing.get("data") or {}).get("mesh_path") or ""))
            if bool(body.get("ground_y", True))
            else None
        )

        src_path_raw = str(body.get("input_path") or "").strip()
        if src_path_raw:
            cand = Path(src_path_raw).expanduser()
            src_path = cand.resolve() if cand.is_absolute() else (ROOT_DIR / cand).resolve()
        else:
            mesh_rel = str((existing.get("data") or {}).get("mesh_path") or "").replace("\\", "/").lstrip("/")
            if not mesh_rel:
                raise ValueError(f"Record '{editor_id}' has no mesh_path to bake")
            src_path = _resolve_vfs_file(mesh_rel) or (PLUGINS_DIR / "core.oesm" / mesh_rel)
        if not src_path.is_file():
            raise ValueError(f"Mesh/blend source not found: {src_path}")

        slug = _slug(editor_id)
        with tempfile.TemporaryDirectory(prefix="oasis_bake_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            out_glb = tmp_root / f"{slug}_baked.glb"
            bake_info = bake_pbr_maps_headless(
                input_path=src_path,
                out_dir=tmp_root,
                slug=slug,
                resolution=resolution,
                ao_distance=ao_distance,
                samples=samples,
                repack_uvs=repack_uvs,
                export_glb_path=out_glb,
            )
            maps = {
                "d": Path(bake_info["diffuse_path"]).read_bytes(),
                "n": Path(bake_info["normal_path"]).read_bytes(),
                "pbr": Path(bake_info["pbr_path"]).read_bytes(),
            }
            baked_glb_bytes, _vc, dims, _parts = prepare_oasis_glb_bytes(
                out_glb.read_bytes(), ground_y=bool(body.get("ground_y", True))
            )

        def _do_stage_bake() -> dict[str, Any]:
            plugin_dir = _ensure_active_plugin()
            mesh_vpath: str | None = None
            if bake_info.get("uvs_generated") or repack_uvs or src_path_raw:
                existing_mesh = str((existing.get("data") or {}).get("mesh_path") or "").replace(chr(92), "/").lstrip("/")
                mesh_vpath = existing_mesh or f"meshes/{slug}.glb"
                mp = plugin_dir / Path(*mesh_vpath.split("/"))
                mp.parent.mkdir(parents=True, exist_ok=True)
                mp.write_bytes(baked_glb_bytes)
            vpaths = write_texture_maps_to_staging(plugin_dir, slug, maps)
            apply_forged_assets_to_record(
                editor_id=editor_id,
                item_class=str((existing.get("data") or {}).get("item_class") or "Furniture"),
                primary_element="AlSi",
                mass_mg=2500000,
                dimensions_m=dims if mesh_vpath else None,
                mesh_vpath=mesh_vpath,
                diffuse_vpath=vpaths["d"],
                normal_vpath=vpaths["n"],
                pbr_vpath=vpaths["pbr"],
                existing_records=all_records,
                ensure_staging_fn=_ensure_active_plugin,
                next_local_id_fn=_next_plugin_local_id,
                safe_stem_fn=_safe_file_stem,
            )
            if mesh_vpath:
                _rebase_grounded_refs(editor_id, old_min_y, all_records)
            return {"mesh_vpath": mesh_vpath, "texture_vpaths": {k: v for k, v in vpaths.items() if v}}

        staged = _run_plugin_tx(_do_stage_bake)
        return jsonify({
            "ok": True,
            "editor_id": editor_id,
            "backend": bake_info.get("backend"),
            "resolution": bake_info.get("resolution"),
            "uvs_generated": bake_info.get("uvs_generated"),
            **staged,
            **build_ck_catalog(cell_id=cell_id),
        })
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/import_cell_glb", methods=["POST"])
def oasis_ck_forge3d_import_cell_glb():
    try:
        from oasis.forge3d import _decode_b64, import_cell_glb

        if request.content_type and "multipart/form-data" in request.content_type:
            raw_eid = str(request.form.get("cell_editor_id") or request.form.get("editor_id") or "").strip()
            display_name = str(request.form.get("display_name") or "").strip()
            interior = str(request.form.get("interior") or "true").strip().lower() not in ("false", "0", "no")
            primary_el = str(request.form.get("primary_element") or "AlSi").strip() or "AlSi"
            upload = request.files.get("file") or request.files.get("glb")
            if upload is None:
                raise ValueError("Missing multipart 'file' (.glb)")
            glb_raw = upload.read()
            water_pool = None
        else:
            body = request.get_json(silent=True) or {}
            raw_eid = str(body.get("cell_editor_id") or body.get("editor_id") or "").strip()
            display_name = str(body.get("display_name") or "").strip()
            interior = bool(body.get("interior", True))
            primary_el = str(body.get("primary_element") or "AlSi").strip() or "AlSi"
            water_pool = body.get("water_pool") if isinstance(body.get("water_pool"), dict) else None
            if body.get("glb_base64"):
                glb_raw = _decode_b64(str(body.get("glb_base64") or ""))
            elif body.get("glb_path"):
                from shell.paths import ROOT_DIR

                cand = Path(str(body["glb_path"])).expanduser()
                p = cand.resolve() if cand.is_absolute() else (ROOT_DIR / cand).resolve()
                if not p.is_file():
                    raise ValueError(f"GLB file not found: {p}")
                glb_raw = p.read_bytes()
            else:
                raise ValueError("Provide 'glb_base64', 'glb_path', or multipart 'file'")

        payload = _read_opak_payload()
        all_records = payload.get("records", [])
        existing = next((r for r in all_records if r.get("editor_id") == raw_eid and not r.get("deleted")), None)
        cell_editor_id = raw_eid if existing else _normalize_new_editor_id(raw_eid or "cell_custom")

        def _do_cell_import() -> dict[str, Any]:
            return import_cell_glb(
                cell_editor_id=cell_editor_id,
                display_name=display_name or cell_editor_id.split(":", 1)[-1],
                interior=interior,
                glb_bytes=glb_raw,
                existing_records=all_records,
                ensure_staging_fn=_ensure_active_plugin,
                next_local_id_fn=_next_plugin_local_id,
                safe_stem_fn=_safe_file_stem,
                primary_element=primary_el,
                water_pool=water_pool,
            )

        res = _run_plugin_tx(_do_cell_import)
        return jsonify({"ok": True, **res, **build_ck_catalog(cell_id=res["cell_editor_id"])})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/modeling/status", methods=["GET"])
def oasis_modeling_status():
    try:
        from oasis.modeling_bridge import probe_modeling_services

        return jsonify(probe_modeling_services())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/modeling/start", methods=["POST"])
def oasis_modeling_start():
    try:
        from oasis.modeling_bridge import start_service

        body = request.get_json(silent=True) or {}
        service = str(body.get("service") or "").strip()
        if not service:
            raise ValueError("Missing 'service'")
        with_blender = bool(body.get("with_blender", False))
        headless = bool(body.get("headless", False))
        return jsonify(start_service(service, with_blender=with_blender, headless=headless))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except FileNotFoundError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/modeling/stop", methods=["POST"])
def oasis_modeling_stop():
    try:
        from oasis.modeling_bridge import stop_service

        body = request.get_json(silent=True) or {}
        service = str(body.get("service") or "").strip()
        if not service:
            raise ValueError("Missing 'service'")
        return jsonify(stop_service(service))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/update_light", methods=["POST"])
def oasis_ck_forge3d_update_light():
    try:
        from oasis.forge3d import _load_existing_yaml_doc

        body = request.get_json(silent=True) or {}
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        editor_id = str(body.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400

        payload = _read_opak_payload()
        rec = next((r for r in payload.get("records", []) if r.get("editor_id") == editor_id and not r.get("deleted")), None)
        if not rec or rec.get("record_type") != "Light":
            return jsonify({"ok": False, "error": f"Light record '{editor_id}' not found"}), 404

        def _do_update() -> str:
            plugin_dir = _ensure_active_plugin()
            active_id = _plugin_id_of(plugin_dir)
            obj_path = plugin_record_path(plugin_dir, editor_id, "Light")
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            prev_doc = _load_existing_yaml_doc(obj_path)
            prev_data = dict(prev_doc.get("data") or {}) if prev_doc else {}

            if isinstance(body.get("emit_offset"), list) and len(body["emit_offset"]) >= 3:
                prev_data["emit_offset"] = [round(float(v), 4) for v in body["emit_offset"][:3]]
            if "heat_temp_k" in body:
                ht = body["heat_temp_k"]
                prev_data["heat_temp_k"] = None if ht is None or float(ht) <= 0.0 else float(ht)
            if body.get("lumen_fade") is not None:
                prev_data["lumen_fade"] = max(0.0, float(body["lumen_fade"]))
            if body.get("radius_m") is not None:
                prev_data["radius_m"] = max(0.2, float(body["radius_m"]))
            if isinstance(body.get("color_rgb"), list) and len(body["color_rgb"]) >= 3:
                prev_data["color_rgb"] = [max(0, min(255, int(c))) for c in body["color_rgb"][:3]]

            if rec.get("defining_plugin") != active_id:
                doc = {"record_type": "Light", "override": editor_id, "data": prev_data}
            else:
                full_data = dict(rec.get("data") or {})
                full_data.pop("kind", None)
                full_data.update(prev_data)
                local_id = (prev_doc or {}).get("local_id") or _next_plugin_local_id(plugin_dir)
                doc = {
                    "record_type": "Light",
                    "local_id": local_id,
                    "editor_id": editor_id,
                    "data": _clean_record_data_for_yaml(full_data),
                }
            obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            return editor_id

        updated_id = _run_plugin_tx(_do_update)
        return jsonify({"ok": True, "editor_id": updated_id, **build_ck_catalog(cell_id=cell_id)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/revert", methods=["POST"])
def oasis_ck_forge3d_revert():
    try:
        body = request.get_json(silent=True) or {}
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        editor_id = str(body.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400

        def _do_revert() -> str:
            _revert_plugin_record_files(get_active_plugin_dir(), editor_id)
            return editor_id

        reverted_id = _run_plugin_tx(_do_revert)
        return jsonify({"ok": True, "editor_id": reverted_id, **build_ck_catalog(cell_id=cell_id)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/open_dcc", methods=["POST"])
def oasis_ck_forge3d_open_dcc():
    try:
        import shutil
        from oasis.forge3d import (
            detect_dcc_executable,
            launch_dcc_for_actor_assembly,
            launch_dcc_for_animation,
            launch_dcc_for_base_body,
            launch_dcc_for_clothing,
            launch_dcc_for_model,
            staged_animation_blend_path,
            staged_model_blend_path,
        )

        dcc_exe = detect_dcc_executable()
        if not dcc_exe:
            return jsonify({
                "ok": False,
                "error": (
                    "No Mixar or Blender executable found. Install Blender or Mixar-AI/mixar-app, "
                    "or set OASIS_DCC_EXE to its executable path."
                ),
            }), 409

        body = request.get_json(silent=True) or {}
        editor_id = str(body.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400

        payload = _read_opak_payload()
        rec = next((r for r in payload.get("records", []) if r.get("editor_id") == editor_id and not r.get("deleted")), None)
        if not rec:
            return jsonify({"ok": False, "error": f"Record '{editor_id}' not found"}), 404

        if rec.get("record_type") == "Actor":
            actor_data = dict(rec.get("data") or {})
            mesh_paths = actor_data.get("body_meshes")
            if not isinstance(mesh_paths, dict) or not mesh_paths:
                return jsonify({"ok": False, "error": f"Actor '{editor_id}' has no body_meshes"}), 400
            skeleton_vpath = actor_data.get("skeleton_path")
            skeleton_file = _resolve_vfs_file(skeleton_vpath) if isinstance(skeleton_vpath, str) else None
            if skeleton_file is None or not skeleton_file.is_file():
                return jsonify({"ok": False, "error": f"Actor skeleton '{skeleton_vpath}' not found in VFS"}), 404
            from oasis.anim_io import load_skeleton_def

            skeleton_data = load_skeleton_def(lambda _vp: skeleton_file)
            bones = skeleton_data.get("bones")
            if not isinstance(bones, list) or not bones:
                return jsonify({"ok": False, "error": f"Actor skeleton '{skeleton_vpath}' has no bones"}), 400

            safe_id = _safe_file_stem(editor_id.split(":", 1)[-1])
            if body.get("slot") == "body" or body.get("mode") == "base_body":
                body_vpath = mesh_paths.get("body")
                if not isinstance(body_vpath, str) or not body_vpath:
                    return jsonify({"ok": False, "error": f"Actor '{editor_id}' has no 'body' mesh"}), 400
                src_body = _resolve_vfs_file(body_vpath)
                if src_body is None or not src_body.is_file():
                    return jsonify({"ok": False, "error": f"Actor body mesh '{body_vpath}' not found in VFS"}), 404
                clean_body_vp = body_vpath.replace(chr(92), "/").lstrip("/")

                def _do_stage_base_body() -> tuple[Path, Path]:
                    pdir = _ensure_active_plugin()
                    dest = pdir / clean_body_vp
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if src_body.resolve() != dest.resolve():
                        shutil.copy2(src_body, dest)
                    return pdir, dest

                plugin_dir, target_body = _run_plugin_tx(_do_stage_base_body)
                blend_path = staged_model_blend_path(f"{editor_id}_base_body", plugin_dir)
                res = launch_dcc_for_base_body(
                    target_body,
                    clean_body_vp,
                    OASIS_DIR.parents[1],
                    bones=bones,
                    blend_path=blend_path,
                    editor_id=editor_id,
                )
                if res.get("created_blend") and target_body.is_file():
                    os.utime(target_body, None)
                ensure_world_compiled(force=bool(res.get("created_blend")))
                return jsonify({**res, "catalog": build_ck_catalog(cell_id=str(body.get("cell_id") or DEFAULT_CELL_ID))})

            src_parts: dict[str, Path] = {}
            staged_slot_vpaths: dict[str, str] = {}
            for part, mesh_vpath in mesh_paths.items():
                if not isinstance(part, str) or not isinstance(mesh_vpath, str) or not mesh_vpath:
                    return jsonify({"ok": False, "error": f"Actor '{editor_id}' has an invalid body_meshes entry"}), 400
                src_disk = _resolve_vfs_file(mesh_vpath)
                if src_disk is None or not src_disk.is_file():
                    return jsonify({"ok": False, "error": f"Actor mesh '{mesh_vpath}' not found in VFS"}), 404
                src_parts[part] = src_disk
                clean_vp = mesh_vpath.replace(chr(92), "/").lstrip("/")
                staged_slot_vpaths[part] = clean_vp or f"meshes/actors/{safe_id}_{part}.glb"

            def _do_stage_actor() -> tuple[Path, dict[str, Path]]:
                pdir = _ensure_active_plugin()
                active_id = _plugin_id_of(pdir)
                staged_parts: dict[str, Path] = {}
                needs_yaml = rec.get("defining_plugin") != active_id
                for part, s_vp in staged_slot_vpaths.items():
                    dest = pdir / s_vp
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if src_parts[part].resolve() != dest.resolve():
                        shutil.copy2(src_parts[part], dest)
                        needs_yaml = True
                    staged_parts[part] = dest
                if needs_yaml:
                    from oasis.forge3d import _load_existing_yaml_doc

                    actor_file = plugin_record_path(pdir, editor_id, "Actor")
                    actor_file.parent.mkdir(parents=True, exist_ok=True)
                    prev_doc = _load_existing_yaml_doc(actor_file) or {}
                    actor_data["body_meshes"] = dict(staged_slot_vpaths)
                    if rec.get("defining_plugin") == active_id:
                        actor_doc = {
                            "record_type": "Actor",
                            "local_id": prev_doc.get("local_id") or _next_plugin_local_id(pdir),
                            "editor_id": editor_id,
                            "data": _clean_record_data_for_yaml(actor_data),
                        }
                    else:
                        actor_doc = {
                            "record_type": "Actor",
                            "override": editor_id,
                            "data": {"body_meshes": dict(staged_slot_vpaths)},
                        }
                    actor_file.write_text(yaml.safe_dump(actor_doc, sort_keys=False), encoding="utf-8")
                return pdir, staged_parts

            plugin_dir, mesh_parts = _run_plugin_tx(_do_stage_actor)
            blend_path = staged_model_blend_path(editor_id, plugin_dir)
            res = launch_dcc_for_actor_assembly(
                mesh_parts,
                blend_path,
                bones,
                editor_id=editor_id,
                slot_vpaths=staged_slot_vpaths,
            )
            if res.get("created_blend"):
                for p in mesh_parts.values():
                    if p.is_file():
                        os.utime(p, None)
            ensure_world_compiled(force=bool(res.get("created_blend")))
            return jsonify({**res, "catalog": build_ck_catalog(cell_id=str(body.get("cell_id") or DEFAULT_CELL_ID))})

        if rec.get("record_type") == "Animation":
            rdata = rec.get("data") or {}
            clip_name = str(rdata.get("clip_name") or editor_id.split(":", 1)[-1].removeprefix("anim_"))
            clip_vpath = str(rdata.get("clip_path") or f"animations/{clip_name}.glb").replace(chr(92), "/").lstrip("/")
            src_anim = _resolve_vfs_file(clip_vpath)
            if src_anim is None or not src_anim.is_file():
                return jsonify({"ok": False, "error": f"Animation '{clip_vpath}' not found in VFS"}), 404
            plugin_dir = _ensure_active_plugin()
            target_anim = plugin_dir / Path(*clip_vpath.split("/"))
            if not target_anim.is_file():
                target_anim.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_anim, target_anim)
            res = launch_dcc_for_animation(editor_id, clip_name, OASIS_DIR.parents[1], target_anim)
            return jsonify({**res, "catalog": build_ck_catalog(cell_id=str(body.get("cell_id") or DEFAULT_CELL_ID))})

        rdata = dict(rec.get("data") or {})
        item_class = str(rdata.get("item_class") or "")
        if item_class == "Armor" and body.get("mesh_kind") != "ground":
            worn_vpath = rdata.get("worn_mesh_path")
            if not worn_vpath and editor_id == "sanctuary:item_silk_sanctuary_wrap":
                worn_vpath = "meshes/armor/silk_sanctuary_wrap.glb"
            if isinstance(worn_vpath, str) and worn_vpath:
                worn_disk = _resolve_vfs_file(worn_vpath)
                if worn_disk is not None and worn_disk.is_file():
                    from oasis.anim_io import load_skeleton_def

                    skeleton_data = load_skeleton_def(_resolve_vfs_file)
                    bones = skeleton_data.get("bones") or []
                    staged_worn_vp = worn_vpath.replace("\\", "/").lstrip("/")
                    plugin_dir = _ensure_active_plugin()
                    try:
                        in_active = worn_disk.resolve().is_relative_to(plugin_dir.resolve())
                    except ValueError:
                        in_active = False
                    if not in_active:
                        def _do_stage_worn() -> Path:
                            pdir = _ensure_active_plugin()
                            dest = pdir / Path(*staged_worn_vp.split("/"))
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(worn_disk, dest)
                            return dest

                        target_worn = _run_plugin_tx(_do_stage_worn)
                    else:
                        target_worn = worn_disk
                    ref_body_vp = (
                        "meshes/actors/humanoid/female_body.glb"
                        if str(body.get("sex") or "").lower() == "female"
                        else "meshes/actors/humanoid/male_body.glb"
                    )
                    ref_body_disk = _resolve_vfs_file(ref_body_vp)
                    blend_path = staged_model_blend_path(f"{editor_id}_clothing", plugin_dir)
                    res = launch_dcc_for_clothing(
                        editor_id,
                        target_worn,
                        staged_worn_vp,
                        OASIS_DIR.parents[1],
                        body_glb_path=ref_body_disk,
                        bones=bones,
                        blend_path=blend_path,
                    )
                    if res.get("created_blend") and target_worn.is_file():
                        os.utime(target_worn, None)
                    ensure_world_compiled(force=bool(res.get("created_blend")))
                    return jsonify({**res, "catalog": build_ck_catalog(cell_id=str(body.get("cell_id") or DEFAULT_CELL_ID))})

        mesh_vpath = rdata.get("mesh_path")
        if not mesh_vpath:
            return jsonify({"ok": False, "error": f"Record '{editor_id}' has no mesh_path"}), 400
        src_disk = _resolve_vfs_file(mesh_vpath)
        if src_disk is None or not src_disk.is_file():
            return jsonify({"ok": False, "error": f"Mesh '{mesh_vpath}' not found in VFS"}), 404

        slug = _safe_file_stem(editor_id.split(":", 1)[-1])
        staged_vpath = str(mesh_vpath).replace("\\", "/").lstrip("/")
        plugin_dir = _ensure_active_plugin()
        active_id = _plugin_id_of(plugin_dir)
        try:
            in_active = src_disk.resolve().is_relative_to(plugin_dir.resolve())
        except ValueError:
            in_active = False

        if not in_active:
            def _do_stage_mesh() -> Path:
                pdir = _ensure_active_plugin()
                dest = pdir / Path(*staged_vpath.split("/"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_disk, dest)
                return dest

            target_disk = _run_plugin_tx(_do_stage_mesh)
        else:
            target_disk = src_disk

        res = launch_dcc_for_model(editor_id, target_disk, staged_vpath, OASIS_DIR.parents[1])
        if res.get("created_blend") and target_disk.is_file():
            os.utime(target_disk, None)
        ensure_world_compiled(force=bool(res.get("created_blend")))
        return jsonify({**res, "catalog": build_ck_catalog(cell_id=str(body.get("cell_id") or DEFAULT_CELL_ID))})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/forge3d/import_actor_slot", methods=["POST"])
def oasis_ck_forge3d_import_actor_slot():
    try:
        max_upload_bytes = 64 * 1024 * 1024
        if request.content_length and request.content_length > max_upload_bytes:
            return jsonify({"ok": False, "error": "Actor mesh upload exceeds 64 MiB"}), 413
        editor_id = str(request.form.get("editor_id") or "").strip()
        slot = str(request.form.get("slot") or "").strip()
        if not editor_id or not slot:
            raise ValueError("Missing 'editor_id' or 'slot'")
        if (
            not slot.isascii()
            or not slot[0].isalpha()
            or not slot.replace("_", "").isalnum()
        ):
            raise ValueError("Invalid Actor mesh slot; use ASCII letters, digits, and underscores")
        upload = request.files.get("file")
        if upload is None:
            raise ValueError("Missing GLB file")
        raw = upload.stream.read(max_upload_bytes + 1)
        if len(raw) > max_upload_bytes:
            return jsonify({"ok": False, "error": "Actor mesh upload exceeds 64 MiB"}), 413

        from oasis.forge3d import short_content_hash, validate_glb_bytes

        validate_glb_bytes(raw)
        payload = _read_opak_payload()
        rec = next(
            (
                record
                for record in payload.get("records", [])
                if record.get("editor_id") == editor_id
                and record.get("record_type") == "Actor"
                and not record.get("deleted")
            ),
            None,
        )
        if rec is None:
            return jsonify({"ok": False, "error": f"Actor '{editor_id}' not found"}), 404

        safe_id = _safe_file_stem(editor_id.split(":", 1)[-1])
        existing_slot_vp = str((rec.get("data") or {}).get("body_meshes", {}).get(slot) or "").replace(chr(92), "/").lstrip("/")
        staged_vpath = existing_slot_vp or f"meshes/actors/{safe_id}_{slot}.glb"
        actor_data = dict(rec.get("data") or {})
        existing_meshes = actor_data.get("body_meshes")
        if not isinstance(existing_meshes, dict):
            raise ValueError(f"Actor '{editor_id}' has invalid body_meshes data")
        body_meshes = dict(existing_meshes)
        body_meshes[slot] = staged_vpath
        actor_data["body_meshes"] = body_meshes

        def _do_import() -> None:
            from oasis.forge3d import _load_existing_yaml_doc

            plugin_dir = _ensure_active_plugin()
            active_id = _plugin_id_of(plugin_dir)
            _unlink_plugin_blends(plugin_dir, editor_id, include_animations=False, include_models=True)
            mesh_file = plugin_dir / staged_vpath
            mesh_file.parent.mkdir(parents=True, exist_ok=True)
            mesh_file.write_bytes(raw)
            actor_file = plugin_record_path(plugin_dir, editor_id, "Actor")
            actor_file.parent.mkdir(parents=True, exist_ok=True)
            if rec.get("defining_plugin") == active_id:
                prev_doc = _load_existing_yaml_doc(actor_file) or {}
                actor_doc: dict[str, Any] = {
                    "record_type": "Actor",
                    "local_id": prev_doc.get("local_id") or _next_plugin_local_id(plugin_dir),
                    "editor_id": editor_id,
                    "data": _clean_record_data_for_yaml(actor_data),
                }
            else:
                actor_doc = {
                    "record_type": "Actor",
                    "override": editor_id,
                    "data": {"body_meshes": body_meshes},
                }
            actor_file.write_text(yaml.safe_dump(actor_doc, sort_keys=False), encoding="utf-8")

        _run_plugin_tx(_do_import)
        catalog = build_ck_catalog(cell_id=str(request.form.get("cell_id") or DEFAULT_CELL_ID))
        return jsonify({**catalog, "ok": True, "slot": slot, "mesh_path": staged_vpath})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


def _write_animation_override_or_record(
    rec: dict[str, Any],
    *,
    clip_name: str,
    category: str,
    duration_s: float,
    looping: bool,
    full_body: bool,
    preview_weapon: str | None,
    tracks: dict[str, list[dict[str, Any]]],
) -> str:
    from oasis.anim_io import export_rigged_animation_glb_bytes
    from oasis.forge3d import _load_existing_yaml_doc

    editor_id = str(rec["editor_id"])
    plugin_dir = _ensure_active_plugin()
    active_id = _plugin_id_of(plugin_dir)
    obj_path = plugin_record_path(plugin_dir, editor_id, "Animation")
    obj_path.parent.mkdir(parents=True, exist_ok=True)
    prev_doc = _load_existing_yaml_doc(obj_path)

    ex_clip_path = str((rec.get("data") or {}).get("clip_path") or "").replace("\\", "/").lstrip("/")
    clip_vpath = ex_clip_path if ex_clip_path.endswith(".glb") else f"animations/{clip_name}.glb"
    data_out: dict[str, Any] = {
        "clip_name": clip_name,
        "category": category,
        "duration_s": round(max(0.05, float(duration_s)), 4),
        "looping": bool(looping),
        "full_body": bool(full_body),
        "clip_path": clip_vpath,
    }
    if preview_weapon:
        data_out["preview_weapon"] = preview_weapon

    glb_bytes = export_rigged_animation_glb_bytes(
        {"editor_id": editor_id, "data": {**data_out, "tracks": tracks}},
        _resolve_vfs_file,
    )
    glb_disk = plugin_dir / Path(*clip_vpath.split("/"))
    glb_disk.parent.mkdir(parents=True, exist_ok=True)
    glb_disk.write_bytes(glb_bytes)

    if rec.get("defining_plugin") != active_id:
        doc = {
            "record_type": "Animation",
            "override": editor_id,
            "data": data_out,
        }
    else:
        local_id = (prev_doc or {}).get("local_id") or _next_plugin_local_id(plugin_dir)
        doc = {
            "record_type": "Animation",
            "local_id": local_id,
            "editor_id": editor_id,
            "data": data_out,
        }
    obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return editor_id


@oasis_bp.route("/ck/animation/tracks", methods=["GET"])
def oasis_ck_animation_tracks():
    try:
        from oasis.anim_io import read_animation_form_tracks

        editor_id = str(request.args.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400
        payload = _read_opak_payload()
        rec = next(
            (r for r in payload.get("records", []) if r.get("editor_id") == editor_id and not r.get("deleted")),
            None,
        )
        if not rec or rec.get("record_type") != "Animation":
            return jsonify({"ok": False, "error": f"Animation record '{editor_id}' not found"}), 404
        resolved = read_animation_form_tracks(rec, _resolve_vfs_file)
        return jsonify({"ok": True, "editor_id": editor_id, **resolved})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/animation/save", methods=["POST"])
def oasis_ck_animation_save():
    try:
        from oasis.anim_io import load_skeleton_def, normalize_tracks_payload

        body = request.get_json(silent=True) or {}
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        editor_id = str(body.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400

        payload = _read_opak_payload()
        rec = next(
            (r for r in payload.get("records", []) if r.get("editor_id") == editor_id and not r.get("deleted")),
            None,
        )
        if not rec or rec.get("record_type") != "Animation":
            return jsonify({"ok": False, "error": f"Animation record '{editor_id}' not found"}), 404

        cur_data = rec.get("data") or {}
        clip_name = str(body.get("clip_name") or cur_data.get("clip_name") or "").strip()
        if not clip_name:
            raise ValueError("clip_name must not be empty")
        category = str(body.get("category") or cur_data.get("category") or "Custom").strip()
        duration_s = float(body.get("duration_s") or cur_data.get("duration_s") or 0.6)
        looping = bool(body["looping"]) if "looping" in body else bool(cur_data.get("looping", False))
        full_body = bool(body["full_body"]) if "full_body" in body else bool(cur_data.get("full_body", False))
        pw_raw = body.get("preview_weapon", cur_data.get("preview_weapon"))
        preview_weapon = str(pw_raw).strip() if pw_raw else None

        skel_def = load_skeleton_def(_resolve_vfs_file)
        tracks = normalize_tracks_payload(body.get("tracks") or {}, skel_def)

        def _do_save() -> str:
            return _write_animation_override_or_record(
                rec,
                clip_name=clip_name,
                category=category,
                duration_s=duration_s,
                looping=looping,
                full_body=full_body,
                preview_weapon=preview_weapon,
                tracks=tracks,
            )

        saved_id = _run_staging_tx(_do_save)
        return jsonify({"ok": True, "editor_id": saved_id, "tracks": tracks, **build_ck_catalog(cell_id=cell_id)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/animation/export_glb", methods=["GET"])
def oasis_ck_animation_export_glb():
    try:
        from oasis.anim_io import export_rigged_animation_glb_bytes

        editor_id = str(request.args.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400
        payload = _read_opak_payload()
        rec = next(
            (r for r in payload.get("records", []) if r.get("editor_id") == editor_id and not r.get("deleted")),
            None,
        )
        if not rec or rec.get("record_type") != "Animation":
            return jsonify({"ok": False, "error": f"Animation record '{editor_id}' not found"}), 404

        glb_bytes = export_rigged_animation_glb_bytes(rec, _resolve_vfs_file)
        slug = _safe_file_stem(editor_id.split(":", 1)[-1]) or "animation"
        return Response(
            glb_bytes,
            status=200,
            mimetype="model/gltf-binary",
            headers={"Content-Disposition": f'attachment; filename="{slug}.glb"'},
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


_PACK_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_PACK_ALLOWED_EXTS = frozenset({".yaml", ".yml", ".glb", ".wav", ".ogg", ".png", ".jpg", ".webp", ".json"})
_PACK_MAX_BYTES = 25 * 1024 * 1024
_PACK_MAX_ENTRIES = 200


def _export_oesl_pack_bytes(pack_id: str, editor_ids: list[str] | None = None, source_plugin: str | None = None) -> bytes:
    clean_id = str(pack_id or "").strip()
    if not _PACK_ID_RE.match(clean_id) or clean_id in ("core", "sanctuary"):
        raise ValueError("Invalid pack_id (must be alphanumeric/underscore/hyphen and not a reserved master id)")
    folder_name = source_plugin or get_active_plugin_dir().name
    src_dirs = _plugin_layers(folder_name)
    allowed_roots = [PLUGINS_DIR.resolve()] + ([USER_PLUGINS_DIR.resolve()] if _is_default_plugins_root() else [])
    if not src_dirs or not all(
        any(os.path.commonpath([str(d.resolve()), str(root)]) == str(root) for root in allowed_roots)
        for d in src_dirs
    ):
        raise ValueError("Active plugin directory has no records to export")

    filter_stems = {str(eid).split(":", 1)[-1].strip() for eid in (editor_ids or []) if str(eid).strip()}
    manifest = {
        "schema_version": 1,
        "id": clean_id,
        "kind": "light",
        "version": "0.1.0",
        "author": "OasisPack",
        "masters": ["core", "sanctuary"],
        "description": f"Self-contained Oasis light plugin pack ({clean_id}).",
    }

    files_by_rel: dict[str, Path] = {}
    for src_dir in src_dirs:
        for root_name in ("records", *_ASSET_ROOTS):
            sub = src_dir / root_name
            if not sub.is_dir():
                continue
            for fpath in sorted(sub.rglob("*")):
                if not fpath.is_file():
                    continue
                if fpath.suffix.lower() not in _PACK_ALLOWED_EXTS:
                    continue
                if root_name == "records" and filter_stems and fpath.stem not in filter_stems:
                    continue
                files_by_rel[fpath.relative_to(src_dir).as_posix()] = fpath

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plugin.yaml", yaml.safe_dump(manifest, sort_keys=False))
        for rel, fpath in sorted(files_by_rel.items()):
            zf.write(fpath, rel)
    return buf.getvalue()


def _import_oesl_pack_bytes(raw_bytes: bytes) -> dict[str, Any]:
    if not raw_bytes or len(raw_bytes) > _PACK_MAX_BYTES:
        raise ValueError("Pack archive is empty or exceeds 25 MiB limit")

    buf = io.BytesIO(raw_bytes)
    with zipfile.ZipFile(buf, "r") as zf:
        infos = zf.infolist()
        if not infos or len(infos) > _PACK_MAX_ENTRIES:
            raise ValueError(f"Pack archive must contain between 1 and {_PACK_MAX_ENTRIES} entries")

        total_size = 0
        validated: list[tuple[zipfile.ZipInfo, str]] = []
        for info in infos:
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ":" in name.split("/", 1)[0]:
                raise ValueError(f"Unsafe archive path: {name}")
            parts = [p for p in name.split("/") if p]
            if not parts or any(p in (".", "..") for p in parts):
                raise ValueError(f"Unsafe archive path: {name}")
            if Path(name).suffix.lower() not in _PACK_ALLOWED_EXTS:
                raise ValueError(f"Disallowed file type in pack: {name}")
            total_size += info.file_size
            if total_size > _PACK_MAX_BYTES:
                raise ValueError("Uncompressed pack exceeds 25 MiB limit")
            validated.append((info, "/".join(parts)))

        manifest_entry = next((pair for pair in validated if pair[1] == "plugin.yaml"), None)
        if not manifest_entry:
            raise ValueError("Pack archive is missing plugin.yaml")
        manifest = yaml.safe_load(zf.read(manifest_entry[0]).decode("utf-8")) or {}
        if not isinstance(manifest, dict):
            raise ValueError("plugin.yaml must be a YAML mapping")
        pack_id = str(manifest.get("id") or "").strip()
        if not _PACK_ID_RE.match(pack_id) or pack_id in ("core", "sanctuary", "staging"):
            raise ValueError(f"Invalid or reserved pack id in plugin.yaml: {pack_id!r}")

        folder_name = f"{pack_id}.oesl"
        plugins_root = (USER_PLUGINS_DIR if _is_default_plugins_root() else PLUGINS_DIR).resolve()
        dest_dir = (plugins_root / folder_name).resolve()
        if os.path.commonpath([str(dest_dir), str(plugins_root)]) != str(plugins_root):
            raise ValueError("Invalid destination plugin directory")
        dest_dir.mkdir(parents=True, exist_ok=True)

        written = 0
        for info, rel_posix in validated:
            target = (dest_dir / rel_posix).resolve()
            if os.path.commonpath([str(target), str(dest_dir)]) != str(dest_dir):
                raise ValueError(f"Path traversal detected: {rel_posix}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            written += 1

    eff_lo = _effective_loadorder_path()
    write_lo = _writable_loadorder_path()
    if eff_lo.is_file():
        lo_data = yaml.safe_load(eff_lo.read_text(encoding="utf-8")) or {}
    else:
        lo_data = {"schema_version": 1, "plugins": []}
    plugins = list(lo_data.get("plugins") or [])
    if not any(p.get("path") == folder_name for p in plugins):
        plugins.append({"path": folder_name, "enabled": True})
        lo_data["plugins"] = plugins
        write_lo.parent.mkdir(parents=True, exist_ok=True)
        write_lo.write_text(yaml.safe_dump(lo_data, sort_keys=False), encoding="utf-8")

    return {"ok": True, "pack_id": pack_id, "plugin_dir": folder_name, "file_count": written}


@oasis_bp.route("/ck/pack/export", methods=["POST"])
def oasis_ck_pack_export():
    try:
        body = request.get_json(silent=True) or {}
        pack_id = str(body.get("pack_id") or f"oasis_pack_{int(time.time())}").strip()
        editor_ids = body.get("editor_ids") if isinstance(body.get("editor_ids"), list) else None
        zip_bytes = _export_oesl_pack_bytes(pack_id, editor_ids=editor_ids)
        return Response(
            zip_bytes,
            status=200,
            mimetype="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{pack_id}.oesl.zip"'},
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/pack/import", methods=["POST"])
def oasis_ck_pack_import():
    try:
        f = request.files.get("file")
        if f is None:
            return jsonify({"ok": False, "error": "Missing 'file' upload"}), 400
        res = _import_oesl_pack_bytes(f.read())
        return jsonify(res)
    except (ValueError, zipfile.BadZipFile, yaml.YAMLError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/animation/import_glb", methods=["POST"])
def oasis_ck_animation_import_glb():
    try:
        from oasis.anim_io import load_skeleton_def, parse_animation_glb_bytes
        from oasis.forge3d import _decode_b64

        body = request.get_json(silent=True) or {}
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        editor_id = str(body.get("editor_id") or "").strip()
        if not editor_id:
            return jsonify({"ok": False, "error": "Missing 'editor_id'"}), 400
        raw_b64 = body.get("glb_base64")
        if not raw_b64:
            raise ValueError("Missing 'glb_base64' payload")

        payload = _read_opak_payload()
        rec = next(
            (r for r in payload.get("records", []) if r.get("editor_id") == editor_id and not r.get("deleted")),
            None,
        )
        if not rec or rec.get("record_type") != "Animation":
            return jsonify({"ok": False, "error": f"Animation record '{editor_id}' not found"}), 404

        skel_def = load_skeleton_def(_resolve_vfs_file)
        dur, loop_opt, tracks = parse_animation_glb_bytes(_decode_b64(str(raw_b64)), skel_def)
        cur_data = rec.get("data") or {}
        looping = bool(body["looping"]) if "looping" in body else (loop_opt if loop_opt is not None else bool(cur_data.get("looping", False)))

        def _do_import_anim() -> str:
            return _write_animation_override_or_record(
                rec,
                clip_name=str(body.get("clip_name") or cur_data.get("clip_name") or "custom_anim"),
                category=str(body.get("category") or cur_data.get("category") or "Custom"),
                duration_s=dur,
                looping=looping,
                full_body=bool(body.get("full_body", cur_data.get("full_body", False))),
                preview_weapon=cur_data.get("preview_weapon"),
                tracks=tracks,
            )

        saved_id = _run_staging_tx(_do_import_anim)
        return jsonify({
            "ok": True,
            "editor_id": saved_id,
            "duration_s": dur,
            "tracks": tracks,
            **build_ck_catalog(cell_id=cell_id),
        })
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/ck/plugins", methods=["POST"])
def oasis_ck_plugins_mutate():
    try:
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "").strip().lower()
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID).strip()
        eff_lo = _effective_loadorder_path()
        write_lo = _writable_loadorder_path()
        orig_lo = write_lo.read_bytes() if write_lo.is_file() else None
        lo_data = yaml.safe_load(eff_lo.read_text(encoding="utf-8")) or {"schema_version": 1, "plugins": []}
        plugins: list[dict[str, Any]] = list(lo_data.get("plugins") or [])

        def _find_idx(raw_key: str) -> int:
            key = str(raw_key or "").strip()
            for idx, entry in enumerate(plugins):
                folder = str(entry.get("path") or "")
                pdir = _primary_plugin_dir(folder) or (PLUGINS_DIR / folder)
                if folder == key or _plugin_id_of(pdir) == key:
                    return idx
            raise ValueError(f"Plugin '{key}' not found in loadorder.yaml")

        if action in ("enable", "disable", "toggle"):
            idx = _find_idx(str(body.get("plugin") or body.get("path") or ""))
            folder = str(plugins[idx].get("path") or "")
            next_enabled = (
                True if action == "enable"
                else (False if action == "disable" else not bool(plugins[idx].get("enabled", True)))
            )
            if folder == "core.oesm" and not next_enabled:
                raise ValueError("Master plugin 'core.oesm' cannot be disabled")
            plugins[idx]["enabled"] = next_enabled
            if not next_enabled and lo_data.get("active_plugin") == folder:
                lo_data.pop("active_plugin", None)

        elif action == "set_active":
            idx = _find_idx(str(body.get("plugin") or body.get("path") or ""))
            folder = str(plugins[idx].get("path") or "")
            plugins[idx]["enabled"] = True
            lo_data["active_plugin"] = folder

        elif action in ("move_up", "move_down"):
            idx = _find_idx(str(body.get("plugin") or body.get("path") or ""))
            folder = str(plugins[idx].get("path") or "")
            if folder == "core.oesm":
                raise ValueError("Master plugin 'core.oesm' must stay first in load order")
            swap_idx = idx - 1 if action == "move_up" else idx + 1
            if swap_idx < 1 or swap_idx >= len(plugins):
                raise ValueError("Plugin cannot be moved beyond load-order bounds")
            plugins[idx], plugins[swap_idx] = plugins[swap_idx], plugins[idx]

        elif action == "create":
            raw_id = str(body.get("id") or body.get("plugin_id") or "").strip().lower()
            if not _PACK_ID_RE.match(raw_id) or raw_id in ("core", "sanctuary"):
                raise ValueError("Invalid plugin id (use letters, digits, '_', '-')")
            raw_kind = str(body.get("kind") or "adaptive").strip().lower()
            kind = raw_kind if raw_kind in ("adaptive", "plugin", "light") else "adaptive"
            ext = ".oesl" if kind == "light" else ".oesp"
            folder = f"{raw_id}{ext}"
            pdir = _writable_plugin_dir(folder).resolve()
            if pdir.exists() or _plugin_layers(folder) or any(str(p.get("path")).split(".", 1)[0] == raw_id for p in plugins):
                raise ValueError(f"Plugin '{raw_id}' already exists")
            default_masters = [
                _plugin_id_of(_primary_plugin_dir(str(e["path"])) or (PLUGINS_DIR / str(e["path"])))
                for e in plugins
                if e.get("enabled")
                and str(e.get("path") or "") in ("core.oesm", "sanctuary.oesp")
                and _plugin_layers(str(e.get("path") or ""))
            ]
            req_masters = body.get("masters")
            masters = [str(m).strip() for m in req_masters if str(m).strip()] if isinstance(req_masters, list) else (default_masters or ["core"])
            pdir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "schema_version": 1,
                "id": raw_id,
                "kind": kind,
                "version": "0.1.0",
                "author": str(body.get("author") or "User").strip() or "User",
                "masters": masters,
                "description": str(body.get("description") or f"Custom Oasis mod ({folder}).").strip(),
            }
            (pdir / "plugin.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
            plugins.append({"path": folder, "enabled": True})
            if body.get("set_active", True):
                lo_data["active_plugin"] = folder

        elif action == "delete":
            idx = _find_idx(str(body.get("plugin") or body.get("path") or ""))
            folder = str(plugins[idx].get("path") or "")
            pdir_primary = _primary_plugin_dir(folder) or (PLUGINS_DIR / folder)
            pid = _plugin_id_of(pdir_primary)
            if folder in ("core.oesm", "sanctuary.oesp") or pid in ("core", "sanctuary"):
                raise ValueError(f"Built-in plugin '{folder}' cannot be deleted")
            writable_root = (USER_PLUGINS_DIR if _is_default_plugins_root() else PLUGINS_DIR).resolve()
            wdir = (writable_root / folder).resolve()
            if _is_default_plugins_root() and (PLUGINS_DIR / folder).is_dir() and not wdir.is_dir():
                raise ValueError(f"Built-in plugin '{folder}' cannot be deleted from packages/")
            plugins.pop(idx)
            if lo_data.get("active_plugin") in (folder, pid):
                lo_data.pop("active_plugin", None)
            deleted_dir_backup: tuple[Path, Path] | None = None
            if wdir.is_dir() and os.path.commonpath([str(wdir), str(writable_root)]) == str(writable_root) and wdir != writable_root:
                stash = writable_root / f".deleting_{folder}_{int(time.time() * 1000)}"
                wdir.rename(stash)
                deleted_dir_backup = (wdir, stash)
            lo_data["plugins"] = plugins
            write_lo.write_text(yaml.safe_dump(lo_data, sort_keys=False), encoding="utf-8")
            build = compile_world()
            if not build.get("ok"):
                if deleted_dir_backup is not None:
                    deleted_dir_backup[1].rename(deleted_dir_backup[0])
                if orig_lo is not None:
                    write_lo.write_bytes(orig_lo)
                else:
                    write_lo.unlink(missing_ok=True)
                compile_world()
                errs = build.get("validation", {}).get("errors") or []
                msg = "; ".join(f"{e.get('code', 'ERR')}: {e.get('message', '')}" for e in errs) or "Load order validation failed"
                return jsonify({"ok": False, "error": msg, "validation": build.get("validation")}), 400
            if deleted_dir_backup is not None:
                shutil.rmtree(deleted_dir_backup[1], ignore_errors=True)
            return jsonify(build_ck_catalog(cell_id=cell_id))

        else:
            raise ValueError(f"Unsupported plugin action '{action}'")

        lo_data["plugins"] = plugins
        write_lo.write_text(yaml.safe_dump(lo_data, sort_keys=False), encoding="utf-8")
        build = compile_world()
        if not build.get("ok"):
            if orig_lo is not None:
                write_lo.write_bytes(orig_lo)
            else:
                write_lo.unlink(missing_ok=True)
            compile_world()
            errs = build.get("validation", {}).get("errors") or []
            msg = "; ".join(f"{e.get('code', 'ERR')}: {e.get('message', '')}" for e in errs) or "Load order validation failed"
            return jsonify({"ok": False, "error": msg, "validation": build.get("validation")}), 400

        return jsonify(build_ck_catalog(cell_id=cell_id))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/validate", methods=["POST"])
def oasis_validate():
    try:
        return jsonify(validate_plugins())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/compile", methods=["POST"])
def oasis_compile():
    try:
        body = request.get_json(silent=True) or {}
        export_blends = bool(body.get("export_blends", True))
        report = compile_world(export_blends=export_blends)
        return jsonify(report), (200 if report.get("ok") else 400)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/game/launch", methods=["POST"])
def oasis_game_launch():
    try:
        body = request.get_json(silent=True) or {}
        cell_id = str(body.get("cell_id") or DEFAULT_CELL_ID)
        return jsonify({"ok": True, **launch_game_process(cell_id=cell_id)})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/game/status", methods=["GET"])
def oasis_game_status():
    try:
        return jsonify({"ok": True, **game_status_dict()})
    except Exception as exc:
        return jsonify({"ok": False, "running": False, "pid": None, "error": str(exc)}), 500


@oasis_bp.route("/game/stop", methods=["POST"])
def oasis_game_stop():
    return jsonify({"ok": True, **stop_game_process()})


@oasis_bp.route("/game/activate_program", methods=["POST"])
def oasis_game_activate_program():
    body = request.get_json(silent=True) or {}
    program_id = str(body.get("program_id") or "sebile").strip()
    evt = {
        "timestamp": time.time(),
        "program_id": program_id,
        "actor_id": body.get("actor_id", "sebile_01"),
        "player_pos": body.get("player_pos"),
        "sebile_posture": body.get("sebile_posture"),
    }
    with _EVENTS_LOCK:
        _PROGRAM_ACTIVATION_EVENTS.append(evt)
        if len(_PROGRAM_ACTIVATION_EVENTS) > 32:
            _PROGRAM_ACTIVATION_EVENTS.pop(0)
    return jsonify({"ok": True, "event": evt})


@oasis_bp.route("/game/events", methods=["GET"])
def oasis_game_events():
    since = float(request.args.get("since", "0") or 0)
    with _EVENTS_LOCK:
        evts = [e for e in _PROGRAM_ACTIVATION_EVENTS if e["timestamp"] > since]
    return jsonify({"ok": True, "events": evts})


@oasis_bp.route("/actor/perceive", methods=["GET"])
def oasis_actor_perceive():
    actor = request.args.get("actor", "sebile_01")
    if game_status_dict()["running"]:
        resp = requests.get(f"{GAME_IPC_URL}/actor/perceive?actor={actor}", timeout=3.0)
        return jsonify(resp.json()), resp.status_code
    rep = run_headless_simulation(cell_id=DEFAULT_CELL_ID, ticks=0)
    found = next((a for a in rep.get("final_actors", []) if a.get("ref_id") == actor), None)
    if not found:
        return jsonify({"error": f"Actor '{actor}' not found"}), 404
    return jsonify({"tick": 0, "actor": found})


@oasis_bp.route("/actor/intent", methods=["POST"])
def oasis_actor_intent():
    body = request.get_json(silent=True) or {}
    if game_status_dict()["running"]:
        resp = requests.post(f"{GAME_IPC_URL}/actor/intent", json=body, timeout=3.0)
        return jsonify(resp.json()), resp.status_code
    return jsonify({"ok": False, "error": "Launch Oasis window to control live actors."}), 409


@oasis_bp.route("/shaders/override", methods=["POST"])
def oasis_shader_override():
    try:
        body = request.get_json(silent=True) or {}
        feature = str(body.get("feature") or "").strip()
        if not feature:
            return jsonify({"ok": False, "error": "Missing 'feature'"}), 400
        enabled = bool(body.get("enabled", True))
        settings = body.get("settings") if isinstance(body.get("settings"), dict) else {}
        res = _save_sparse_shader_override(feature, enabled, settings)
        return jsonify(res), (200 if res.get("ok") else 400)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/status", methods=["GET"])
def oasis_slm_status():
    try:
        from oasis.slm_sidecar import slm_status_dict

        return jsonify(slm_status_dict())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/start", methods=["POST"])
def oasis_slm_start():
    try:
        from oasis.slm_sidecar import start_slm_sidecar

        body = request.get_json(silent=True) or {}
        res = start_slm_sidecar(
            model_name=body.get("model_name"),
            cpu_only=bool(body.get("cpu_only", False)),
            ctx_size=int(body.get("ctx_size") or 2048),
        )
        return jsonify(res)
    except FileNotFoundError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/ensure_started", methods=["POST"])
def oasis_slm_ensure_started():
    try:
        from oasis.slm_sidecar import ensure_slm_sidecar_started_async

        body = request.get_json(silent=True) or {}
        res = ensure_slm_sidecar_started_async(
            model_name=body.get("model_name"),
            cpu_only=bool(body.get("cpu_only", False)),
        )
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/stop", methods=["POST"])
def oasis_slm_stop():
    try:
        from oasis.slm_sidecar import stop_slm_sidecar

        return jsonify(stop_slm_sidecar())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/download", methods=["POST"])
def oasis_slm_download():
    try:
        from oasis.slm_sidecar import start_slm_download

        body = request.get_json(silent=True) or {}
        model_id = str(body.get("model_id") or "").strip()
        if not model_id:
            return jsonify({"ok": False, "error": "Missing 'model_id'"}), 400
        return jsonify({"ok": True, **start_slm_download(model_id)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/card_theme/<card_id>", methods=["GET"])
def oasis_slm_card_theme(card_id: str):
    try:
        from oasis.slm_sidecar import load_public_card_and_theme

        card, theme = load_public_card_and_theme(card_id)
        return jsonify({"ok": True, "name": card["name"], "theme": theme})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@oasis_bp.route("/slm/decide", methods=["POST"])
def oasis_slm_decide():
    try:
        from oasis.slm_sidecar import decide_package_action

        body = request.get_json(silent=True) or {}
        return jsonify(decide_package_action(body))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
