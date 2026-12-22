"""3D Asset Forge & Blender (Oasis Studio) bridge for Oasis Builder."""

from __future__ import annotations

import base64
import copy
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
_ALLOWED_IMPORT_CLASSES = {"Furniture", "Prefab", "Weapon", "Armor", "Activator"}


def detect_dcc_executable() -> Path | None:
    """Finds Blender executable via env override, PATH, or standard install paths."""
    for env_key in ("OASIS_DCC_EXE", "BLENDER_EXE"):
        val = os.getenv(env_key, "").strip()
        if val and Path(val).is_file():
            return Path(val)

    found = shutil.which("blender")
    if found and Path(found).is_file():
        return Path(found)

    if os.name != "nt":
        for cand in (
            Path("/usr/bin/blender"),
            Path("/snap/bin/blender"),
            Path("/var/lib/flatpak/exports/bin/org.blender.Blender"),
            Path.home() / ".local/bin/blender",
        ):
            if cand.is_file():
                return cand
        return None

    patterns = [
        (Path("C:/Program Files/Blender Foundation"), "Blender */blender.exe"),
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


def _parse_glb_chunks(raw: bytes) -> tuple[dict[str, Any], bytes]:
    """Validate glTF 2.0 binary header and return `(gltf_dict, bin_bytes)`."""
    if len(raw) < 28:
        raise ValueError("Invalid .glb: file too short")
    magic, version, total_len = struct.unpack_from("<3I", raw, 0)
    if magic != _GLB_MAGIC or version != 2:
        raise ValueError(f"Invalid .glb header: magic=0x{magic:x} version={version}")
    if total_len > len(raw):
        raise ValueError("Truncated .glb binary")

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

    if not gltf or not bin_bytes:
        raise ValueError(".glb missing JSON or BIN chunk")
    return gltf, bin_bytes


def _pack_glb(gltf: dict[str, Any], bin_bytes: bytes) -> bytes:
    """Serialize glTF dict + BIN payload into a 4-byte-aligned GLB 2.0 byte buffer."""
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
    return bytes(out)


def _mat4_mul(a: list[float], b: list[float]) -> list[float]:
    """Multiply two column-major 4x4 matrices."""
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            out[col * 4 + row] = sum(a[k * 4 + row] * b[col * 4 + k] for k in range(4))
    return out


def _node_local_mat4(node: dict[str, Any]) -> list[float]:
    """Return column-major 4x4 local transform for a glTF node."""
    mat = node.get("matrix")
    if isinstance(mat, list) and len(mat) == 16:
        return [float(v) for v in mat]
    tx, ty, tz = [float(v) for v in (node.get("translation") or (0.0, 0.0, 0.0))[:3]]
    qx, qy, qz, qw = [float(v) for v in (node.get("rotation") or (0.0, 0.0, 0.0, 1.0))[:4]]
    sx, sy, sz = [float(v) for v in (node.get("scale") or (1.0, 1.0, 1.0))[:3]]

    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz
    return [
        (1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy + wz)) * sx, (2.0 * (xz - wy)) * sx, 0.0,
        (2.0 * (xy - wz)) * sy, (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz + wx)) * sy, 0.0,
        (2.0 * (xz + wy)) * sz, (2.0 * (yz - wx)) * sz, (1.0 - 2.0 * (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _transform_point(m: list[float], p: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def _transform_dir(m: list[float], d: tuple[float, float, float]) -> tuple[float, float, float]:
    import math

    x, y, z = d
    nx = m[0] * x + m[4] * y + m[8] * z
    ny = m[1] * x + m[5] * y + m[9] * z
    nz = m[2] * x + m[6] * y + m[10] * z
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length <= 1e-12:
        return (0.0, 1.0, 0.0)
    return (nx / length, ny / length, nz / length)


def _collect_mesh_instances(gltf: dict[str, Any]) -> list[tuple[int, list[float]]]:
    """Return `[(mesh_idx, world_mat4), ...]` walking scenes/nodes, or identity if unreferenced."""
    identity = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    nodes = gltf.get("nodes") or []
    meshes = gltf.get("meshes") or []
    if not nodes:
        return [(idx, identity) for idx in range(len(meshes))]

    child_set = {c for n in nodes for c in (n.get("children") or []) if isinstance(c, int)}
    roots: list[int] = []
    scenes = gltf.get("scenes") or []
    scene_idx = int(gltf.get("scene") or 0)
    if scenes and 0 <= scene_idx < len(scenes):
        roots = [r for r in (scenes[scene_idx].get("nodes") or []) if isinstance(r, int)]
    if not roots:
        roots = [i for i in range(len(nodes)) if i not in child_set] or list(range(len(nodes)))

    instances: list[tuple[int, list[float]]] = []
    seen_meshes: set[int] = set()

    def _walk(node_idx: int, parent_m: list[float]) -> None:
        if not (0 <= node_idx < len(nodes)):
            return
        node = nodes[node_idx]
        world_m = _mat4_mul(parent_m, _node_local_mat4(node))
        mesh_idx = node.get("mesh")
        if isinstance(mesh_idx, int) and 0 <= mesh_idx < len(meshes):
            instances.append((mesh_idx, world_m))
            seen_meshes.add(mesh_idx)
        for child in node.get("children") or []:
            if isinstance(child, int):
                _walk(child, world_m)

    for r in roots:
        _walk(r, identity)
    for idx in range(len(meshes)):
        if idx not in seen_meshes:
            instances.append((idx, identity))
    return instances


def _strip_blender_suffix(name: str) -> str:
    cleaned = str(name or "").strip()
    if "." in cleaned:
        stem, suffix = cleaned.rsplit(".", 1)
        if stem and len(suffix) == 3 and suffix.isdigit():
            return stem
    return cleaned


def _read_accessor_slice(
    gltf: dict[str, Any], bin_bytes: bytes, acc_idx: int
) -> tuple[dict[str, Any], memoryview, int]:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    b_off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    comp_sizes = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
    type_counts = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
    elem_size = comp_sizes[int(acc["componentType"])] * type_counts[str(acc["type"])]
    stride = int(bv.get("byteStride") or elem_size)
    return acc, memoryview(bin_bytes)[b_off:], stride


def validate_glb_bytes(raw: bytes) -> tuple[int, list[float]]:
    """Validates binary glTF 2.0 header + POSITION/indices and returns (vertex_count, [dx, dy, dz])."""
    info = inspect_glb_bytes(raw)
    return int(info["vertex_count"]), list(info["dimensions_m"])


def inspect_glb_bytes(raw: bytes) -> dict[str, Any]:
    """Return compact structural metadata (counts, bounds, parts, nodes, meshes, materials) for a .glb."""
    gltf, bin_bytes = _parse_glb_chunks(raw)
    meshes = gltf.get("meshes") or []
    if not meshes or not meshes[0].get("primitives"):
        raise ValueError(".glb contains no mesh primitives")

    total_verts = 0
    has_uvs = False
    min_pt = [float("inf"), float("inf"), float("inf")]
    max_pt = [float("-inf"), float("-inf"), float("-inf")]
    for mesh_idx, world_m in _collect_mesh_instances(gltf):
        for prim in meshes[mesh_idx].get("primitives") or []:
            attrs = prim.get("attributes") or {}
            if "TEXCOORD_0" in attrs:
                has_uvs = True
            pos_idx = attrs.get("POSITION")
            if pos_idx is None:
                continue
            acc, view, stride = _read_accessor_slice(gltf, bin_bytes, pos_idx)
            nv = int(acc["count"])
            total_verts += nv
            for i in range(nv):
                px, py, pz = _transform_point(world_m, struct.unpack_from("<3f", view, i * stride))
                if px < min_pt[0]:
                    min_pt[0] = px
                if py < min_pt[1]:
                    min_pt[1] = py
                if pz < min_pt[2]:
                    min_pt[2] = pz
                if px > max_pt[0]:
                    max_pt[0] = px
                if py > max_pt[1]:
                    max_pt[1] = py
                if pz > max_pt[2]:
                    max_pt[2] = pz

    if total_verts <= 0:
        raise ValueError(".glb has 0 vertices")

    bounds_min = [round(v, 4) for v in min_pt]
    bounds_max = [round(v, 4) for v in max_pt]
    dims = [
        round(max(0.05, max_pt[0] - min_pt[0]), 3),
        round(max(0.05, max_pt[1] - min_pt[1]), 3),
        round(max(0.05, max_pt[2] - min_pt[2]), 3),
    ]
    raw_part_name = meshes[0]["primitives"][0].get("name")
    parsed_parts: list[Any] = []
    if isinstance(raw_part_name, str) and raw_part_name.strip().startswith("["):
        try:
            cand_parts = json.loads(raw_part_name)
            if isinstance(cand_parts, list):
                parsed_parts = cand_parts
        except Exception:
            parsed_parts = []

    embedded_slots = _detect_glb_texture_slots(gltf)
    first_mesh = meshes[0]
    first_prim_targets = first_mesh["primitives"][0].get("targets") or []
    target_names = list((first_mesh.get("extras") or {}).get("targetNames") or [])
    if not target_names and first_prim_targets:
        target_names = [f"target_{i}" for i in range(len(first_prim_targets))]
    mesh_weights = list(first_mesh.get("weights") or [])
    missing_byte_offset_views = sum(
        1 for bv in (gltf.get("bufferViews") or []) if "byteOffset" not in bv
    )
    return {
        "size_bytes": len(raw),
        "vertex_count": total_verts,
        "dimensions_m": dims,
        "bounds_min": bounds_min,
        "bounds_max": bounds_max,
        "grounded_y": abs(bounds_min[1]) <= 0.015,
        "has_uvs": has_uvs,
        "embedded_textures": embedded_slots,
        "mesh_count": len(meshes),
        "primitive_count": sum(len(m.get("primitives") or []) for m in meshes),
        "missing_byte_offset_views": missing_byte_offset_views,
        "morph_targets": target_names,
        "weights": mesh_weights,
        "parts": parsed_parts,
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
            for m in meshes[:64]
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


def _read_accessor_tuples(
    gltf: dict[str, Any], bin_bytes: bytes, acc_idx: int
) -> list[tuple[Any, ...]]:
    """Read a glTF accessor into a list of tuples, supporting stride, sparse, and normalized ints."""
    acc = gltf["accessors"][acc_idx]
    comp = int(acc["componentType"])
    acc_type = str(acc["type"])
    count = int(acc["count"])
    comp_fmt = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}[comp]
    comp_size = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}[comp]
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[acc_type]
    fmt = "<" + comp_fmt * width
    elem_size = comp_size * width
    if count <= 0:
        return []

    if acc.get("bufferView") is not None:
        _, view, stride = _read_accessor_slice(gltf, bin_bytes, acc_idx)
        rows = [struct.unpack_from(fmt, view, i * stride) for i in range(count)]
    else:
        zero = 0.0 if comp == 5126 else 0
        rows = [tuple([zero] * width) for _ in range(count)]

    sparse = acc.get("sparse")
    if isinstance(sparse, dict):
        sp_count = int(sparse.get("count") or 0)
        if sp_count > 0:
            bvs = gltf["bufferViews"]
            sp_idx_def = sparse["indices"]
            idx_bv = bvs[int(sp_idx_def["bufferView"])]
            idx_off = int(idx_bv.get("byteOffset", 0)) + int(sp_idx_def.get("byteOffset", 0))
            idx_comp = int(sp_idx_def["componentType"])
            idx_fmt = "<" + {5121: "B", 5123: "H", 5125: "I"}[idx_comp]
            idx_step = {5121: 1, 5123: 2, 5125: 4}[idx_comp]

            sp_val_def = sparse["values"]
            val_bv = bvs[int(sp_val_def["bufferView"])]
            val_off = int(val_bv.get("byteOffset", 0)) + int(sp_val_def.get("byteOffset", 0))
            for k in range(sp_count):
                t_idx = struct.unpack_from(idx_fmt, bin_bytes, idx_off + k * idx_step)[0]
                if 0 <= t_idx < count:
                    rows[t_idx] = struct.unpack_from(fmt, bin_bytes, val_off + k * elem_size)

    if acc.get("normalized") and comp != 5126:
        if comp == 5121:
            rows = [tuple(float(v) / 255.0 for v in r) for r in rows]
        elif comp == 5123:
            rows = [tuple(float(v) / 65535.0 for v in r) for r in rows]
        elif comp == 5120:
            rows = [tuple(max(float(v) / 127.0, -1.0) for v in r) for r in rows]
        elif comp == 5122:
            rows = [tuple(max(float(v) / 32767.0, -1.0) for v in r) for r in rows]
    return rows


def _transform_delta(m: list[float], d: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = d
    return (
        m[0] * x + m[4] * y + m[8] * z,
        m[1] * x + m[5] * y + m[9] * z,
        m[2] * x + m[6] * y + m[10] * z,
    )


def prepare_oasis_glb_bytes(
    raw: bytes,
    *,
    ground_y: bool = True,
) -> tuple[bytes, int, list[float], list[dict[str, Any]]]:
    """Merge multi-mesh/material GLB into one Oasis primitive preserving morph targets and skinning."""
    gltf, bin_bytes = _parse_glb_chunks(raw)
    meshes = gltf.get("meshes") or []
    if not meshes or not meshes[0].get("primitives"):
        raise ValueError(".glb contains no mesh primitives")

    materials = gltf.get("materials") or []
    instances = _collect_mesh_instances(gltf)
    src_skins = gltf.get("skins") or []
    has_any_skin_attr = any(
        "JOINTS_0" in (prim.get("attributes") or {}) and "WEIGHTS_0" in (prim.get("attributes") or {})
        for mesh_idx, _ in instances
        for prim in (meshes[mesh_idx].get("primitives") or [])
    )
    is_skinned = bool(src_skins) or has_any_skin_attr
    effective_ground_y = bool(ground_y) and not is_skinned

    morph_names: list[str] = []
    has_any_norm_deltas = False
    for mesh_idx, _ in instances:
        mesh = meshes[mesh_idx]
        m_names = list((mesh.get("extras") or {}).get("targetNames") or [])
        for prim in mesh.get("primitives") or []:
            for ti, tmap in enumerate(prim.get("targets") or []):
                if "POSITION" not in tmap:
                    continue
                tname = m_names[ti] if ti < len(m_names) else f"target_{ti}"
                if tname not in morph_names:
                    morph_names.append(tname)
                if "NORMAL" in tmap:
                    has_any_norm_deltas = True

    all_pos: list[tuple[float, float, float]] = []
    all_norm: list[tuple[float, float, float]] = []
    all_tan: list[tuple[float, float, float, float]] = []
    all_uv: list[tuple[float, float]] = []
    all_joints: list[tuple[int, int, int, int]] = []
    all_weights: list[tuple[float, float, float, float]] = []
    all_indices: list[int] = []
    all_morph_pos: dict[str, list[tuple[float, float, float]]] = {n: [] for n in morph_names}
    all_morph_norm: dict[str, list[tuple[float, float, float]]] = (
        {n: [] for n in morph_names} if has_any_norm_deltas else {}
    )
    parts: list[dict[str, Any]] = []

    has_any_norm = False
    has_all_tan = True
    has_any_uv = False
    has_any_skin = False
    prim_records: list[tuple[str, int, int, int, int]] = []

    for mesh_idx, world_m in instances:
        mesh = meshes[mesh_idx]
        mesh_name = _strip_blender_suffix(str(mesh.get("name") or ""))
        m_names = list((mesh.get("extras") or {}).get("targetNames") or [])
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            pos_idx = attrs.get("POSITION")
            if pos_idx is None:
                continue
            pos_rows = _read_accessor_tuples(gltf, bin_bytes, int(pos_idx))
            nv = len(pos_rows)
            if nv <= 0:
                continue

            vert_base = len(all_pos)
            if is_skinned:
                all_pos.extend((float(p[0]), float(p[1]), float(p[2])) for p in pos_rows)
            else:
                all_pos.extend(_transform_point(world_m, (float(p[0]), float(p[1]), float(p[2]))) for p in pos_rows)

            if "NORMAL" in attrs:
                has_any_norm = True
                n_rows = _read_accessor_tuples(gltf, bin_bytes, int(attrs["NORMAL"]))
                if is_skinned:
                    all_norm.extend((float(n[0]), float(n[1]), float(n[2])) for n in n_rows)
                else:
                    all_norm.extend(_transform_dir(world_m, (float(n[0]), float(n[1]), float(n[2]))) for n in n_rows)
            else:
                all_norm.extend([(0.0, 1.0, 0.0)] * nv)

            if "TANGENT" in attrs:
                t_rows = _read_accessor_tuples(gltf, bin_bytes, int(attrs["TANGENT"]))
                for tx, ty, tz, tw in t_rows:
                    if is_skinned:
                        all_tan.append((float(tx), float(ty), float(tz), float(tw)))
                    else:
                        rx, ry, rz = _transform_dir(world_m, (float(tx), float(ty), float(tz)))
                        all_tan.append((rx, ry, rz, float(tw)))
            else:
                has_all_tan = False

            if "TEXCOORD_0" in attrs:
                has_any_uv = True
                u_rows = _read_accessor_tuples(gltf, bin_bytes, int(attrs["TEXCOORD_0"]))
                all_uv.extend((float(u[0]), float(u[1])) for u in u_rows)
            else:
                all_uv.extend([(0.0, 0.0)] * nv)

            if "JOINTS_0" in attrs and "WEIGHTS_0" in attrs:
                has_any_skin = True
                j_rows = _read_accessor_tuples(gltf, bin_bytes, int(attrs["JOINTS_0"]))
                w_rows = _read_accessor_tuples(gltf, bin_bytes, int(attrs["WEIGHTS_0"]))
                all_joints.extend((int(j[0]), int(j[1]), int(j[2]), int(j[3])) for j in j_rows)
                all_weights.extend((float(w[0]), float(w[1]), float(w[2]), float(w[3])) for w in w_rows)
            else:
                all_joints.extend([(0, 0, 0, 0)] * nv)
                all_weights.extend([(1.0, 0.0, 0.0, 0.0)] * nv)

            prim_target_pos: dict[str, list[tuple[float, float, float]]] = {}
            prim_target_norm: dict[str, list[tuple[float, float, float]]] = {}
            for ti, tmap in enumerate(prim.get("targets") or []):
                if "POSITION" not in tmap:
                    continue
                tname = m_names[ti] if ti < len(m_names) else f"target_{ti}"
                dp_rows = _read_accessor_tuples(gltf, bin_bytes, int(tmap["POSITION"]))
                if is_skinned:
                    prim_target_pos[tname] = [(float(d[0]), float(d[1]), float(d[2])) for d in dp_rows]
                else:
                    prim_target_pos[tname] = [
                        _transform_delta(world_m, (float(d[0]), float(d[1]), float(d[2]))) for d in dp_rows
                    ]
                if "NORMAL" in tmap:
                    dn_rows = _read_accessor_tuples(gltf, bin_bytes, int(tmap["NORMAL"]))
                    if is_skinned:
                        prim_target_norm[tname] = [(float(d[0]), float(d[1]), float(d[2])) for d in dn_rows]
                    else:
                        prim_target_norm[tname] = [
                            _transform_delta(world_m, (float(d[0]), float(d[1]), float(d[2]))) for d in dn_rows
                        ]

            for tname in morph_names:
                all_morph_pos[tname].extend(prim_target_pos.get(tname) or [(0.0, 0.0, 0.0)] * nv)
                if has_any_norm_deltas:
                    all_morph_norm[tname].extend(prim_target_norm.get(tname) or [(0.0, 0.0, 0.0)] * nv)

            idx_start = len(all_indices)
            if "indices" in prim and prim["indices"] is not None:
                i_rows = _read_accessor_tuples(gltf, bin_bytes, int(prim["indices"]))
                all_indices.extend(vert_base + int(r[0]) for r in i_rows)
            else:
                all_indices.extend(vert_base + i for i in range(nv))
            idx_count = len(all_indices) - idx_start

            mat_idx = prim.get("material")
            mat_name = ""
            if isinstance(mat_idx, int) and 0 <= mat_idx < len(materials):
                mat_name = _strip_blender_suffix(str(materials[mat_idx].get("name") or ""))
            part_name = mat_name or mesh_name or "default"
            prim_records.append((part_name, idx_start, idx_count, vert_base, nv))

    if not all_pos or not all_indices:
        raise ValueError(".glb contains no geometry")

    min_y = min(p[1] for p in all_pos)
    if effective_ground_y and abs(min_y) > 1e-4:
        all_pos = [(x, y - min_y, z) for (x, y, z) in all_pos]

    for p_name, idx_start, idx_count, _, _ in prim_records:
        if parts and parts[-1]["name"] == p_name and parts[-1]["index_start"] + parts[-1]["index_count"] == idx_start:
            parts[-1]["index_count"] += idx_count
        else:
            parts.append({"name": p_name, "index_start": idx_start, "index_count": idx_count})

    xs = [p[0] for p in all_pos]
    ys = [p[1] for p in all_pos]
    zs = [p[2] for p in all_pos]
    pos_min = [min(xs), min(ys), min(zs)]
    pos_max = [max(xs), max(ys), max(zs)]
    dims = [
        round(max(0.05, pos_max[0] - pos_min[0]), 3),
        round(max(0.05, pos_max[1] - pos_min[1]), 3),
        round(max(0.05, pos_max[2] - pos_min[2]), 3),
    ]

    buf = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    out_attrs: dict[str, int] = {}

    def _push_chunk(chunk_bytes: bytes, comp_type: int, acc_type: str, count: int, target: int | None, **extra: Any) -> int:
        while len(buf) % 4 != 0:
            buf.append(0)
        b_off = len(buf)
        buf.extend(chunk_bytes)
        bv_idx = len(buffer_views)
        bv_entry: dict[str, Any] = {"buffer": 0, "byteOffset": b_off, "byteLength": len(chunk_bytes)}
        if target is not None:
            bv_entry["target"] = target
        buffer_views.append(bv_entry)
        acc_idx = len(accessors)
        acc_entry: dict[str, Any] = {
            "bufferView": bv_idx,
            "byteOffset": 0,
            "componentType": comp_type,
            "count": count,
            "type": acc_type,
            **extra,
        }
        accessors.append(acc_entry)
        return acc_idx

    nv_total = len(all_pos)
    pos_bytes = b"".join(struct.pack("<3f", *p) for p in all_pos)
    out_attrs["POSITION"] = _push_chunk(pos_bytes, 5126, "VEC3", nv_total, 34962, min=pos_min, max=pos_max)

    if has_any_norm:
        norm_bytes = b"".join(struct.pack("<3f", *n) for n in all_norm)
        out_attrs["NORMAL"] = _push_chunk(norm_bytes, 5126, "VEC3", nv_total, 34962)
    if has_all_tan and len(all_tan) == nv_total:
        tan_bytes = b"".join(struct.pack("<4f", *t) for t in all_tan)
        out_attrs["TANGENT"] = _push_chunk(tan_bytes, 5126, "VEC4", nv_total, 34962)
    if has_any_uv:
        uv_bytes = b"".join(struct.pack("<2f", *u) for u in all_uv)
        out_attrs["TEXCOORD_0"] = _push_chunk(uv_bytes, 5126, "VEC2", nv_total, 34962)
    if has_any_skin:
        j_bytes = b"".join(struct.pack("<4H", *j) for j in all_joints)
        w_bytes = b"".join(struct.pack("<4f", *w) for w in all_weights)
        out_attrs["JOINTS_0"] = _push_chunk(j_bytes, 5123, "VEC4", nv_total, 34962)
        out_attrs["WEIGHTS_0"] = _push_chunk(w_bytes, 5126, "VEC4", nv_total, 34962)

    out_targets: list[dict[str, int]] = []
    for tname in morph_names:
        deltas = all_morph_pos[tname]
        dxs = [d[0] for d in deltas]
        dys = [d[1] for d in deltas]
        dzs = [d[2] for d in deltas]
        dp_bytes = b"".join(struct.pack("<3f", *d) for d in deltas)
        dp_acc = _push_chunk(
            dp_bytes,
            5126,
            "VEC3",
            nv_total,
            34962,
            min=[min(dxs), min(dys), min(dzs)],
            max=[max(dxs), max(dys), max(dzs)],
        )
        t_dict: dict[str, int] = {"POSITION": dp_acc}
        if has_any_norm_deltas:
            dn_bytes = b"".join(struct.pack("<3f", *d) for d in all_morph_norm[tname])
            t_dict["NORMAL"] = _push_chunk(dn_bytes, 5126, "VEC3", nv_total, 34962)
        out_targets.append(t_dict)

    idx_bytes = b"".join(struct.pack("<I", idx) for idx in all_indices)
    idx_acc = _push_chunk(idx_bytes, 5125, "SCALAR", len(all_indices), 34963)

    prim_dict: dict[str, Any] = {
        "attributes": out_attrs,
        "indices": idx_acc,
        "name": json.dumps(parts, separators=(",", ":")),
    }
    if out_targets:
        prim_dict["targets"] = out_targets
    if materials:
        prim_dict["material"] = 0

    mesh_dict: dict[str, Any] = {"name": "OasisMerged", "primitives": [prim_dict]}
    if morph_names:
        mesh_dict["extras"] = {"targetNames": morph_names}
        mesh_dict["weights"] = [0.0] * len(morph_names)

    out_nodes: list[dict[str, Any]] = [{"mesh": 0, "name": "OasisMerged"}]
    scene_nodes = [0]
    out_skins: list[dict[str, Any]] = []
    if src_skins:
        skin0 = src_skins[0]
        src_nodes = gltf.get("nodes") or []
        parent_of: dict[int, int] = {
            int(c): pi
            for pi, n in enumerate(src_nodes)
            for c in (n.get("children") or [])
            if isinstance(c, int)
        }
        keep_set: set[int] = set()
        seeds = [int(j) for j in (skin0.get("joints") or []) if isinstance(j, int)]
        if isinstance(skin0.get("skeleton"), int):
            seeds.append(int(skin0["skeleton"]))
        for s_idx in seeds:
            cur: int | None = s_idx
            steps = 0
            while cur is not None and 0 <= cur < len(src_nodes) and steps <= len(src_nodes):
                if cur in keep_set:
                    break
                keep_set.add(cur)
                cur = parent_of.get(cur)
                steps += 1
        ordered_keep = sorted(keep_set)
        node_map = {src_i: 1 + out_i for out_i, src_i in enumerate(ordered_keep)}
        for src_i in ordered_keep:
            src_n = src_nodes[src_i]
            out_n: dict[str, Any] = {}
            if src_n.get("name") is not None:
                out_n["name"] = src_n["name"]
            mapped_children = [
                node_map[int(c)]
                for c in (src_n.get("children") or [])
                if isinstance(c, int) and int(c) in node_map
            ]
            if mapped_children:
                out_n["children"] = mapped_children
            for tk in ("translation", "rotation", "scale", "matrix"):
                if src_n.get(tk) is not None:
                    out_n[tk] = copy.deepcopy(src_n[tk])
            out_nodes.append(out_n)
        for src_i in ordered_keep:
            p_src = parent_of.get(src_i)
            if p_src is None or p_src not in node_map:
                scene_nodes.append(node_map[src_i])

        out_skin: dict[str, Any] = {
            "joints": [node_map[int(j)] for j in (skin0.get("joints") or []) if isinstance(j, int) and int(j) in node_map]
        }
        if skin0.get("name") is not None:
            out_skin["name"] = skin0["name"]
        if isinstance(skin0.get("skeleton"), int) and int(skin0["skeleton"]) in node_map:
            out_skin["skeleton"] = node_map[int(skin0["skeleton"])]
        if skin0.get("inverseBindMatrices") is not None:
            ibm_rows = _read_accessor_tuples(gltf, bin_bytes, int(skin0["inverseBindMatrices"]))
            ibm_bytes = b"".join(struct.pack("<16f", *[float(v) for v in m]) for m in ibm_rows)
            out_skin["inverseBindMatrices"] = _push_chunk(ibm_bytes, 5126, "MAT4", len(ibm_rows), None)
        out_skins.append(out_skin)
        out_nodes[0]["skin"] = 0

    out_gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "sanctuary-forge3d"},
        "scene": 0,
        "scenes": [{"nodes": scene_nodes}],
        "nodes": out_nodes,
        "meshes": [mesh_dict],
        "buffers": [{"byteLength": len(buf)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    if out_skins:
        out_gltf["skins"] = out_skins
    if materials:
        mat0 = copy.deepcopy(materials[0])
        if isinstance(mat0, dict):
            for k in ("normalTexture", "occlusionTexture", "emissiveTexture"):
                mat0.pop(k, None)
            pbr0 = mat0.get("pbrMetallicRoughness")
            if isinstance(pbr0, dict):
                pbr0.pop("baseColorTexture", None)
                pbr0.pop("metallicRoughnessTexture", None)
        out_gltf["materials"] = [mat0]

    return _pack_glb(out_gltf, bytes(buf)), nv_total, dims, parts


def normalize_glb_bytes(raw: bytes) -> tuple[bytes, int, list[float]]:
    """Validate GLB and ensure every bufferView has an explicit byteOffset."""
    count, dims = validate_glb_bytes(raw)
    gltf, bin_bytes = _parse_glb_chunks(raw)

    changed = False
    for bv in gltf.get("bufferViews") or []:
        if "byteOffset" not in bv:
            bv["byteOffset"] = 0
            changed = True

    if not changed:
        return raw, count, dims
    return _pack_glb(gltf, bin_bytes), count, dims


def _decode_b64(data_str: str) -> bytes:
    cleaned = str(data_str or "").strip()
    if "," in cleaned and cleaned.startswith("data:"):
        cleaned = cleaned.split(",", 1)[1]
    return base64.b64decode(cleaned)


_OASIS_NEUTRAL_SSS_BYTE = 162  # 0.65 + (162/255)*0.55 ~= 1.0 identity in elemental_pbr.wgsl


def _primary_textured_material(gltf: dict[str, Any]) -> dict[str, Any] | None:
    for mat in gltf.get("materials") or []:
        if not isinstance(mat, dict):
            continue
        pbr = mat.get("pbrMetallicRoughness") or {}
        if any(
            (
                pbr.get("baseColorTexture"),
                mat.get("normalTexture"),
                pbr.get("metallicRoughnessTexture"),
                mat.get("occlusionTexture"),
                mat.get("emissiveTexture"),
            )
        ):
            return mat
    return None


def _detect_glb_texture_slots(gltf: dict[str, Any]) -> list[str]:
    mat = _primary_textured_material(gltf)
    if not mat:
        return []
    pbr = mat.get("pbrMetallicRoughness") or {}
    slots: list[str] = []
    if pbr.get("baseColorTexture"):
        slots.append("d")
    if mat.get("normalTexture"):
        slots.append("n")
    if pbr.get("metallicRoughnessTexture") or mat.get("occlusionTexture"):
        slots.append("pbr")
    if mat.get("emissiveTexture"):
        slots.append("e")
    return slots


def _read_gltf_texture_image_bytes(
    gltf: dict[str, Any],
    bin_bytes: bytes,
    tex_info: dict[str, Any] | None,
) -> bytes | None:
    if not isinstance(tex_info, dict) or tex_info.get("index") is None:
        return None
    textures = gltf.get("textures") or []
    images = gltf.get("images") or []
    t_idx = int(tex_info["index"])
    if not (0 <= t_idx < len(textures)):
        return None
    src_idx = textures[t_idx].get("source")
    if src_idx is None or not (0 <= int(src_idx) < len(images)):
        return None
    img = images[int(src_idx)]
    if img.get("bufferView") is not None:
        bvs = gltf.get("bufferViews") or []
        bv = bvs[int(img["bufferView"])]
        off = int(bv.get("byteOffset", 0))
        length = int(bv["byteLength"])
        return bin_bytes[off : off + length]
    uri = str(img.get("uri") or "")
    if uri.startswith("data:") and "," in uri:
        return _decode_b64(uri)
    return None


def _image_to_rgba_png(raw: bytes) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        buf = io.BytesIO()
        im.convert("RGBA").save(buf, format="PNG")
        return buf.getvalue()


def extract_glb_textures(raw: bytes) -> dict[str, bytes]:
    gltf, bin_bytes = _parse_glb_chunks(raw)
    mats = [m for m in (gltf.get("materials") or []) if isinstance(m, dict)]
    if not mats:
        return {}
    out: dict[str, bytes] = {}
    diff_raw = next((b for m in mats if (b := _read_gltf_texture_image_bytes(gltf, bin_bytes, (m.get("pbrMetallicRoughness") or {}).get("baseColorTexture")))), None)
    if diff_raw:
        out["d"] = _image_to_rgba_png(diff_raw)
    norm_raw = next((b for m in mats if (b := _read_gltf_texture_image_bytes(gltf, bin_bytes, m.get("normalTexture")))), None)
    if norm_raw:
        out["n"] = _image_to_rgba_png(norm_raw)
    mr_mat = next((m for m in mats if (m.get("pbrMetallicRoughness") or {}).get("metallicRoughnessTexture")), None)
    ao_mat = next((m for m in mats if m.get("occlusionTexture")), None)
    mr_raw = _read_gltf_texture_image_bytes(gltf, bin_bytes, ((mr_mat or {}).get("pbrMetallicRoughness") or {}).get("metallicRoughnessTexture"))
    ao_raw = _read_gltf_texture_image_bytes(gltf, bin_bytes, (ao_mat or {}).get("occlusionTexture"))
    if mr_raw or ao_raw:
        from PIL import Image
        mr_im = Image.open(io.BytesIO(mr_raw)).convert("RGBA") if mr_raw else None
        ao_im = Image.open(io.BytesIO(ao_raw)).convert("RGBA") if ao_raw else None
        size = mr_im.size if mr_im is not None else ao_im.size
        r_ch = Image.new("L", size, _OASIS_NEUTRAL_SSS_BYTE)
        if mr_im is not None:
            g_ch = mr_im.split()[1]
        else:
            rf = max(0.0, min(1.0, float(((ao_mat or mats[0]).get("pbrMetallicRoughness") or {}).get("roughnessFactor", 0.5))))
            g_ch = Image.new("L", size, int(round(rf * 255.0)))
        if ao_im is not None:
            if ao_im.size != size:
                ao_im = ao_im.resize(size, Image.Resampling.BILINEAR)
            b_ch = ao_im.split()[0]
        else:
            b_ch = Image.new("L", size, 255)
        a_ch = Image.new("L", size, 255)
        buf = io.BytesIO()
        Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch)).save(buf, format="PNG")
        out["pbr"] = buf.getvalue()
    emit_raw = next((b for m in mats if (b := _read_gltf_texture_image_bytes(gltf, bin_bytes, m.get("emissiveTexture")))), None)
    if emit_raw:
        out["e"] = _image_to_rgba_png(emit_raw)
    return out


def write_texture_maps_to_plugin(
    plugin_dir: Path,
    slug: str,
    maps: dict[str, bytes],
) -> dict[str, str | None]:
    """Write normalized PNG maps (`d`, `n`, `pbr`, `e`) in place into `plugin_dir/textures/`."""
    vpaths: dict[str, str | None] = {"d": None, "n": None, "pbr": None, "e": None}
    for suffix in ("d", "n", "pbr", "e"):
        raw_png = maps.get(suffix)
        if not raw_png:
            continue
        vp = f"textures/{slug}_{suffix}.png"
        tp = plugin_dir / vp
        tp.parent.mkdir(parents=True, exist_ok=True)
        tp.write_bytes(raw_png)
        vpaths[suffix] = vp
    return vpaths


write_texture_maps_to_staging = write_texture_maps_to_plugin


def _read_plugin_manifest_id(plugin_dir: Path) -> str:
    mpath = plugin_dir / "plugin.yaml"
    if mpath.is_file():
        mdata = yaml.safe_load(mpath.read_text(encoding="utf-8")) or {}
        if isinstance(mdata, dict) and mdata.get("id"):
            return str(mdata["id"]).strip()
    return plugin_dir.stem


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


class RecordTypeMismatchError(ValueError):
    """Raised when a sync or override attempts to overwrite a record with a conflicting record_type."""


def assert_record_type_matches(
    existing_type: str | None,
    requested_type: str | None,
    editor_id: str,
) -> None:
    ex = str(existing_type or "").strip()
    rq = str(requested_type or "").strip()
    if ex and rq and ex != rq:
        raise RecordTypeMismatchError(
            f"E_OVERRIDE_TYPE_MISMATCH: Record '{editor_id}' is type '{ex}', cannot sync as '{rq}'."
        )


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
    from oasis.record_io import plugin_record_path

    plugin_dir = ensure_staging_fn()
    target_plugin_id = _read_plugin_manifest_id(plugin_dir)
    existing = next((r for r in existing_records if r.get("editor_id") == editor_id and not r.get("deleted")), None)
    record_type = str((existing or {}).get("record_type") or "Item")
    obj_path = plugin_record_path(plugin_dir, editor_id, record_type)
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
        if rec_type not in ("Item", "Object", "Prefab", "Light"):
            raise ValueError(f"Forge 3D only supports Item, Object, Prefab, or Light records (got '{rec_type}')")

        prev_doc = _load_existing_yaml_doc(obj_path)
        prev_data = dict(prev_doc.get("data") or {}) if prev_doc else {}

        if mesh_vpath:
            prev_data["mesh_path"] = mesh_vpath
        if dimensions_m and len(dimensions_m) >= 3:
            prev_data["dimensions_m"] = [max(0.05, float(x)) for x in dimensions_m[:3]]

        if map_updates:
            ex_parts = (existing.get("data") or {}).get("parts") or {}
            prev_parts = dict(prev_data.get("parts") or {})
            target_keys = list(ex_parts.keys()) or list(prev_parts.keys()) or ["primary"]
            for target_part in target_keys:
                base_part = dict(ex_parts.get(target_part) or {})
                merged_part = {**base_part, **dict(prev_parts.get(target_part) or {})}
                if "material_mg" not in merged_part:
                    merged_part["material_mg"] = {}
                merged_part.update(map_updates)
                prev_parts[target_part] = merged_part
            prev_data["parts"] = prev_parts

        if existing.get("defining_plugin") != target_plugin_id:
            doc = {
                "record_type": rec_type,
                "override": editor_id,
                "data": prev_data,
            }
        else:
            full_data = dict(existing.get("data") or {})
            full_data.pop("kind", None)
            full_data.update(prev_data)
            local_id = (prev_doc or {}).get("local_id") or next_local_id_fn(plugin_dir)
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
    local_id = next_local_id_fn(plugin_dir)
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
    display_name: str = "",
    interior: bool,
    glb_bytes: bytes,
    existing_records: list[dict[str, Any]],
    ensure_staging_fn,
    next_local_id_fn,
    safe_stem_fn,
    primary_element: str = "AlSi",
    mass_mg: int = 250_000_000,
    water_pool: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize a room/terrain GLB and write a Prefab + Cell record into the active plugin."""
    clean_cell_id = str(cell_editor_id or "").strip()
    if not clean_cell_id or ":" not in clean_cell_id:
        raise ValueError("cell_editor_id must be a namespaced id like 'sanctuary:cell_study'")
    _ = display_name

    extracted_maps = extract_glb_textures(glb_bytes)
    norm_bytes, vert_count, dims = normalize_glb_bytes(glb_bytes)
    plugin_dir = ensure_staging_fn()
    target_ns = clean_cell_id.split(":", 1)[0]
    slug = _slug(clean_cell_id)
    mesh_name = f"{slug}_{short_content_hash(norm_bytes)}.glb"
    mesh_vpath = f"meshes/cells/{mesh_name}"
    mesh_abs = plugin_dir / mesh_vpath
    mesh_abs.parent.mkdir(parents=True, exist_ok=True)
    mesh_abs.write_bytes(norm_bytes)
    tex_vpaths = write_texture_maps_to_plugin(plugin_dir, slug, extracted_maps)

    shell_editor_id = f"{target_ns}:arch_{slug}"
    apply_forged_assets_to_record(
        editor_id=shell_editor_id,
        item_class="Prefab",
        primary_element=primary_element,
        mass_mg=mass_mg,
        dimensions_m=dims,
        mesh_vpath=mesh_vpath,
        diffuse_vpath=tex_vpaths["d"],
        normal_vpath=tex_vpaths["n"],
        pbr_vpath=tex_vpaths["pbr"],
        emissive_vpath=tex_vpaths["e"],
        existing_records=existing_records,
        ensure_staging_fn=ensure_staging_fn,
        next_local_id_fn=next_local_id_fn,
        safe_stem_fn=safe_stem_fn,
    )

    cell_file = plugin_dir / "records" / "cells" / f"{safe_stem_fn(clean_cell_id)}.yaml"
    cell_file.parent.mkdir(parents=True, exist_ok=True)
    prev_doc = _load_existing_yaml_doc(cell_file)
    existing_cell = next(
        (r for r in existing_records if r.get("editor_id") == clean_cell_id and not r.get("deleted")),
        None,
    )
    local_id = (
        (prev_doc or {}).get("local_id")
        or (existing_cell or {}).get("form_id")
        or next_local_id_fn(plugin_dir)
    )

    dx, dy, dz = [float(x) for x in dims[:3]]
    cell_data: dict[str, Any] = {
        "interior": bool(interior),
        "ambient_temp_k": 294.15,
        "weather": "sanctuary:weather_still_sanctuary",
        "location_grade": "sanctuary:grade_sanctuary_serenity",
        "soundscape": "sanctuary:soundscape_sanctuary_pool",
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
        "texture_vpaths": {k: v for k, v in tex_vpaths.items() if v},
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


def _launch_dcc_expression(
    py_expr: str,
    *,
    extra_args: list[str] | None = None,
    post_args: list[str] | None = None,
) -> tuple[Path, int]:
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    popen_kwargs = _dcc_popen_kwargs()
    cmd = [str(dcc_exe), *(extra_args or []), "--python-expr", py_expr, *(post_args or [])]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, **popen_kwargs)
    return dcc_exe, proc.pid


def _oasis_studio_bootstrap_lines(repo_root: Path) -> list[str]:
    blender_dir = str((repo_root / "packages" / "oasis" / "blender").resolve())
    return [
        "import sys",
        f"_bd = {json.dumps(blender_dir)}",
        "while _bd in sys.path: sys.path.remove(_bd)",
        "sys.path.insert(0, _bd)",
        "for _k in [k for k in list(sys.modules) if k == 'oasis_studio' or k.startswith('oasis_studio.')]:",
        "    if _k == 'oasis_studio':",
        "        try: sys.modules[_k].unregister()",
        "        except Exception: pass",
        "    sys.modules.pop(_k, None)",
        "import oasis_studio",
        "oasis_studio.register()",
        f"bpy.context.scene.oasis_studio.repo_root = {json.dumps(str(repo_root.resolve()))}",
    ]


_sanctuary_tools_bootstrap_lines = _oasis_studio_bootstrap_lines


def launch_oasis_studio(
    job_payload: dict[str, Any],
    *,
    repo_root: Path,
    stage_only: bool = False,
    use_factory_startup: bool = False,
) -> dict[str, Any]:
    """Context-aware launch of Blender with Oasis Studio opened directly to the matching tab.

    Preserves the user's Blender theme, preferences, and keymaps by default (`use_factory_startup=False`).
    """
    dcc_exe = detect_dcc_executable()
    if not dcc_exe and not stage_only:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    scratch_dir = repo_root / "data" / "tmp" / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    eid = str(job_payload.get("editor_id") or "studio")
    safe_id = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in eid) or "studio"
    job_path = scratch_dir / f"oasis_studio_job_{safe_id}.json"
    boot_path = scratch_dir / f"oasis_studio_boot_{safe_id}.py"
    job_path.write_text(json.dumps(job_payload, indent=2), encoding="utf-8")

    boot_lines = [
        "import bpy",
        "for _o in list(bpy.data.objects):",
        "    bpy.data.objects.remove(_o, do_unlink=True)",
        *_oasis_studio_bootstrap_lines(repo_root),
        "from oasis_studio import sync_ops",
        f"sync_ops.open_context_job({json.dumps(str(job_path))})",
        "_oasis_frame_tries = [0]",
        "def _oasis_studio_gui_focus():",
        "    info = sync_ops.frame_viewport_on_scene(bpy.context, open_sidebar=True)",
        "    _oasis_frame_tries[0] += 1",
        "    if info.get('framed_views', 0) == 0 and _oasis_frame_tries[0] < 4:",
        "        return 0.25",
        "    return None",
        "bpy.app.timers.register(_oasis_studio_gui_focus, first_interval=0.2)",
    ]
    boot_path.write_text("\n".join(boot_lines) + "\n", encoding="utf-8")

    if stage_only:
        return {
            "ok": True,
            "staged": True,
            "editor_id": eid,
            "active_tab": job_payload.get("active_tab", "BODYSLIDE"),
            "use_factory_startup": bool(use_factory_startup),
            "job_path": str(job_path),
            "boot_path": str(boot_path),
            "dcc_exe": str(dcc_exe) if dcc_exe else None,
        }

    cmd = [str(dcc_exe)]
    if use_factory_startup:
        cmd.append("--factory-startup")
    cmd.extend(["--python", str(boot_path)])
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        **_dcc_popen_kwargs(),
    )
    return {
        "ok": True,
        "pid": proc.pid,
        "editor_id": eid,
        "active_tab": job_payload.get("active_tab", "BODYSLIDE"),
        "use_factory_startup": bool(use_factory_startup),
        "job_path": str(job_path),
        "dcc_exe": str(dcc_exe),
    }


def launch_dcc_for_glb(abs_glb_path: Path) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    lines = [
        "import bpy",
        "for _o in list(bpy.data.objects): bpy.data.objects.remove(_o, do_unlink=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        f"bpy.ops.import_scene.gltf(filepath={json.dumps(str(abs_glb_path))})",
    ]
    dcc_exe, pid = _launch_dcc_expression("\n".join(lines))
    return {"ok": True, "pid": pid, "dcc_exe": str(dcc_exe), "glb_path": str(abs_glb_path)}


def launch_dcc_with_mcp(blend_path: Path | None = None, *, background: bool = False) -> dict[str, Any]:
    """Launch Blender with oasis_studio and blender_mcp extension enabled."""
    repo_root = Path(__file__).resolve().parents[2]
    lines = [
        "import bpy",
        f"bpy.ops.wm.open_mainfile(filepath={json.dumps(str(blend_path))})"
        if blend_path and blend_path.is_file()
        else "for _o in list(bpy.data.objects): bpy.data.objects.remove(_o, do_unlink=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        "import addon_utils",
        "for _mod in ('bl_ext.user_default.mcp', 'blender_mcp_addon'):",
        "    try:",
        "        addon_utils.enable(_mod, default_set=True, persistent=True)",
        "        break",
        "    except Exception:",
        "        pass",
    ]
    extra_args = ["--background", "--online-mode"] if background else ["--online-mode"]
    post_args = ["--command", "blender_mcp"] if background else None
    dcc_exe, pid = _launch_dcc_expression("\n".join(lines), extra_args=extra_args, post_args=post_args)
    return {"ok": True, "pid": pid, "dcc_exe": str(dcc_exe)}


def plugin_animation_blend_path(editor_id: str, plugin_dir: Path) -> Path:
    stem = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in editor_id) or "clip"
    return plugin_dir / "animations" / f"{stem}.blend"


def plugin_model_blend_path(editor_id: str, plugin_dir: Path) -> Path:
    stem = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in editor_id) or "model"
    return plugin_dir / "meshes" / "blends" / f"{stem}.blend"


staged_animation_blend_path = plugin_animation_blend_path
staged_model_blend_path = plugin_model_blend_path


def _launch_blender_gui(
    dcc_exe: Path,
    blend_path: Path,
    repo_root: Path,
    *,
    is_animation: bool = False,
    rig_mode: str = "actor",
    slot_vpaths: dict[str, str] | None = None,
    model_glb_relpath: str | None = None,
) -> int:
    dcc_dir = repo_root / "data" / "tmp" / "scratch"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    gui_boot = dcc_dir / f"{blend_path.stem}_gui.py"
    effective_rig_mode = "animation" if is_animation else rig_mode
    sync_lines: list[str] = []
    if slot_vpaths:
        sync_lines.append(f"    bpy.context.scene['oasis_actor_slot_paths'] = {json.dumps(json.dumps(slot_vpaths))}")
    if model_glb_relpath:
        sync_lines.append(f"    bpy.context.scene['oasis_model_glb_relpath'] = {json.dumps(model_glb_relpath)}")
        sync_lines.append(f"    bpy.context.scene.sanctuary_mesh_export_relpath = {json.dumps(model_glb_relpath)}")
    rig_vis_lines = [
        "    rig = bpy.data.objects.get('OasisHumanoid')",
        "    if rig is not None:",
        "        try:",
        "            from oasis_studio import rig_ops",
        f"            rig_ops.organize_rig_bone_collections(rig, context_mode={json.dumps(effective_rig_mode)})",
        "        except Exception:",
        "            pass",
    ]
    mode_lines = (
        [
            "    if rig is not None:",
            "        bpy.context.view_layer.objects.active = rig",
            "        rig.select_set(True)",
            "        try: bpy.ops.object.mode_set(mode='POSE')",
            "        except Exception: pass",
        ]
        if is_animation
        else [
            "    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH' and not o.get('oasis_preview_prop')]",
            "    if meshes:",
            "        bpy.context.view_layer.objects.active = meshes[0]",
            "        meshes[0].select_set(True)",
        ]
    )
    view_lines = (
        [
            "                if space.region_3d is not None:",
            "                    space.region_3d.view_location = (0.0, 0.0, 0.95)",
            "                    space.region_3d.view_distance = 2.6",
        ]
        if is_animation
        else [
            "                try:",
            "                    with bpy.context.temp_override(area=area, region=next((r for r in area.regions if r.type == 'WINDOW'), None)):",
            "                        bpy.ops.view3d.view_selected()",
            "                except Exception:",
            "                    pass",
        ]
    )
    gui_lines = [
        "import bpy",
        *_oasis_studio_bootstrap_lines(repo_root),
        "def _sanctuary_gui_setup():",
        *sync_lines,
        *rig_vis_lines,
        *mode_lines,
        "    for win in bpy.context.window_manager.windows:",
        "        for area in win.screen.areas:",
        "            if area.type == 'VIEW_3D':",
        "                space = area.spaces.active",
        "                space.show_region_ui = True",
        "                if hasattr(space, 'shading') and space.shading is not None:",
        "                    space.shading.color_type = 'OBJECT'",
        "                    if hasattr(space.shading, 'show_backface_culling'):",
        "                        space.shading.show_backface_culling = True",
        *view_lines,
        "    return None",
        "bpy.app.timers.register(_sanctuary_gui_setup, first_interval=0.15)",
    ]
    gui_boot.write_text("\n".join(gui_lines) + "\n", encoding="utf-8")
    proc = subprocess.Popen(
        [str(dcc_exe), str(blend_path), "--python", str(gui_boot)],
        stdin=subprocess.DEVNULL,
        **_dcc_popen_kwargs(),
    )
    return proc.pid


def build_model_blend_file(
    editor_id: str,
    src_glb_path: Path,
    staged_relpath: str,
    repo_root: Path,
    blend_path: Path,
    *,
    force_rebuild: bool = False,
) -> tuple[Path, bool]:
    """Build or preserve a staged .blend file for editing an Item/Object/Prefab GLB."""
    if not force_rebuild and blend_path.is_file() and blend_path.stat().st_size > 0:
        return blend_path, False

    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    blend_path.parent.mkdir(parents=True, exist_ok=True)
    dcc_dir = repo_root / "data" / "tmp" / "scratch"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    build_script = dcc_dir / f"{blend_path.stem}_model_build.py"
    lines = [
        "import bpy",
        "for _o in list(bpy.data.objects): bpy.data.objects.remove(_o, do_unlink=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        f"bpy.ops.import_scene.gltf(filepath={json.dumps(str(src_glb_path))})",
        f"bpy.context.scene.sanctuary_mesh_export_relpath = {json.dumps(staged_relpath)}",
        f"bpy.context.scene['oasis_model_editor_id'] = {json.dumps(editor_id)}",
        f"bpy.context.scene['oasis_model_glb_relpath'] = {json.dumps(staged_relpath)}",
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
        raise RuntimeError(f"Blender model assembly failed: {detail}")
    return blend_path, True


def compile_model_blend_to_glb(blend_path: Path, repo_root: Path) -> list[Path]:
    """Compile a staged model/actor .blend file into its staged GLB(s) via headless Blender."""
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found to compile staged .blend models."
        )
    dcc_dir = repo_root / "data" / "tmp" / "scratch"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    compile_script = dcc_dir / f"{blend_path.stem}_model_compile.py"
    lines = [
        "import bpy, json",
        *_oasis_studio_bootstrap_lines(repo_root),
        "from oasis_studio import sync_ops",
        "res = sync_ops.export_and_sync(bpy.context, notify_server=False)",
        "print('OASIS_MODEL_EXPORTED:' + json.dumps(res.get('exported_vpaths') or []))",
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
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise RuntimeError(f"Failed to compile staged model '{blend_path.name}': {detail}")
    exported_paths: list[Path] = []
    for line in (proc.stdout or "").splitlines():
        if line.startswith("OASIS_MODEL_EXPORTED:"):
            raw_list = json.loads(line[len("OASIS_MODEL_EXPORTED:") :])
            exported_paths = [Path(p) for p in raw_list]
            break
    for out_p in exported_paths:
        if out_p.is_file():
            os.utime(out_p, None)
    return exported_paths


def launch_dcc_for_model(
    editor_id: str,
    src_glb_path: Path,
    staged_relpath: str,
    repo_root: Path,
    blend_path: Path | None = None,
) -> dict[str, Any]:
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    scratch_dir = repo_root / "data" / "tmp" / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    glb_boot = scratch_dir / f"{src_glb_path.stem}_glb_gui.py"
    glb_lines = [
        "import bpy, json, os",
        "from bpy.app.handlers import persistent",
        "for _o in list(bpy.data.objects): bpy.data.objects.remove(_o, do_unlink=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        f"_TARGET_GLB = {json.dumps(str(src_glb_path))}",
        "bpy.ops.import_scene.gltf(filepath=_TARGET_GLB)",
        f"bpy.context.scene.sanctuary_mesh_export_relpath = {json.dumps(staged_relpath)}",
        f"bpy.context.scene['oasis_model_editor_id'] = {json.dumps(editor_id)}",
        f"bpy.context.scene['oasis_model_glb_relpath'] = {json.dumps(staged_relpath)}",
        "@persistent",
        "def _oasis_export_glb_on_save(_dummy):",
        "    try:",
        "        bpy.ops.export_scene.gltf(filepath=_TARGET_GLB, export_format='GLB', use_selection=False, export_apply=True)",
        "        from pathlib import Path; from packages.oasis.forge3d import prepare_oasis_glb_bytes, _parse_glb_chunks, _pack_glb, _read_accessor_slice",
        "        rb,_,_,_ = prepare_oasis_glb_bytes(Path(_TARGET_GLB).read_bytes(), ground_y=True); gd,gb = _parse_glb_chunks(rb); acc,vw,st = _read_accessor_slice(gd,gb,gd['meshes'][0]['primitives'][0]['attributes']['POSITION'])",
        "        fmt = '<3f'; xs = [__import__('struct').unpack_from(fmt,vw,i*st)[0] for i in range(int(acc['count']))]; zs = [__import__('struct').unpack_from(fmt,vw,i*st)[2] for i in range(int(acc['count']))]",
        "        cx = (min(xs)+max(xs))*0.5 if xs else 0.0; cz = (min(zs)+max(zs))*0.5 if zs else 0.0; bf = bytearray(gb); bv = gd['bufferViews'][acc['bufferView']]; bs = int(bv.get('byteOffset',0))+int(acc.get('byteOffset',0))",
        "        for i in range(int(acc['count'])): off = bs+i*st; x0,y0,z0 = __import__('struct').unpack_from(fmt,bf,off); __import__('struct').pack_into(fmt,bf,off,x0-cx,y0,z0-cz)",
        "        Path(_TARGET_GLB).write_bytes(_pack_glb(gd, bytes(bf)))",
        "        os.utime(_TARGET_GLB, None)",
        "    except Exception as _e:",
        "        print('[Oasis GLB Save Error]', _e)",
        "bpy.app.handlers.save_post.append(_oasis_export_glb_on_save)",
        "def _oasis_glb_view():",
        "    try:",
        "        bpy.ops.wm.save_as_mainfile(filepath=os.path.join(os.path.dirname(__file__), os.path.basename(_TARGET_GLB) + '.blend'))",
        "    except Exception:",
        "        pass",
        "    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']",
        "    if meshes:",
        "        bpy.context.view_layer.objects.active = meshes[0]",
        "        meshes[0].select_set(True)",
        "    for win in bpy.context.window_manager.windows:",
        "        for area in win.screen.areas:",
        "            if area.type == 'VIEW_3D':",
        "                try:",
        "                    with bpy.context.temp_override(area=area, region=next((r for r in area.regions if r.type == 'WINDOW'), None)):",
        "                        bpy.ops.view3d.view_selected()",
        "                except Exception:",
        "                    pass",
        "    return None",
        "bpy.app.timers.register(_oasis_glb_view, first_interval=0.15)",
    ]
    glb_boot.write_text("\n".join(glb_lines) + "\n", encoding="utf-8")
    proc = subprocess.Popen(
        [str(dcc_exe), "--python", str(glb_boot)],
        stdin=subprocess.DEVNULL,
        **_dcc_popen_kwargs(),
    )
    return {
        "ok": True,
        "pid": proc.pid,
        "dcc_exe": str(dcc_exe),
        "editor_id": editor_id,
        "glb_path": str(src_glb_path),
        "created_blend": False,
    }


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
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    blend_path.parent.mkdir(parents=True, exist_ok=True)
    dcc_dir = repo_root / "data" / "tmp" / "scratch"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = blend_path.stem
    build_script = dcc_dir / f"{safe_stem}_build.py"
    lines = [
        "import bpy",
        *_oasis_studio_bootstrap_lines(repo_root),
        "from oasis_studio import anim_ops",
        f"anim_ops.load_animation_into_scene(bpy.context, editor_id={json.dumps(editor_id)}, anim_data={{'clip_name': {json.dumps(clip_name)}}})",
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
            "No Blender executable found to compile staged .blend animations."
        )
    dcc_dir = repo_root / "data" / "tmp" / "scratch"
    dcc_dir.mkdir(parents=True, exist_ok=True)
    compile_script = dcc_dir / f"{blend_path.stem}_compile.py"
    lines = [
        "import bpy",
        *_oasis_studio_bootstrap_lines(repo_root),
        "from oasis_studio import anim_ops",
        "anim_ops.export_animation_asset(bpy.context)",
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
    glb_path: Path,
    actor_preset: str = "female",
) -> dict[str, Any]:
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    scratch_dir = repo_root / "data" / "tmp" / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    anim_boot = scratch_dir / f"{glb_path.stem}_anim_gui.py"
    anim_lines = [
        "import bpy, json, os",
        "from bpy.app.handlers import persistent",
        "for _o in list(bpy.data.objects): bpy.data.objects.remove(_o, do_unlink=True)",
        *_sanctuary_tools_bootstrap_lines(repo_root),
        f"_TARGET_GLB = {json.dumps(str(glb_path))}",
        "bpy.ops.import_scene.gltf(filepath=_TARGET_GLB)",
        f"bpy.context.scene['oasis_anim_editor_id'] = {json.dumps(editor_id)}",
        f"bpy.context.scene['oasis_anim_clip_name'] = {json.dumps(clip_name)}",
        "@persistent",
        "def _oasis_export_anim_glb_on_save(_dummy):",
        "    try:",
        "        bpy.ops.export_scene.gltf(filepath=_TARGET_GLB, export_format='GLB', use_selection=False, export_animations=True)",
        "        os.utime(_TARGET_GLB, None)",
        "    except Exception as _e:",
        "        print('[Oasis Anim GLB Save Error]', _e)",
        "bpy.app.handlers.save_post.append(_oasis_export_anim_glb_on_save)",
        "def _oasis_anim_view():",
        "    arms = [o for o in bpy.context.scene.objects if o.type == 'ARMATURE']",
        "    if arms:",
        "        bpy.context.view_layer.objects.active = arms[0]",
        "        arms[0].select_set(True)",
        "    for win in bpy.context.window_manager.windows:",
        "        for area in win.screen.areas:",
        "            if area.type == 'VIEW_3D':",
        "                try:",
        "                    with bpy.context.temp_override(area=area, region=next((r for r in area.regions if r.type == 'WINDOW'), None)):",
        "                        bpy.ops.view3d.view_selected()",
        "                except Exception:",
        "                    pass",
        "    return None",
        "bpy.app.timers.register(_oasis_anim_view, first_interval=0.15)",
    ]
    anim_boot.write_text("\n".join(anim_lines) + "\n", encoding="utf-8")
    proc = subprocess.Popen(
        [str(dcc_exe), "--python", str(anim_boot)],
        stdin=subprocess.DEVNULL,
        **_dcc_popen_kwargs(),
    )
    return {
        "ok": True,
        "pid": proc.pid,
        "dcc_exe": str(dcc_exe),
        "editor_id": editor_id,
        "clip_name": clip_name,
        "glb_path": str(glb_path),
        "created_blend": False,
    }


def launch_dcc_for_actor_assembly(
    mesh_parts: dict[str, Path],
    blend_path: Path,
    bones: list[dict[str, Any]],
    *,
    editor_id: str | None = None,
    slot_vpaths: dict[str, str] | None = None,
    reuse_existing: bool = True,
) -> dict[str, Any]:
    if not mesh_parts:
        raise ValueError("Actor has no body_meshes to assemble")
    if not bones or any(not bone.get("name") for bone in bones):
        raise ValueError("Actor skeleton has no named bones")
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    repo_root = Path(__file__).resolve().parents[2]
    parts = [{"name": name, "path": str(path)} for name, path in mesh_parts.items()]
    created_blend = False
    if not (reuse_existing and blend_path.is_file() and blend_path.stat().st_size > 0):
        meta_lines = []
        if editor_id:
            meta_lines.append(f"bpy.context.scene['oasis_actor_editor_id'] = {json.dumps(editor_id)}")
        if slot_vpaths:
            meta_lines.append(f"bpy.context.scene['oasis_actor_slot_paths'] = {json.dumps(json.dumps(slot_vpaths))}")
        py_script = "\n".join(
        [
            "import bpy",
            "import json",
            "import struct",
            f"parts = {parts!r}",
            f"bones = {bones!r}",
            "bpy.ops.wm.read_factory_settings(use_empty=True)",
            *_sanctuary_tools_bootstrap_lines(Path(__file__).resolve().parents[2]),
            "from oasis_studio import rig_ops",
            "from mathutils import Vector",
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
            "    edit_bone.tail = vadd(head, (0.0, 0.0, 0.08))",
            "    if parent_name:",
            "        edit_bone.parent = edit_bones[parent_name]",
            "    edit_bones[bone['name']] = edit_bone",
            "rig_ops.apply_edit_bones_ik_layout(arm_data.edit_bones)",
            "bpy.ops.object.mode_set(mode='POSE')",
            "if hasattr(arm_obj.pose, 'use_auto_ik'): arm_obj.pose.use_auto_ik = True",
            "bpy.ops.object.mode_set(mode='OBJECT')",
            "arm_obj.show_in_front = True",
            "rig_ops.organize_rig_bone_collections(arm_obj, context_mode='actor')",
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
            *meta_lines,
            f"bpy.ops.wm.save_as_mainfile(filepath={json.dumps(str(blend_path))})",
        ]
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
        created_blend = True

    if slot_vpaths:
        pid = _launch_blender_gui(
            dcc_exe,
            blend_path,
            repo_root,
            is_animation=False,
            rig_mode="actor",
            slot_vpaths=slot_vpaths,
        )
    else:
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
        "created_blend": created_blend,
        "mesh_parts": [part["name"] for part in parts],
        "shared_rig": "OasisHumanoid",
    }


def _rig_build_lines(bones: list[dict[str, Any]], *, context_mode: str) -> list[str]:
    return [
        f"bones = {bones!r}",
        "from oasis_studio import rig_ops",
        "arm_data = bpy.data.armatures.new('OasisHumanoid')",
        "arm_obj = bpy.data.objects.new('OasisHumanoid', arm_data)",
        "bpy.context.scene.collection.objects.link(arm_obj)",
        "bpy.context.view_layer.objects.active = arm_obj",
        "arm_obj.select_set(True)",
        "bpy.ops.object.mode_set(mode='EDIT')",
        "def _vadd(a, b): return (a[0] + b[0], a[1] + b[1], a[2] + b[2])",
        "def _vconv(v): return (float(v[0]), -float(v[2]), float(v[1]))",
        "bone_heads = {}",
        "edit_bones = {}",
        "for bone in bones:",
        "    parent_name = bone.get('parent')",
        "    local = _vconv(bone.get('rest_pos', [0.0, 0.0, 0.0]))",
        "    head = _vadd(bone_heads[parent_name], local) if parent_name else local",
        "    bone_heads[bone['name']] = head",
        "    eb = arm_data.edit_bones.new(bone['name'])",
        "    eb.head = head",
        "    eb.tail = _vadd(head, (0.0, 0.0, 0.08))",
        "    if parent_name: eb.parent = edit_bones[parent_name]",
        "    edit_bones[bone['name']] = eb",
        "rig_ops.apply_edit_bones_ik_layout(arm_data.edit_bones)",
        "bpy.ops.object.mode_set(mode='POSE')",
        "if hasattr(arm_obj.pose, 'use_auto_ik'): arm_obj.pose.use_auto_ik = True",
        f"rig_ops.organize_rig_bone_collections(arm_obj, context_mode={json.dumps(context_mode)})",
        "bpy.ops.object.mode_set(mode='OBJECT')",
        "arm_obj.show_in_front = True",
        "bone_names = [bone['name'] for bone in bones]",
    ]


def _run_blender_build_script(dcc_exe: Path, blend_path: Path, py_script: str, label: str) -> None:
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
        raise RuntimeError(f"Blender timed out while building {label}; script: {script_path}") from exc
    build_output = "\n".join(part for part in (build_proc.stdout, build_proc.stderr) if part).strip()
    if build_proc.returncode != 0 or not blend_path.is_file() or blend_path.stat().st_size == 0:
        detail = build_output[-4000:] or f"Blender did not produce {blend_path.name}."
        raise RuntimeError(f"Blender {label} failed: {detail}")
    script_path.unlink(missing_ok=True)


def launch_dcc_for_base_body(
    body_glb_path: Path,
    staged_relpath: str,
    repo_root: Path,
    *,
    bones: list[dict[str, Any]],
    blend_path: Path,
    editor_id: str | None = None,
    reuse_existing: bool = True,
) -> dict[str, Any]:
    """Open ONLY the shared base body mesh + OasisHumanoid (secondary bones hidden)."""
    if not bones or any(not bone.get("name") for bone in bones):
        raise ValueError("Actor skeleton has no named bones")
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    created_blend = False
    if not (reuse_existing and blend_path.is_file() and blend_path.stat().st_size > 0):
        meta_lines = [
            f"bpy.context.scene.sanctuary_mesh_export_relpath = {json.dumps(staged_relpath)}",
            f"bpy.context.scene['oasis_model_glb_relpath'] = {json.dumps(staged_relpath)}",
        ]
        if editor_id:
            meta_lines.append(f"bpy.context.scene['oasis_model_editor_id'] = {json.dumps(editor_id)}")
        lines = [
            "import bpy",
            "from pathlib import Path",
            "bpy.ops.wm.read_factory_settings(use_empty=True)",
            *_sanctuary_tools_bootstrap_lines(repo_root),
            *_rig_build_lines(bones, context_mode="base_body"),
            f"rig_ops.import_skinned_glb_to_rig(bpy.context, Path({json.dumps(str(body_glb_path))}), arm_obj, bone_names, is_reference_body=False)",
            *meta_lines,
            f"bpy.ops.wm.save_as_mainfile(filepath={json.dumps(str(blend_path))})",
        ]
        _run_blender_build_script(dcc_exe, blend_path, "\n".join(lines) + "\n", "base body scene")
        created_blend = True

    pid = _launch_blender_gui(
        dcc_exe,
        blend_path,
        repo_root,
        is_animation=False,
        rig_mode="base_body",
        model_glb_relpath=staged_relpath,
    )
    return {
        "ok": True,
        "pid": pid,
        "dcc_exe": str(dcc_exe),
        "blend_path": str(blend_path),
        "created_blend": created_blend,
        "glb_path": str(body_glb_path),
        "rig_mode": "base_body",
        "shared_rig": "OasisHumanoid",
    }


def launch_dcc_for_clothing(
    editor_id: str,
    worn_glb_path: Path,
    staged_relpath: str,
    repo_root: Path,
    *,
    body_glb_path: Path | None,
    bones: list[dict[str, Any]],
    blend_path: Path,
    reuse_existing: bool = True,
) -> dict[str, Any]:
    """Open an outfit/armor GLB + ReferenceBody + OasisHumanoid (Cloth bones visible)."""
    if not bones or any(not bone.get("name") for bone in bones):
        raise ValueError("Actor skeleton has no named bones")
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    created_blend = False
    if not (reuse_existing and blend_path.is_file() and blend_path.stat().st_size > 0):
        ref_lines: list[str] = []
        if body_glb_path is not None:
            ref_lines = [
                "ref_col = bpy.data.collections.new('ReferenceBody')",
                "bpy.context.scene.collection.children.link(ref_col)",
                f"rig_ops.import_skinned_glb_to_rig(bpy.context, Path({json.dumps(str(body_glb_path))}), arm_obj, bone_names, collection=ref_col, name_prefix='Ref_', is_reference_body=True)",
            ]
        lines = [
            "import bpy",
            "from pathlib import Path",
            "bpy.ops.wm.read_factory_settings(use_empty=True)",
            *_sanctuary_tools_bootstrap_lines(repo_root),
            *_rig_build_lines(bones, context_mode="clothing"),
            *ref_lines,
            "outfit_col = bpy.data.collections.new('Outfit')",
            "bpy.context.scene.collection.children.link(outfit_col)",
            f"rig_ops.import_skinned_glb_to_rig(bpy.context, Path({json.dumps(str(worn_glb_path))}), arm_obj, bone_names, collection=outfit_col, is_reference_body=False)",
            f"bpy.context.scene.sanctuary_mesh_export_relpath = {json.dumps(staged_relpath)}",
            f"bpy.context.scene['oasis_model_editor_id'] = {json.dumps(editor_id)}",
            f"bpy.context.scene['oasis_model_glb_relpath'] = {json.dumps(staged_relpath)}",
            f"bpy.ops.wm.save_as_mainfile(filepath={json.dumps(str(blend_path))})",
        ]
        _run_blender_build_script(dcc_exe, blend_path, "\n".join(lines) + "\n", "clothing scene")
        created_blend = True

    pid = _launch_blender_gui(
        dcc_exe,
        blend_path,
        repo_root,
        is_animation=False,
        rig_mode="clothing",
        model_glb_relpath=staged_relpath,
    )
    return {
        "ok": True,
        "pid": pid,
        "dcc_exe": str(dcc_exe),
        "editor_id": editor_id,
        "blend_path": str(blend_path),
        "created_blend": created_blend,
        "glb_path": str(worn_glb_path),
        "rig_mode": "clothing",
        "shared_rig": "OasisHumanoid",
    }


def bake_pbr_maps_headless(
    *,
    input_path: Path,
    out_dir: Path,
    slug: str,
    resolution: int = 1024,
    ao_distance: float = 0.45,
    samples: int = 32,
    repack_uvs: bool = False,
    export_glb_path: Path | None = None,
    timeout_s: int = 240,
) -> dict[str, Any]:
    """Run headless Blender Cycles to bake Oasis Diffuse, Normal, and PBR (R=SSS, G=Roughness, B=AO) PNGs."""
    dcc_exe = detect_dcc_executable()
    if not dcc_exe:
        raise FileNotFoundError(
            "No Blender executable found. Install Blender or set BLENDER_EXE / OASIS_DCC_EXE."
        )
    src = Path(input_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Bake input file not found: {src}")
    baker_script = Path(__file__).resolve().parent / "blender" / "oasis_studio" / "tex_ops.py"
    if not baker_script.is_file():
        raise FileNotFoundError(f"Oasis Cycles baker script missing: {baker_script}")

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(dcc_exe),
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        str(baker_script),
        "--",
        "--input",
        str(src),
        "--out-dir",
        str(out_dir),
        "--slug",
        slug,
        "--resolution",
        str(max(128, min(4096, int(resolution)))),
        "--ao-distance",
        str(max(0.05, float(ao_distance))),
        "--samples",
        str(max(4, int(samples))),
    ]
    if repack_uvs:
        cmd.append("--repack-uvs")
    if export_glb_path is not None:
        cmd.extend(["--export-glb", str(Path(export_glb_path).resolve())])

    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    marker = "OASIS_BAKE_RESULT:"
    parsed: dict[str, Any] | None = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith(marker):
            parsed = json.loads(line[len(marker) :])
            break
    if proc.returncode != 0 or not parsed or not parsed.get("ok"):
        detail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-2000:]
        raise RuntimeError(f"Blender PBR bake failed (exit {proc.returncode}): {detail}")
    return parsed
