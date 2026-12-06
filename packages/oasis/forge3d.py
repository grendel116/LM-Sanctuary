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


def inspect_glb_bytes(raw: bytes) -> dict[str, Any]:
    """Return compact structural metadata (counts, bounds, nodes, meshes, materials, animations) for a .glb."""
    count, dims = validate_glb_bytes(raw)
    offset = 12
    gltf: dict[str, Any] = {}
    while offset + 8 <= len(raw):
        clen, ctype = struct.unpack_from("<2I", raw, offset)
        offset += 8
        chunk = raw[offset : offset + clen]
        offset += clen
        if ctype == 0x4E4F534A:
            gltf = json.loads(chunk.decode("utf-8").rstrip(" \0"))
            break
    return {
        "size_bytes": len(raw),
        "vertex_count": count,
        "dimensions_m": dims,
        "nodes": [
            {
                "name": n.get("name"),
                "mesh": n.get("mesh"),
                "translation": n.get("translation"),
                "scale": n.get("scale"),
            }
            for n in (gltf.get("nodes") or [])[:64]
        ],
        "meshes": [
            {"name": m.get("name"), "primitives": len(m.get("primitives") or [])}
            for m in (gltf.get("meshes") or [])[:64]
        ],
        "materials": [
            {
                "name": mat.get("name"),
                "base_color": (mat.get("pbrMetallicRoughness") or {}).get("baseColorFactor"),
            }
            for mat in (gltf.get("materials") or [])[:64]
        ],
        "animations": [a.get("name") for a in (gltf.get("animations") or [])],
    }


def normalize_glb_bytes(raw: bytes) -> tuple[bytes, int, list[float]]:
    """Validate GLB and ensure every bufferView has an explicit byteOffset."""
    count, dims = validate_glb_bytes(raw)
    offset = 12
    gltf: dict[str, Any] | None = None
    bin_bytes = b""
    while offset + 8 <= len(raw):
        clen, ctype = struct.unpack_from("<2I", raw, offset)
        offset += 8
        chunk = raw[offset : offset + clen]
        offset += clen
        if ctype == 0x4E4F534A:
            gltf = json.loads(chunk.decode("utf-8").rstrip(" \0"))
        elif ctype == 0x004E4942:
            bin_bytes = chunk

    assert gltf is not None
    changed = False
    for bv in gltf.get("bufferViews") or []:
        if "byteOffset" not in bv:
            bv["byteOffset"] = 0
            changed = True

    if not changed:
        return raw, count, dims

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_pad = (-len(json_bytes)) % 4
    if json_pad:
        json_bytes += b" " * json_pad

    bin_pad = (-len(bin_bytes)) % 4
    if bin_pad:
        bin_bytes += b"\x00" * bin_pad

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)
    out = bytearray()
    out += struct.pack("<3I", _GLB_MAGIC, 2, total_len)
    out += struct.pack("<2I", len(json_bytes), 0x4E4F534A)
    out += json_bytes
    out += struct.pack("<2I", len(bin_bytes), 0x004E4942)
    out += bin_bytes
    return bytes(out), count, dims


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
        "data": data,
    }
    obj_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def import_cell_glb(
    *,
    cell_editor_id: str,
    display_name: str,
    interior: bool,
    glb_bytes: bytes,
    existing_records: list[dict[str, Any]],
    ensure_staging_fn,
    next_local_id_fn,
    safe_stem_fn,
    primary_element: str = "SiO2",
    mass_mg: int = 250_000_000,
    water_pool: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize a room/terrain GLB and stage an Architecture Item + Cell record."""
    clean_cell_id = str(cell_editor_id or "").strip()
    if not clean_cell_id or ":" not in clean_cell_id:
        raise ValueError("cell_editor_id must be a namespaced id like 'staging:cell_study'")
    clean_name = str(display_name or "").strip() or clean_cell_id.split(":", 1)[-1]

    norm_bytes, vert_count, dims = normalize_glb_bytes(glb_bytes)
    staging_dir = ensure_staging_fn()
    slug = _slug(clean_cell_id)
    mesh_name = f"{slug}_{short_content_hash(norm_bytes)}.glb"
    mesh_vpath = f"meshes/cells/{mesh_name}"
    mesh_abs = staging_dir / mesh_vpath
    mesh_abs.parent.mkdir(parents=True, exist_ok=True)
    mesh_abs.write_bytes(norm_bytes)

    shell_editor_id = f"staging:arch_{slug}"
    apply_forged_assets_to_record(
        editor_id=shell_editor_id,
        item_class="Architecture",
        primary_element=primary_element,
        mass_mg=mass_mg,
        dimensions_m=dims,
        mesh_vpath=mesh_vpath,
        existing_records=existing_records,
        ensure_staging_fn=ensure_staging_fn,
        next_local_id_fn=next_local_id_fn,
        safe_stem_fn=safe_stem_fn,
    )

    cell_file = staging_dir / "records" / "cells" / f"{safe_stem_fn(clean_cell_id)}.yaml"
    cell_file.parent.mkdir(parents=True, exist_ok=True)
    prev_doc = _load_existing_yaml_doc(cell_file)
    existing_cell = next(
        (r for r in existing_records if r.get("editor_id") == clean_cell_id and not r.get("deleted")),
        None,
    )
    local_id = (
        (prev_doc or {}).get("local_id")
        or (existing_cell or {}).get("form_id")
        or next_local_id_fn(staging_dir)
    )

    dx, dy, dz = [float(x) for x in dims[:3]]
    cell_data: dict[str, Any] = {
        "display_name": clean_name,
        "interior": bool(interior),
        "ambient_temp_k": 294.15,
        "weather": "core:weather_still_sanctuary",
        "location_grade": "sanctuary:grade_sanctuary_serenity",
        "soundscape": "core:soundscape_sanctuary_pool",
        "world_origin_m": [0.0, 0.0, 0.0],
        "bounds_m": [round(max(8.0, dx), 3), round(max(4.5, dy + 1.5), 3), round(max(8.0, dz), 3)],
        "placed_refs": [
            {
                "ref_id": "cell_shell_01",
                "base": shell_editor_id,
                "position": [0.0, 0.0, 0.0],
                "rotation_deg": [0.0, 0.0, 0.0],
            }
        ],
    }
    if isinstance(water_pool, dict) and water_pool:
        cell_data["water_pool"] = water_pool

    cell_doc = {
        "record_type": "Cell",
        "local_id": local_id,
        "editor_id": clean_cell_id,
        "data": cell_data,
    }
    cell_file.write_text(yaml.safe_dump(cell_doc, sort_keys=False), encoding="utf-8")
    return {
        "cell_editor_id": clean_cell_id,
        "shell_editor_id": shell_editor_id,
        "mesh_vpath": mesh_vpath,
        "vertex_count": vert_count,
        "dimensions_m": dims,
        "interior": bool(interior),
    }


def _dcc_popen_kwargs() -> dict[str, Any]:
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1
        popen_kwargs["startupinfo"] = si
    return popen_kwargs


def _launch_dcc_expression(py_expr: str) -> tuple[Path, int]:
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Mixar or Blender executable found. Install Blender/Mixar or set OASIS_DCC_EXE in your environment."
        )
    popen_kwargs = _dcc_popen_kwargs()
    proc = subprocess.Popen([str(dcc_exe), "--python-expr", py_expr], stdin=subprocess.DEVNULL, **popen_kwargs)
    return dcc_exe, proc.pid


def _sanctuary_tools_bootstrap_lines(repo_root: Path) -> list[str]:
    blender_dir = str((repo_root / "packages" / "oasis" / "blender").resolve())
    return [
        "import sys",
        f"_bd = {json.dumps(blender_dir)}",
        "_bd in sys.path or sys.path.insert(0, _bd)",
        "if not hasattr(bpy.types.Scene, 'sanctuary_repo_root'):",
        "    import sanctuary_oasis_tools",
        "    sanctuary_oasis_tools.register()",
        f"bpy.context.scene.sanctuary_repo_root = {json.dumps(str(repo_root.resolve()))}",
    ]


def launch_dcc_for_glb(abs_glb_path: Path) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    lines = [
        "import bpy",
        "bpy.ops.wm.read_factory_settings(use_empty=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        f"bpy.ops.import_scene.gltf(filepath={json.dumps(str(abs_glb_path))})",
    ]
    dcc_exe, pid = _launch_dcc_expression("; ".join(lines))
    return {"ok": True, "pid": pid, "dcc_exe": str(dcc_exe), "glb_path": str(abs_glb_path)}


def launch_dcc_with_mcp(blend_path: Path | None = None) -> dict[str, Any]:
    """Launch Blender with sanctuary_oasis_tools and blender_mcp_addon enabled."""
    repo_root = Path(__file__).resolve().parents[2]
    lines = [
        "import bpy",
        f"bpy.ops.wm.open_mainfile(filepath={json.dumps(str(blend_path))})"
        if blend_path and blend_path.is_file()
        else "bpy.ops.wm.read_factory_settings(use_empty=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        "import addon_utils",
        "addon_utils.enable('blender_mcp_addon', default_set=True, persistent=True)",
    ]
    dcc_exe, pid = _launch_dcc_expression("; ".join(lines))
    return {"ok": True, "pid": pid, "dcc_exe": str(dcc_exe)}


def staged_animation_blend_path(editor_id: str, staging_dir: Path) -> Path:
    stem = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in editor_id) or "clip"
    return staging_dir / "animations" / f"{stem}.blend"


def build_animation_blend_file(
    editor_id: str,
    clip_name: str,
    repo_root: Path,
    blend_path: Path,
    actor_preset: str = "female",
    force_rebuild: bool = False,
) -> tuple[Path, bool]:
    """Build or preserve a ready-to-pose staged .blend file with OasisHumanoid, meshes, prop, and Action."""
    if not force_rebuild and blend_path.is_file() and blend_path.stat().st_size > 0:
        return blend_path, False

    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Mixar or Blender executable found. Install Blender/Mixar or set OASIS_DCC_EXE in your environment."
        )
    blend_path.parent.mkdir(parents=True, exist_ok=True)
    dcc_dir = repo_root / "data" / "oasis" / "dcc_staging"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = blend_path.stem
    build_script = dcc_dir / f"{safe_stem}_build.py"
    lines = [
        "import bpy",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        "cube = bpy.data.objects.get('Cube')",
        "if cube is not None: bpy.data.objects.remove(cube, do_unlink=True)",
        f"bpy.context.scene.sanctuary_actor_preset = {json.dumps(actor_preset)}",
        "bpy.ops.sanctuary.import_rig()",
        "bpy.ops.sanctuary.import_actor_meshes()",
        f"bpy.ops.sanctuary.import_clip(editor_id_override={json.dumps(editor_id)})",
        "rig = bpy.data.objects.get('OasisHumanoid')",
        "if rig is not None:",
        "    bpy.context.view_layer.objects.active = rig",
        "    rig.select_set(True)",
        f"bpy.ops.wm.save_as_mainfile(filepath={json.dumps(str(blend_path))})",
    ]
    build_script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = subprocess.run(
        [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(build_script)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    build_script.unlink(missing_ok=True)
    if proc.returncode != 0 or not blend_path.is_file() or blend_path.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise RuntimeError(f"Blender animation assembly failed: {detail}")
    return blend_path, True


def compile_animation_blend_to_yaml(
    blend_path: Path,
    yaml_out_path: Path,
    repo_root: Path,
) -> None:
    """Compile a staged .blend animation file into an Oasis Animation YAML override via headless Blender."""
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Mixar or Blender executable found to compile staged .blend animations."
        )
    dcc_dir = repo_root / "data" / "oasis" / "dcc_staging"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    compile_script = dcc_dir / f"{blend_path.stem}_compile.py"
    lines = [
        "import bpy",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        "from sanctuary_oasis_tools import anim_ops",
        f"anim_ops.export_clip_from_scene(bpy.context.scene, filepath_override={json.dumps(str(yaml_out_path))})",
    ]
    compile_script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = subprocess.run(
        [
            str(dcc_exe),
            "--background",
            str(blend_path),
            "--python-exit-code",
            "1",
            "--python",
            str(compile_script),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    compile_script.unlink(missing_ok=True)
    if proc.returncode != 0 or not yaml_out_path.is_file() or yaml_out_path.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise RuntimeError(f"Failed to compile staged animation '{blend_path.name}': {detail}")
    os.utime(yaml_out_path, None)


def launch_dcc_for_animation(
    editor_id: str,
    clip_name: str,
    repo_root: Path,
    blend_path: Path,
    actor_preset: str = "female",
) -> dict[str, Any]:
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Mixar or Blender executable found. Install Blender/Mixar or set OASIS_DCC_EXE in your environment."
        )
    blend_path, created_blend = build_animation_blend_file(
        editor_id,
        clip_name,
        repo_root,
        blend_path,
        actor_preset=actor_preset,
    )
    dcc_dir = repo_root / "data" / "oasis" / "dcc_staging"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    gui_boot = dcc_dir / f"{blend_path.stem}_gui.py"
    gui_lines = [
        "import bpy, os",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        "def _sanctuary_gui_setup():",
        "    theme_path = os.path.join(bpy.utils.user_resource('SCRIPTS'), 'presets', 'interface_theme', 'Sanctuary.xml')",
        "    if os.path.isfile(theme_path) and getattr(bpy.context.preferences.themes[0], 'filepath', '') != theme_path:",
        "        try: bpy.ops.script.execute_preset(filepath=theme_path, menu_idname='USERPREF_MT_interface_theme_presets')",
        "        except Exception: pass",
        "    kc_path = os.path.join(bpy.utils.user_resource('SCRIPTS'), 'presets', 'keyconfig', 'Skyrim_Native.py')",
        "    if os.path.isfile(kc_path):",
        "        try: bpy.ops.preferences.keyconfig_activate(filepath=kc_path)",
        "        except Exception: pass",
        "    rig = bpy.data.objects.get('OasisHumanoid')",
        "    if rig is not None:",
        "        try:",
        "            from pathlib import Path as _P",
        "            import sanctuary_oasis_tools",
        "            sanctuary_oasis_tools.rig_ops.ensure_editable_attach_node(bpy.context, rig, _P(bpy.context.scene.sanctuary_repo_root))",
        "        except Exception:",
        "            pass",
        "        bpy.context.view_layer.objects.active = rig",
        "        rig.select_set(True)",
        "        try: bpy.ops.object.mode_set(mode='POSE')",
        "        except Exception: pass",
        "    for win in bpy.context.window_manager.windows:",
        "        for area in win.screen.areas:",
        "            if area.type == 'VIEW_3D':",
        "                space = area.spaces.active",
        "                space.show_region_ui = True",
        "                if hasattr(space, 'shading') and space.shading is not None:",
        "                    space.shading.color_type = 'OBJECT'",
        "                if space.region_3d is not None:",
        "                    space.region_3d.view_location = (0.0, 0.0, 0.95)",
        "                    space.region_3d.view_distance = 2.6",
        "    return None",
        "bpy.app.timers.register(_sanctuary_gui_setup, first_interval=0.15)",
    ]
    gui_boot.write_text("\n".join(gui_lines) + "\n", encoding="utf-8")
    proc = subprocess.Popen(
        [str(dcc_exe), str(blend_path), "--python", str(gui_boot)],
        stdin=subprocess.DEVNULL,
        **_dcc_popen_kwargs(),
    )
    return {
        "ok": True,
        "pid": proc.pid,
        "dcc_exe": str(dcc_exe),
        "editor_id": editor_id,
        "clip_name": clip_name,
        "blend_path": str(blend_path),
        "created_blend": created_blend,
    }


def launch_dcc_for_actor_assembly(
    mesh_parts: dict[str, Path],
    blend_path: Path,
    bones: list[dict[str, Any]],
) -> dict[str, Any]:
    if not mesh_parts:
        raise ValueError("Actor has no body_meshes to assemble")
    if not bones or any(not bone.get("name") for bone in bones):
        raise ValueError("Actor skeleton has no named bones")
    parts = [{"name": name, "path": str(path)} for name, path in mesh_parts.items()]
    py_script = "\n".join(
        [
            "import bpy",
            "import json",
            "import struct",
            f"parts = {parts!r}",
            f"bones = {bones!r}",
            "bpy.ops.wm.read_factory_settings(use_empty=True)",
            *_sanctuary_tools_bootstrap_lines(Path(__file__).resolve().parents[2]),
            "arm_data = bpy.data.armatures.new('OasisHumanoid')",
            "arm_obj = bpy.data.objects.new('OasisHumanoid', arm_data)",
            "bpy.context.scene.collection.objects.link(arm_obj)",
            "bpy.context.view_layer.objects.active = arm_obj",
            "arm_obj.select_set(True)",
            "bpy.ops.object.mode_set(mode='EDIT')",
            "def vadd(a, b): return (a[0] + b[0], a[1] + b[1], a[2] + b[2])",
            "def vconvert(v): return (float(v[0]), -float(v[2]), float(v[1]))",
            "bone_heads = {}",
            "edit_bones = {}",
            "for bone in bones:",
            "    parent_name = bone.get('parent')",
            "    local = vconvert(bone.get('rest_pos', [0.0, 0.0, 0.0]))",
            "    head = vadd(bone_heads[parent_name], local) if parent_name else local",
            "    bone_heads[bone['name']] = head",
            "    edit_bone = arm_data.edit_bones.new(bone['name'])",
            "    edit_bone.head = head",
            "    child = next((item for item in bones if item.get('parent') == bone['name']), None)",
            "    edit_bone.tail = vadd(head, vconvert(child['rest_pos'])) if child else vadd(head, (0.0, 0.0, 0.04))",
            "    if parent_name:",
            "        edit_bone.parent = edit_bones[parent_name]",
            "    edit_bones[bone['name']] = edit_bone",
            "bpy.ops.object.mode_set(mode='OBJECT')",
            "arm_obj.show_in_front = True",
            "bone_names = [bone['name'] for bone in bones]",
            "def read_glb_skin(path):",
            "    raw = open(path, 'rb').read()",
            "    offset = 12",
            "    doc = None",
            "    binary = b''",
            "    while offset + 8 <= len(raw):",
            "        size, kind = struct.unpack_from('<2I', raw, offset)",
            "        offset += 8",
            "        chunk = raw[offset:offset + size]",
            "        offset += size",
            "        if kind == 0x4E4F534A: doc = json.loads(chunk.decode('utf-8').rstrip(' \\0'))",
            "        elif kind == 0x004E4942: binary = chunk",
            "    if not doc or not binary: raise RuntimeError('Invalid GLB while reading skin weights: ' + path)",
            "    primitive = doc['meshes'][0]['primitives'][0]",
            "    attrs = primitive.get('attributes', {})",
            "    if 'JOINTS_0' not in attrs or 'WEIGHTS_0' not in attrs: return None",
            "    def read_vec4(accessor_index):",
            "        accessor = doc['accessors'][accessor_index]",
            "        view = doc['bufferViews'][accessor['bufferView']]",
            "        component = {5121: 'B', 5123: 'H', 5125: 'I', 5126: 'f'}[accessor['componentType']]",
            "        item_size = struct.calcsize('<' + component) * 4",
            "        stride = int(view.get('byteStride', item_size))",
            "        start = int(view.get('byteOffset', 0)) + int(accessor.get('byteOffset', 0))",
            "        return [struct.unpack_from('<' + component * 4, binary, start + i * stride) for i in range(accessor['count'])]",
            "    return read_vec4(attrs['JOINTS_0']), read_vec4(attrs['WEIGHTS_0'])",
            "for part in parts:",
            "    old_names = {obj.name for obj in bpy.data.objects}",
            "    bpy.ops.import_scene.gltf(filepath=part['path'])",
            "    added = [obj for obj in bpy.data.objects if obj.name not in old_names]",
            "    if not added:",
            "        raise RuntimeError('No objects imported for Actor part: ' + part['name'])",
            "    collection = bpy.data.collections.new(part['name'])",
            "    bpy.context.scene.collection.children.link(collection)",
            "    skin = read_glb_skin(part['path'])",
            "    for obj in added:",
            "        for old_collection in list(obj.users_collection):",
            "            old_collection.objects.unlink(obj)",
            "        collection.objects.link(obj)",
            "        obj.name = part['name'] + '_' + obj.name",
            "        if getattr(obj, 'data', None):",
            "            obj.data.name = part['name'] + '_' + obj.data.name",
            "        if obj.type == 'MESH' and skin:",
            "            joints, weights = skin",
            "            if len(obj.data.vertices) != len(joints) or len(joints) != len(weights):",
            "                raise RuntimeError('GLB skin vertex count does not match imported mesh: ' + part['name'])",
            "            groups = [obj.vertex_groups.new(name=name) for name in bone_names]",
            "            for vertex_index, (joint_row, weight_row) in enumerate(zip(joints, weights)):",
            "                for joint_index, weight in zip(joint_row, weight_row):",
            "                    if weight <= 0.0: continue",
            "                    if joint_index >= len(groups): raise RuntimeError('GLB joint index exceeds Actor skeleton: ' + part['name'])",
            "                    groups[joint_index].add([vertex_index], float(weight), 'REPLACE')",
            "            modifier = obj.modifiers.new('Oasis Shared Rig', 'ARMATURE')",
            "            modifier.object = arm_obj",
            "            obj.parent = arm_obj",
            f"bpy.ops.wm.save_as_mainfile(filepath={json.dumps(str(blend_path))})",
        ]
    )
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Mixar or Blender executable found. Install Blender/Mixar or set OASIS_DCC_EXE in your environment."
        )
    blend_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = blend_path.with_suffix(".py")
    script_path.write_text(py_script, encoding="utf-8")
    try:
        build_proc = subprocess.run(
            [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(script_path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Blender timed out while assembling the Actor; script: {script_path}") from exc

    build_output = "\n".join(part for part in (build_proc.stdout, build_proc.stderr) if part).strip()
    if build_proc.returncode != 0 or not blend_path.is_file() or blend_path.stat().st_size == 0:
        detail = build_output[-4000:] or "Blender did not produce the assembly file."
        raise RuntimeError(f"Blender Actor assembly failed: {detail}")

    script_path.unlink(missing_ok=True)
    proc = subprocess.Popen(
        [str(dcc_exe), str(blend_path)],
        stdin=subprocess.DEVNULL,
        **_dcc_popen_kwargs(),
    )
    pid = proc.pid
    return {
        "ok": True,
        "pid": pid,
        "dcc_exe": str(dcc_exe),
        "blend_path": str(blend_path),
        "mesh_parts": [part["name"] for part in parts],
        "shared_rig": "OasisHumanoid",
    }
