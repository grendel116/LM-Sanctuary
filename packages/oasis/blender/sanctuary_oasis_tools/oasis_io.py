"""Pure-Python Oasis YAML, skeleton, quaternion, and animation clip I/O (zero external deps)."""

from __future__ import annotations

import json
import math
import re
import struct
import sys
from pathlib import Path
from typing import Any


def _import_anim_io(repo_root: Path | None = None):
    if repo_root is not None:
        pkg_dir = str((Path(repo_root) / "packages").resolve())
        if pkg_dir not in sys.path:
            sys.path.insert(0, pkg_dir)
    else:
        for anc in Path(__file__).resolve().parents:
            if (anc / "oasis" / "anim_io.py").is_file():
                if str(anc) not in sys.path:
                    sys.path.insert(0, str(anc))
                break
            pkg_cand = anc / "packages"
            if (pkg_cand / "oasis" / "anim_io.py").is_file():
                if str(pkg_cand) not in sys.path:
                    sys.path.insert(0, str(pkg_cand))
                break
    from oasis import anim_io

    return anim_io


def safe_file_stem(editor_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in editor_id)


def read_opak_records(repo_root: Path) -> list[dict[str, Any]]:
    """Read non-deleted resolved records from data/oasis/world.opak using stdlib struct+json."""
    opak_path = repo_root / "data" / "oasis" / "world.opak"
    if not opak_path.is_file():
        return []
    raw = opak_path.read_bytes()
    if len(raw) < 44 or raw[:4] != b"OPAK":
        return []
    body_len = struct.unpack_from("<I", raw, 40)[0]
    payload = json.loads(raw[44 : 44 + body_len].decode("utf-8"))
    return [r for r in payload.get("records", []) if not r.get("deleted")]


def _loadorder_entries(lo_path: Path) -> tuple[str | None, list[str]]:
    if not lo_path.is_file():
        return None, []
    active_plugin: str | None = None
    entries: list[str] = []
    cur_path: str | None = None
    cur_enabled = True
    for raw in lo_path.read_text(encoding="utf-8").splitlines():
        s = raw.split("#", 1)[0].strip()
        if not s:
            continue
        if s.startswith("active_plugin:"):
            active_plugin = str(_parse_scalar_or_vec(s.split(":", 1)[1]) or "").strip() or None
        elif s.startswith("- path:"):
            if cur_path and cur_enabled:
                entries.append(cur_path)
            cur_path = str(_parse_scalar_or_vec(s.split(":", 1)[1]) or "")
            cur_enabled = True
        elif s.startswith("enabled:") and cur_path is not None:
            cur_enabled = bool(_parse_scalar_or_vec(s.split(":", 1)[1]))
    if cur_path and cur_enabled:
        entries.append(cur_path)
    return active_plugin, entries


def _effective_loadorder_path(repo_root: Path) -> Path:
    user_lo = repo_root / "data" / "oasis" / "plugins" / "loadorder.yaml"
    if user_lo.is_file():
        return user_lo
    return repo_root / "packages" / "oasis" / "plugins" / "loadorder.yaml"


def _enabled_plugin_paths(repo_root: Path) -> list[Path]:
    pkg_plugins = repo_root / "packages" / "oasis" / "plugins"
    user_plugins = repo_root / "data" / "oasis" / "plugins"
    _, names = _loadorder_entries(_effective_loadorder_path(repo_root))
    if not names:
        names = ["core.oesm", "sanctuary.oesp"]
    out: list[Path] = []
    for folder in names:
        for root in (pkg_plugins, user_plugins):
            cand = root / folder
            if cand.is_dir():
                out.append(cand)
    return out


def resolve_active_plugin_dir(repo_root: Path, blend_filepath: str = "") -> Path:
    """Resolve the plugin folder owning `blend_filepath`, or writable `data/oasis/plugins/<active_plugin>`."""
    pkg_plugins = repo_root / "packages" / "oasis" / "plugins"
    user_plugins = repo_root / "data" / "oasis" / "plugins"
    if blend_filepath:
        bp = Path(blend_filepath).resolve()
        for root in (user_plugins, pkg_plugins):
            try:
                rel = bp.relative_to(root.resolve())
                if rel.parts and rel.parts[0].endswith((".oesm", ".oesp", ".oesl")):
                    cand = root / rel.parts[0]
                    if cand.is_dir():
                        return cand
            except ValueError:
                pass
    active_plugin, names = _loadorder_entries(_effective_loadorder_path(repo_root))
    if not active_plugin:
        non_core = [n for n in names if not n.endswith(".oesm")]
        active_plugin = non_core[-1] if non_core else (names[-1] if names else "sanctuary.oesp")
    target = user_plugins / active_plugin
    target.mkdir(parents=True, exist_ok=True)
    return target


def resolve_vfs_file(repo_root: Path, virtual_path: str) -> Path | None:
    """Resolve an Oasis virtual asset path against enabled plugins in loadorder.yaml."""
    cleaned = str(virtual_path or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        return None
    parts = cleaned.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        return None
    winner: Path | None = None
    for plugin_dir in _enabled_plugin_paths(repo_root):
        cand = plugin_dir.joinpath(*parts)
        if cand.is_file():
            winner = cand
    return winner


def resolve_skeleton_path(repo_root: Path) -> Path:
    """Resolve humanoid skeleton.glb across the two-tier plugin VFS."""
    found = resolve_vfs_file(repo_root, "meshes/actors/humanoid/skeleton.glb")
    if found is not None:
        return found
    return repo_root / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "skeleton.glb"


def quat_normalize(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """Normalize [x, y, z, w] quaternion."""
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n <= 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return (x / n, y / n, z / n, w / n)


def quat_mul(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Multiply two [x, y, z, w] quaternions (matching oasis_core::skeleton::quat_mul)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_from_axis_angle(axis: tuple[float, float, float], rad: float) -> tuple[float, float, float, float]:
    half = 0.5 * rad
    s = math.sin(half)
    c = math.cos(half)
    return (axis[0] * s, axis[1] * s, axis[2] * s, c)


def quat_from_euler_xyz_deg(deg: tuple[float, float, float] | list[float]) -> tuple[float, float, float, float]:
    """Convert Oasis intrinsic/extrinsic XYZ deg to [x, y, z, w]: qz * qy * qx."""
    qx = quat_from_axis_angle((1.0, 0.0, 0.0), math.radians(deg[0]))
    qy = quat_from_axis_angle((0.0, 1.0, 0.0), math.radians(deg[1]))
    qz = quat_from_axis_angle((0.0, 0.0, 1.0), math.radians(deg[2]))
    return quat_normalize(quat_mul(qz, quat_mul(qy, qx)))


def euler_xyz_deg_from_quat(q: tuple[float, float, float, float]) -> tuple[float, float, float]:
    """Extract XYZ Euler degrees matching q = qz * qy * qx."""
    x, y, z, w = quat_normalize(q)
    # Roll (X)
    sinr_cosp = 2.0 * (w * x + y * z)
    cosr_cosp = 1.0 - 2.0 * (x * x + y * y)
    rx = math.atan2(sinr_cosp, cosr_cosp)
    # Pitch (Y)
    sinp = 2.0 * (w * y - z * x)
    if abs(sinp) >= 1.0:
        ry = math.copysign(math.pi * 0.5, sinp)
    else:
        ry = math.asin(sinp)
    # Yaw (Z)
    siny_cosp = 2.0 * (w * z + x * y)
    cosy_cosp = 1.0 - 2.0 * (y * y + z * z)
    rz = math.atan2(siny_cosp, cosy_cosp)
    return (round(math.degrees(rx), 2), round(math.degrees(ry), 2), round(math.degrees(rz), 2))


def align_quat_hemisphere(
    q: tuple[float, float, float, float],
    prev: tuple[float, float, float, float] | None,
) -> tuple[float, float, float, float]:
    """Ensure dot(q, prev) >= 0 so Blender/Oasis interpolation takes the shortest arc."""
    if prev is None:
        return q
    dot = q[0] * prev[0] + q[1] * prev[1] + q[2] * prev[2] + q[3] * prev[3]
    if dot < 0.0:
        return (-q[0], -q[1], -q[2], -q[3])
    return q


def _parse_inline_kv_list(text: str) -> dict[str, Any]:
    """Parse `{ name: "Root", parent: null, rest_pos: [0.0, 0.0, 0.0] }` or keyframe inline dict."""
    inner = text.strip()
    if inner.startswith("{") and inner.endswith("}"):
        inner = inner[1:-1].strip()
    # Split on commas outside brackets or quotes
    parts: list[str] = []
    depth = 0
    in_quote = False
    cur: list[str] = []
    for ch in inner:
        if ch == '"':
            in_quote = not in_quote
            cur.append(ch)
        elif not in_quote and ch == "[":
            depth += 1
            cur.append(ch)
        elif not in_quote and ch == "]":
            depth -= 1
            cur.append(ch)
        elif not in_quote and depth == 0 and ch == ",":
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())

    out: dict[str, Any] = {}
    for p in parts:
        if ":" not in p:
            continue
        k, v = p.split(":", 1)
        out[k.strip()] = _parse_scalar_or_vec(v.strip())
    return out


def _parse_scalar_or_vec(val: str) -> Any:
    v = val.strip()
    if v in ("null", "~", ""):
        return None
    if v == "true":
        return True
    if v == "false":
        return False
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar_or_vec(item) for item in inner.split(",")]
    try:
        if "." in v or "e" in v or "E" in v:
            return float(v)
        return int(v)
    except ValueError:
        return v


def parse_skeleton_yaml(path: Path) -> list[dict[str, Any]]:
    """Parse humanoid skeleton bones from `skeleton.glb` (or legacy YAML) into ordered bone dicts."""
    if path.suffix.lower() == ".glb":
        anim_io = _import_anim_io()
        return anim_io.load_skeleton_def(lambda _vp: path).get("bones") or []
    bones: list[dict[str, Any]] = []
    in_bones = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line == "bones:":
            in_bones = True
            continue
        if line.startswith("retarget_aliases:"):
            break
        if in_bones and line.startswith("- {"):
            bones.append(_parse_inline_kv_list(line[1:].strip()))
    return bones


def _scan_animation_file(path: Path) -> list[dict[str, Any]]:
    """Scan a single Oasis Animation YAML file for clip headers (fast metadata pass)."""
    clips: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    in_data = False
    in_tracks = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.split("#", 1)[0].strip()
        if not stripped:
            continue
        if stripped.startswith("- record_type:") or stripped.startswith("record_type:"):
            if cur and cur.get("clip_name"):
                clips.append(cur)
            cur = {
                "editor_id": "",
                "override": "",
                "clip_name": "",
                "category": "Custom",
                "duration_s": 1.0,
                "looping": True,
                "full_body": True,
                "source_path": str(path),
            }
            in_data = False
            in_tracks = False
            continue
        if cur is None:
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= 2 and stripped.startswith("editor_id:"):
            cur["editor_id"] = str(_parse_scalar_or_vec(stripped.split(":", 1)[1]))
        elif indent <= 2 and stripped.startswith("override:"):
            cur["override"] = str(_parse_scalar_or_vec(stripped.split(":", 1)[1]))
        elif stripped == "data:":
            in_data = True
            in_tracks = False
        elif in_data and stripped == "tracks:":
            in_tracks = True
        elif in_data and not in_tracks and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            if k in ("clip_name", "category", "duration_s", "looping", "full_body"):
                cur[k] = _parse_scalar_or_vec(v)
    if cur and cur.get("clip_name"):
        clips.append(cur)
    return clips


def list_animation_clips(plugins_dir: Path) -> list[dict[str, Any]]:
    """List available Oasis animation clips from world.opak (falling back to YAML scan)."""
    repo_root = plugins_dir.parents[2]
    records = read_opak_records(repo_root)
    if records:
        clips: list[dict[str, Any]] = []
        for rec in records:
            if rec.get("record_type") != "Animation":
                continue
            d = rec.get("data") or {}
            cname = str(d.get("clip_name") or "").strip()
            if not cname:
                continue
            clips.append(
                {
                    "editor_id": str(rec.get("editor_id") or ""),
                    "defining_plugin": str(rec.get("defining_plugin") or "core"),
                    "winning_plugin": str(rec.get("winning_plugin") or "core"),
                    "clip_name": cname,
                    "category": str(d.get("category") or "Custom"),
                    "duration_s": float(d.get("duration_s") or 1.0),
                    "looping": bool(d.get("looping", True)),
                    "full_body": bool(d.get("full_body", True)),
                    "preview_weapon": d.get("preview_weapon"),
                }
            )
        if clips:
            return sorted(clips, key=lambda d: (str(d.get("category", "")), str(d["clip_name"])))

    by_name: dict[str, dict[str, Any]] = {}
    search_dirs = [p / "records" / "animations" for p in _enabled_plugin_paths(repo_root)]
    for anim_dir in search_dirs:
        if not anim_dir.is_dir():
            continue
        for yml in sorted(anim_dir.glob("*.yaml")):
            if yml.name == "replacer_rules.yaml":
                continue
            for c in _scan_animation_file(yml):
                key = str(c["clip_name"])
                if key in by_name and c.get("override"):
                    merged = dict(by_name[key])
                    merged.update({k: v for k, v in c.items() if v not in ("", None)})
                    merged["source_path"] = c["source_path"]
                    by_name[key] = merged
                else:
                    by_name[key] = c
    return sorted(by_name.values(), key=lambda d: (str(d.get("category", "")), str(d["clip_name"])))


def load_animation_clip_resolved(repo_root: Path, clip_or_editor_id: str) -> dict[str, Any]:
    """Load resolved Animation Form from world.opak (or YAML fallback), including external clip_path tracks."""
    records = read_opak_records(repo_root)
    if records:
        target = next(
            (
                r
                for r in records
                if r.get("record_type") == "Animation"
                and (
                    r.get("editor_id") == clip_or_editor_id
                    or (r.get("data") or {}).get("clip_name") == clip_or_editor_id
                )
            ),
            None,
        )
        if target is not None:
            anim_io = _import_anim_io(repo_root)
            resolved = anim_io.read_animation_form_tracks(target, lambda vp: resolve_vfs_file(repo_root, vp))
            return {
                "editor_id": str(target.get("editor_id") or ""),
                "defining_plugin": str(target.get("defining_plugin") or "core"),
                "winning_plugin": str(target.get("winning_plugin") or "core"),
                "clip_name": str(resolved.get("clip_name") or clip_or_editor_id),
                "category": str(resolved.get("category") or "Custom"),
                "duration_s": float(resolved.get("duration_s") or 1.0),
                "looping": bool(resolved.get("looping", True)),
                "full_body": bool(resolved.get("full_body", True)),
                "preview_weapon": resolved.get("preview_weapon"),
                "clip_path": resolved.get("clip_path"),
                "tracks": resolved.get("tracks") or {},
            }
    plugins_dir = repo_root / "packages" / "oasis" / "plugins"
    clips = {c["clip_name"]: c for c in list_animation_clips(plugins_dir)}
    meta = clips.get(clip_or_editor_id)
    if meta and meta.get("source_path"):
        return load_animation_clip(Path(meta["source_path"]), meta["clip_name"])
    raise ValueError(f"Clip '{clip_or_editor_id}' not found")


def resolve_preview_weapon_spec(repo_root: Path, preview_weapon_id: str, clip_name: str) -> dict[str, Any] | None:
    """Resolve Item + equip-weapon script params + attachment transform for preview_weapon_id from world.opak."""
    if not preview_weapon_id:
        return None
    records = read_opak_records(repo_root)
    if not records:
        return None
    by_id = {r.get("editor_id"): r for r in records if r.get("editor_id")}
    weap_rec = by_id.get(preview_weapon_id)
    if not weap_rec or weap_rec.get("record_type") != "Item":
        return None
    weap_data = weap_rec.get("data") or {}
    mesh_vpath = weap_data.get("mesh_path")
    if not isinstance(mesh_vpath, str) or not mesh_vpath:
        return None
    mesh_disk_path = resolve_vfs_file(repo_root, mesh_vpath)
    if mesh_disk_path is None or not mesh_disk_path.is_file():
        return None

    pickup_act: dict[str, Any] = {}
    activator_editor_id = ""
    equip_script_id = ""
    for att in weap_data.get("activators") or []:
        act_rec = by_id.get(att.get("activator"))
        act_data = (act_rec.get("data") or {}) if act_rec else {}
        merged = dict(act_data)
        merged.update(att)
        kind = att.get("kind") or att.get("activator_kind") or act_data.get("activator_kind")
        if kind == "pickup":
            pickup_act = merged
            activator_editor_id = str(att.get("activator") or "").strip()
            break
    if not pickup_act:
        for sc in weap_data.get("scripts") or []:
            if sc.get("id") == "sanctuary:equip_weapon":
                pickup_act = dict(sc.get("params") or {})
                equip_script_id = str(sc.get("id") or "").strip()
                break

    weapon_class = str(pickup_act.get("weapon_class") or "")
    equip_slot = str(pickup_act.get("equip_slot") or "")
    is_shield = weapon_class == "shield"
    use_left_hand = ("_lh_" in clip_name) or (weapon_class == "bow") or is_shield or (equip_slot == "left_hand")
    mirror_grip_yz = bool(use_left_hand and weapon_class != "bow" and not is_shield)
    attach_bone = "ShieldNode.L" if is_shield else ("EquipNode.L" if use_left_hand else "EquipNode.R")
    legacy_arm_offset = (
        [0.055, -0.13, 0.0]
        if is_shield
        else [0.0, 0.0, 0.0]
    )
    arm_offset = [float(v) for v in (pickup_act.get("attach_offset") or legacy_arm_offset)]
    a_deg = pickup_act.get("attach_euler_deg") or [0.0, 0.0, 0.0]
    attach_euler_deg = [float(a_deg[0]), float(a_deg[1]), float(a_deg[2])]
    g_deg = pickup_act.get("grip_euler_deg") or [90.0, 0.0, 0.0]
    grip_euler_deg = (
        [float(g_deg[0]), -float(g_deg[1]), -float(g_deg[2])]
        if mirror_grip_yz
        else [float(g_deg[0]), float(g_deg[1]), float(g_deg[2])]
    )
    g_off = pickup_act.get("offset") or [0.0, -0.22, 0.0]
    grip_offset = [float(g_off[0]), float(g_off[1]), float(g_off[2])]

    color_rgba = [0.68, 0.56, 0.34, 1.0]
    parts = weap_data.get("parts") or {}
    if isinstance(parts, dict):
        for part in parts.values():
            pigment = (part or {}).get("pigment_rgb") if isinstance(part, dict) else None
            if isinstance(pigment, (list, tuple)) and len(pigment) >= 3:
                color_rgba = [float(pigment[0]), float(pigment[1]), float(pigment[2]), 1.0]
                break

    return {
        "editor_id": preview_weapon_id,
        "activator_editor_id": activator_editor_id,
        "equip_script_id": equip_script_id,
        "mesh_disk_path": mesh_disk_path,
        "attach_bone": attach_bone,
        "arm_offset": arm_offset,
        "attach_euler_deg": attach_euler_deg,
        "grip_euler_deg": grip_euler_deg,
        "mirror_grip_yz": mirror_grip_yz,
        "grip_offset": grip_offset,
        "color_rgba": color_rgba,
    }


def load_animation_clip(source_path: Path, target_clip_name: str) -> dict[str, Any]:
    """Load full bone tracks for `target_clip_name` from an Oasis Animation YAML file."""
    lines = source_path.read_text(encoding="utf-8").splitlines()
    cur: dict[str, Any] | None = None
    in_data = False
    in_tracks = False
    cur_bone: str | None = None

    for raw in lines:
        stripped = raw.split("#", 1)[0].strip()
        if not stripped:
            continue
        if stripped.startswith("- record_type:") or stripped.startswith("record_type:"):
            if cur and cur.get("clip_name") == target_clip_name:
                return cur
            cur = {
                "editor_id": "",
                "override": "",
                "clip_name": "",
                "category": "Custom",
                "duration_s": 1.0,
                "looping": True,
                "full_body": True,
                "tracks": {},
            }
            in_data = False
            in_tracks = False
            cur_bone = None
            continue
        if cur is None:
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= 2 and stripped.startswith("editor_id:"):
            cur["editor_id"] = str(_parse_scalar_or_vec(stripped.split(":", 1)[1]))
        elif indent <= 2 and stripped.startswith("override:"):
            cur["override"] = str(_parse_scalar_or_vec(stripped.split(":", 1)[1]))
        elif stripped == "data:":
            in_data = True
            in_tracks = False
        elif in_data and stripped == "tracks:":
            in_tracks = True
        elif in_data and not in_tracks and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            if k in ("clip_name", "category", "duration_s", "looping", "full_body"):
                cur[k] = _parse_scalar_or_vec(v)
        elif in_tracks:
            if not stripped.startswith("- ") and stripped.endswith(":"):
                cur_bone = stripped[:-1].strip().strip('"').strip("'")
                cur["tracks"].setdefault(cur_bone, [])
            elif stripped.startswith("- {") and cur_bone is not None:
                kf = _parse_inline_kv_list(stripped[1:].strip())
                cur["tracks"][cur_bone].append(kf)

    if cur and cur.get("clip_name") == target_clip_name:
        return cur
    raise ValueError(f"Clip '{target_clip_name}' not found in {source_path}")


def validate_clip_sanity(tracks: dict[str, list[dict[str, Any]]], clip_name: str) -> list[str]:
    """Return human-readable warnings if Pelvis flips upside down or values are non-finite."""
    warnings: list[str] = []
    pelvis = tracks.get("Pelvis", [])
    is_swim = clip_name.startswith("paddle_") or clip_name.startswith("rise_")
    for i, kf in enumerate(pelvis):
        q = kf.get("rot_quat")
        if q is None:
            q = quat_from_euler_xyz_deg(kf.get("rot_deg", [0.0, 0.0, 0.0]))
        x, y, z, w = quat_normalize(tuple(float(v) for v in q))  # type: ignore[arg-type]
        if any(not math.isfinite(v) for v in (x, y, z, w)):
            warnings.append(f"Pelvis keyframe {i} has NaN/Inf quaternion")
            continue
        up_y = 1.0 - 2.0 * (x * x + z * z)
        if not is_swim and up_y < 0.70:
            warnings.append(f"Pelvis keyframe {i} (t={kf.get('time_s', 0):.3f}s) tilts severely (up_y={up_y:.2f})")
    return warnings


def write_animation_override_yaml(
    out_path: Path,
    clip_meta: dict[str, Any],
    tracks: dict[str, list[dict[str, Any]]],
    is_override: bool = True,
    repo_root: Path | None = None,
) -> None:
    """Write an Animation `.glb` clip + lightweight YAML record pointing to `animations/<clip_name>.glb`."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    target_id = clip_meta.get("override") or clip_meta.get("editor_id") or f"core:anim_{clip_meta['clip_name']}"
    clip_name = str(clip_meta["clip_name"])
    clip_vpath = f"animations/{clip_name}.glb"
    plugin_dir = out_path.parents[2]
    resolved_repo = repo_root or Path(__file__).resolve().parents[4]
    anim_io = _import_anim_io(resolved_repo)
    glb_bytes = anim_io.export_rigged_animation_glb_bytes(
        {
            "editor_id": target_id,
            "data": {
                "clip_name": clip_name,
                "category": clip_meta.get("category", "Locomotion"),
                "duration_s": float(clip_meta["duration_s"]),
                "looping": bool(clip_meta.get("looping", True)),
                "full_body": bool(clip_meta.get("full_body", True)),
                "preview_weapon": clip_meta.get("preview_weapon"),
                "clip_path": clip_vpath,
                "tracks": tracks,
            },
        },
        lambda vp: resolve_vfs_file(resolved_repo, vp),
    )
    glb_out = plugin_dir / "animations" / f"{clip_name}.glb"
    glb_out.parent.mkdir(parents=True, exist_ok=True)
    glb_tmp = glb_out.with_suffix(".glb.tmp")
    glb_tmp.write_bytes(glb_bytes)
    glb_tmp.replace(glb_out)

    lines: list[str] = []
    if is_override:
        lines.append('record_type: "Animation"')
        lines.append(f'override: "{target_id}"')
    else:
        lines.append('- record_type: "Animation"')
        lines.append("  local_id: 0x000790")
        lines.append(f'  editor_id: "{target_id}"')
    prefix = "  " if is_override else "    "
    lines.append("data:" if is_override else "  data:")
    lines.append(f'{prefix}clip_name: "{clip_name}"')
    lines.append(f'{prefix}category: "{clip_meta.get("category", "Locomotion")}"')
    lines.append(f'{prefix}duration_s: {float(clip_meta["duration_s"]):.4f}')
    lines.append(f'{prefix}looping: {"true" if clip_meta.get("looping", True) else "false"}')
    lines.append(f'{prefix}full_body: {"true" if clip_meta.get("full_body", True) else "false"}')
    pw = str(clip_meta.get("preview_weapon") or "").strip()
    if pw:
        lines.append(f'{prefix}preview_weapon: "{pw}"')
    lines.append(f'{prefix}clip_path: "{clip_vpath}"')
    temp_path = out_path.with_suffix(f"{out_path.suffix}.tmp")
    temp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temp_path.replace(out_path)


def _yaml_scalar(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_yaml_scalar(x) for x in v) + "]"
    return f'"{v}"'


def _resolve_target_plugin_dir(repo_root: Path, plugin_dir: Path | None = None, blend_filepath: str = "") -> Path:
    if plugin_dir is not None:
        return Path(plugin_dir)
    return resolve_active_plugin_dir(repo_root, blend_filepath)


def _plugin_manifest_id(plugin_dir: Path) -> str:
    mpath = plugin_dir / "plugin.yaml"
    if mpath.is_file():
        for raw in mpath.read_text(encoding="utf-8").splitlines():
            s = raw.split("#", 1)[0].strip()
            if s.startswith("id:"):
                return str(_parse_scalar_or_vec(s.split(":", 1)[1]) or "").strip()
    return plugin_dir.stem


def write_weapon_grip_override(
    repo_root: Path,
    weapon_editor_id: str,
    equip_script_id: str,
    attach_offset: list[float],
    grip_euler_deg: list[float],
    plugin_dir: Path | None = None,
) -> Path:
    """Write an Item override or in-place update in the active/owning plugin patching equip script params."""
    clean_weapon = str(weapon_editor_id or "").strip()
    clean_script = str(equip_script_id or "").strip()
    if not clean_weapon or not clean_script:
        raise ValueError("weapon_editor_id and equip_script_id must not be empty")
    return write_activator_script_override(
        repo_root,
        clean_weapon,
        clean_script,
        attach_offset,
        grip_euler_deg,
        plugin_dir=plugin_dir,
    )


def write_activator_script_override(
    repo_root: Path,
    target_editor_id: str,
    script_id: str,
    attach_offset: list[float],
    grip_euler_deg: list[float],
    plugin_dir: Path | None = None,
) -> Path:
    """Write an Item override in the active/target plugin patching an on-item equip script's grip params."""
    clean_target = str(target_editor_id or "").strip()
    clean_script = str(script_id or "").strip()
    if not clean_target or not clean_script:
        raise ValueError("target_editor_id and script_id must not be empty")
    obj_rec = next((r for r in read_opak_records(repo_root) if r.get("editor_id") == clean_target), None)
    if not obj_rec:
        raise ValueError(f"Object '{clean_target}' not found in world.opak")
    scripts = (obj_rec.get("data") or {}).get("scripts") or []
    target = next((sc for sc in scripts if sc.get("id") == clean_script), None)
    if target is None:
        raise ValueError(f"Script '{clean_script}' not found on Object '{clean_target}'")
    params = dict(target.get("params") or {})
    off = [round(float(v), 4) for v in attach_offset[:3]]
    deg = [round(float(v), 2) for v in grip_euler_deg[:3]]
    params["attach_offset"] = off
    params["grip_euler_deg"] = deg

    out_scripts = []
    for sc in scripts:
        if sc.get("id") == clean_script:
            out_scripts.append({"id": clean_script, "params": params})
        else:
            out_scripts.append({"id": sc.get("id"), "params": dict(sc.get("params") or {})})

    target_dir = _resolve_target_plugin_dir(repo_root, plugin_dir)
    out_path = target_dir / "records" / "items" / f"{safe_file_stem(clean_target)}.yaml"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        'record_type: "Item"',
        f'override: "{clean_target}"',
        "data:",
        "  scripts:",
    ]
    for sc in out_scripts:
        lines.append(f'    - id: "{sc["id"]}"')
        lines.append("      params:")
        for k, v in sc["params"].items():
            lines.append(f"        {k}: {_yaml_scalar(v)}")
    temp_path = out_path.with_suffix(f"{out_path.suffix}.tmp")
    temp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temp_path.replace(out_path)
    return out_path
