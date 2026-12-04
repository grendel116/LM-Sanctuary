"""3D Asset Forge & Blender/Mixar DCC bridge for Oasis Builder."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import uuid
from pathlib import Path
from typing import Any

import yaml

from shell.paths import OASIS_DATA_DIR

_GLB_MAGIC = 0x46546C67
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_ALLOWED_IMPORT_CLASSES = {"Furniture", "Architecture", "Weapon", "Armor", "Activator"}


def detect_dcc_executable() -> Path | None:
    """Finds Mixar or Blender executable via env override, PATH, or standard Windows install paths."""
    for env_key in ("OASIS_DCC_EXE", "MIXAR_EXE", "BLENDER_EXE"):
        val = os.getenv(env_key, "").strip()
        if val and Path(val).is_file():
            return Path(val)

    for cmd in ("mixar", "blender"):
        found = shutil.which(cmd)
        if found and Path(found).is_file():
            return Path(found)

    patterns = [
        (Path("C:/Program Files"), "Mixar*/**/mixar.exe"),
        (Path("C:/Program Files/Blender Foundation"), "Blender */blender.exe"),
        (Path(os.getenv("LOCALAPPDATA", "")) / "Programs", "Mixar*/mixar.exe"),
        (Path(os.getenv("LOCALAPPDATA", "")) / "Programs/Blender Foundation", "Blender */blender.exe"),
    ]
    for root, glob_pat in patterns:
        if root.is_dir():
            matches = sorted(root.glob(glob_pat), reverse=True)
            if matches:
                return matches[0]
    return None


def get_forge3d_status() -> dict[str, Any]:
    dcc_exe = detect_dcc_executable()
    return {
        "ok": True,
        "dcc_ready": bool(dcc_exe),
        "dcc_exe_path": str(dcc_exe) if dcc_exe else None,
    }


def validate_png_bytes(raw: bytes, label: str = "image") -> None:
    if len(raw) < 24 or raw[:8] != _PNG_HEADER:
        raise ValueError(f"Invalid PNG '{label}': missing PNG signature")


def validate_glb_bytes(raw: bytes) -> tuple[int, list[float]]:
    """Validates binary glTF 2.0 header + POSITION/indices and returns (vertex_count, [dx, dy, dz])."""
    if len(raw) < 28:
        raise ValueError("Invalid .glb: file too short")
    magic, version, total_len = struct.unpack_from("<3I", raw, 0)
    if magic != _GLB_MAGIC or version != 2:
        raise ValueError(f"Invalid .glb header: magic=0x{magic:x} version={version}")
    if total_len > len(raw):
        raise ValueError("Truncated .glb binary")

    offset = 12
    gltf = None
    bin_bytes = b""
    while offset + 8 <= len(raw):
        clen, ctype = struct.unpack_from("<2I", raw, offset)
        offset += 8
        chunk = raw[offset : offset + clen]
        offset += clen
        if ctype == 0x4E4F534A:
            gltf = json.loads(chunk.decode("utf-8"))
        elif ctype == 0x004E4942:
            bin_bytes = chunk

    if not gltf or not bin_bytes:
        raise ValueError(".glb missing JSON or BIN chunk")
    meshes = gltf.get("meshes") or []
    if not meshes or not meshes[0].get("primitives"):
        raise ValueError(".glb contains no mesh primitives")
    prim = meshes[0]["primitives"][0]
    pos_idx = (prim.get("attributes") or {}).get("POSITION")
    if pos_idx is None:
        raise ValueError(".glb primitive missing POSITION attribute")

    acc = gltf["accessors"][pos_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    b_off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride") or 12
    count = int(acc["count"])
    if count <= 0:
        raise ValueError(".glb has 0 vertices")

    xs, ys, zs = [], [], []
    for i in range(count):
        x, y, z = struct.unpack_from("<3f", bin_bytes, b_off + i * stride)
        xs.append(x)
        ys.append(y)
        zs.append(z)
    dims = [
        round(max(0.05, max(xs) - min(xs)), 3),
        round(max(0.05, max(ys) - min(ys)), 3),
        round(max(0.05, max(zs) - min(zs)), 3),
    ]
    return count, dims


def _decode_b64(data_str: str) -> bytes:
    cleaned = str(data_str or "").strip()
    if "," in cleaned and cleaned.startswith("data:"):
        cleaned = cleaned.split(",", 1)[1]
    return base64.b64decode(cleaned)


def normalize_rgba_png_bytes(raw: bytes, label: str = "image") -> bytes:
    validate_png_bytes(raw, label)
    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        rgba = im.convert("RGBA")
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        return buf.getvalue()


def _slug(editor_id: str) -> str:
    base = editor_id.split(":", 1)[-1]
    return "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in base) or "asset"


def short_content_hash(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=4).hexdigest()


def _load_existing_yaml_doc(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    return parsed if isinstance(parsed, dict) else None


def apply_forged_assets_to_record(
    *,
    editor_id: str,
    item_class: str,
    primary_element: str,
    mass_mg: int,
    dimensions_m: list[float] | None,
    mesh_vpath: str | None,
    diffuse_vpath: str | None = None,
    normal_vpath: str | None = None,
    pbr_vpath: str | None = None,
    emissive_vpath: str | None = None,
    existing_records: list[dict[str, Any]],
    ensure_staging_fn,
    next_local_id_fn,
    safe_stem_fn,
) -> None:
    staging_dir = ensure_staging_fn()
    existing = next((r for r in existing_records if r.get("editor_id") == editor_id and not r.get("deleted")), None)
    obj_path = staging_dir / "records" / "objects" / f"{safe_stem_fn(editor_id)}.yaml"
    obj_path.parent.mkdir(parents=True, exist_ok=True)

    map_updates: dict[str, str] = {}
    if diffuse_vpath:
        map_updates["diffuse_map"] = diffuse_vpath
    if normal_vpath:
        map_updates["normal_map"] = normal_vpath
    if pbr_vpath:
        map_updates["pbr_map"] = pbr_vpath
    if emissive_vpath:
        map_updates["emissive_map"] = emissive_vpath

    if existing:
        rec_type = existing.get("record_type")
        if rec_type not in ("Item", "Light"):
            raise ValueError(f"Forge 3D only supports Item or Light records (got '{rec_type}')")

        prev_doc = _load_existing_yaml_doc(obj_path)
        prev_data = dict(prev_doc.get("data") or {}) if prev_doc else {}

        if mesh_vpath:
            prev_data["mesh_path"] = mesh_vpath
        if dimensions_m and len(dimensions_m) >= 3:
            prev_data["dimensions_m"] = [max(0.05, float(x)) for x in dimensions_m[:3]]

        if map_updates:
            ex_parts = (existing.get("data") or {}).get("parts") or {}
            prev_parts = dict(prev_data.get("parts") or {})
            target_part = next(iter(ex_parts.keys()), None) or next(iter(prev_parts.keys()), None) or "primary"
            base_part = dict(ex_parts.get(target_part) or {})
            merged_part = {**base_part, **dict(prev_parts.get(target_part) or {})}
            if "material_mg" not in merged_part:
                merged_part["material_mg"] = {}
            merged_part.update(map_updates)
            prev_parts[target_part] = merged_part
            prev_data["parts"] = prev_parts

        if existing.get("defining_plugin") != "staging":
            doc = {
                "record_type": rec_type,
                "override": editor_id,
                "data": prev_data,
            }
        else:
            full_data = dict(existing.get("data") or {})
            full_data.pop("kind", None)
            full_data.update(prev_data)
            local_id = (prev_doc or {}).get("local_id") or next_local_id_fn(staging_dir)
            doc = {
                "record_type": rec_type,
                "local_id": local_id,
                "editor_id": editor_id,
                "keywords": list(existing.get("keywords") or []),
                "data": full_data,
            }
        obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
        return

    if not mesh_vpath:
        raise ValueError("New forged Item requires a .glb mesh")
    part: dict[str, Any] = {
        "material_mg": {primary_element: max(1000, int(mass_mg))},
        **map_updates,
    }
    dims = dimensions_m if (dimensions_m and len(dimensions_m) >= 3) else [0.8, 0.8, 0.8]
    data = {
        "item_class": item_class if item_class in _ALLOWED_IMPORT_CLASSES else "Furniture",
        "mesh_archetype": _slug(editor_id),
        "mesh_path": mesh_vpath,
        "dimensions_m": [max(0.05, float(x)) for x in dims[:3]],
        "parts": {"primary": part},
    }
    local_id = next_local_id_fn(staging_dir)
    doc = {
        "record_type": "Item",
        "local_id": local_id,
        "editor_id": editor_id,
        "keywords": [],
        "data": data,
    }
    obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def launch_dcc_for_glb(abs_glb_path: Path) -> dict[str, Any]:
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Mixar or Blender executable found. Install Blender/Mixar or set OASIS_DCC_EXE in your environment."
        )
    py_expr = (
        "import bpy; "
        "bpy.ops.wm.read_factory_settings(use_empty=True); "
        f"bpy.ops.import_scene.gltf(filepath=r'{str(abs_glb_path)}')"
    )
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1
        popen_kwargs["startupinfo"] = si
    proc = subprocess.Popen([str(dcc_exe), "--python-expr", py_expr], stdin=subprocess.DEVNULL, **popen_kwargs)
    return {"ok": True, "pid": proc.pid, "dcc_exe": str(dcc_exe), "glb_path": str(abs_glb_path)}
