"""Animation Form I/O and rigged character .glb export/import for Oasis Builder."""

from __future__ import annotations

import json
import math
import struct
from typing import Any

import yaml

_GLB_MAGIC = 0x46546C67
_GLB_VERSION = 2
_CHUNK_JSON = 0x4E4F534A
_CHUNK_BIN = 0x004E4942


def quat_normalize(q: list[float] | tuple[float, float, float, float]) -> list[float]:
    n2 = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]
    if n2 <= 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    inv = 1.0 / math.sqrt(n2)
    return [q[0] * inv, q[1] * inv, q[2] * inv, q[3] * inv]


def quat_mul(a: list[float], b: list[float]) -> list[float]:
    return [
        a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
        a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
        a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
        a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
    ]


def quat_from_euler_xyz_deg(deg: list[float]) -> list[float]:
    hx = math.radians(float(deg[0])) * 0.5
    hy = math.radians(float(deg[1])) * 0.5
    hz = math.radians(float(deg[2])) * 0.5
    qx = [math.sin(hx), 0.0, 0.0, math.cos(hx)]
    qy = [0.0, math.sin(hy), 0.0, math.cos(hy)]
    qz = [0.0, 0.0, math.sin(hz), math.cos(hz)]
    return quat_normalize(quat_mul(qz, quat_mul(qy, qx)))


def quat_to_euler_xyz_deg(q_in: list[float]) -> list[float]:
    x, y, z, w = quat_normalize(q_in)
    r00 = 1.0 - 2.0 * (y * y + z * z)
    r10 = 2.0 * (x * y + w * z)
    r20 = 2.0 * (x * z - w * y)
    r21 = 2.0 * (y * z + w * x)
    r22 = 1.0 - 2.0 * (x * x + y * y)
    sin_y = max(-1.0, min(1.0, -r20))
    ry = math.asin(sin_y)
    if abs(math.cos(ry)) > 1e-5:
        rx = math.atan2(r21, r22)
        rz = math.atan2(r10, r00)
    else:
        r11 = 1.0 - 2.0 * (x * x + z * z)
        r12 = 2.0 * (y * z - w * x)
        rx = math.atan2(-r12, r11)
        rz = 0.0
    return [
        round(math.degrees(rx), 3),
        round(math.degrees(ry), 3),
        round(math.degrees(rz), 3),
    ]


def load_skeleton_def(resolve_vfs_fn) -> dict[str, Any]:
    glb_disk = resolve_vfs_fn("meshes/actors/humanoid/skeleton.glb")
    if glb_disk is None or not glb_disk.is_file():
        raise FileNotFoundError("meshes/actors/humanoid/skeleton.glb not found in VFS")
    gltf, _ = _unpack_glb_chunks(glb_disk.read_bytes())
    nodes = gltf.get("nodes") or []
    parent_of: dict[int, int] = {}
    for pi, n in enumerate(nodes):
        for ci in n.get("children") or []:
            parent_of[int(ci)] = pi
    skins = gltf.get("skins") or []
    joint_indices = [int(j) for j in skins[0].get("joints", [])] if skins else list(range(len(nodes)))
    bones: list[dict[str, Any]] = []
    for ni in joint_indices:
        if ni < 0 or ni >= len(nodes):
            continue
        node = nodes[ni]
        name = str(node.get("name") or "").strip()
        if not name:
            continue
        pi = parent_of.get(ni)
        pname = str(nodes[pi].get("name") or "").strip() if pi is not None and 0 <= pi < len(nodes) else None
        tr = node.get("translation")
        rest_pos = [float(tr[0]), float(tr[1]), float(tr[2])] if isinstance(tr, list) and len(tr) >= 3 else [0.0, 0.0, 0.0]
        bones.append({"name": name, "parent": pname or None, "rest_pos": rest_pos})
    aliases = ((gltf.get("extras") or {}).get("retarget_aliases")) or {}
    return {"schema_version": 1, "bones": bones, "retarget_aliases": aliases}


def _resolve_bone_name(raw_name: str, skel_def: dict[str, Any]) -> str | None:
    bone_names = {b["name"] for b in skel_def.get("bones", [])}
    if raw_name in bone_names:
        return raw_name
    aliases = skel_def.get("retarget_aliases") or {}
    if raw_name in aliases and aliases[raw_name] in bone_names:
        return aliases[raw_name]
    if ":" in raw_name:
        stripped = raw_name.split(":", 1)[-1]
        if stripped in bone_names:
            return stripped
        if stripped in aliases and aliases[stripped] in bone_names:
            return aliases[stripped]
    return None


def _unpack_glb_chunks(raw: bytes) -> tuple[dict[str, Any], bytes]:
    if len(raw) < 20:
        raise ValueError("Invalid .glb: file too short")
    magic, version, _total = struct.unpack_from("<3I", raw, 0)
    if magic != _GLB_MAGIC or version != _GLB_VERSION:
        raise ValueError(f"Invalid .glb header (magic=0x{magic:x}, version={version})")
    pos = 12
    gltf: dict[str, Any] | None = None
    bin_chunk = b""
    while pos + 8 <= len(raw):
        clen, ctype = struct.unpack_from("<2I", raw, pos)
        pos += 8
        if pos + clen > len(raw):
            raise ValueError("Truncated .glb chunk")
        chunk = raw[pos : pos + clen]
        pos += clen
        if ctype == _CHUNK_JSON:
            gltf = json.loads(chunk.decode("utf-8"))
        elif ctype == _CHUNK_BIN:
            bin_chunk = chunk
    if gltf is None:
        raise ValueError(".glb missing JSON chunk")
    return gltf, bin_chunk


def _pack_glb_chunks(gltf: dict[str, Any], bin_data: bytearray) -> bytes:
    while len(bin_data) % 4 != 0:
        bin_data.append(0)
    if gltf.get("buffers"):
        gltf["buffers"][0]["byteLength"] = len(bin_data)
    else:
        gltf["buffers"] = [{"byteLength": len(bin_data)}]
    json_bytes = bytearray(json.dumps(gltf, separators=(",", ":")).encode("utf-8"))
    while len(json_bytes) % 4 != 0:
        json_bytes.append(0x20)
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_data)
    header = struct.pack("<3I", _GLB_MAGIC, _GLB_VERSION, total_len)
    c_json = struct.pack("<2I", len(json_bytes), _CHUNK_JSON) + bytes(json_bytes)
    c_bin = struct.pack("<2I", len(bin_data), _CHUNK_BIN) + bytes(bin_data)
    return header + c_json + c_bin


def parse_animation_glb_bytes(
    raw: bytes, skel_def: dict[str, Any]
) -> tuple[float, bool | None, dict[str, list[dict[str, Any]]]]:
    gltf, bin_chunk = _unpack_glb_chunks(raw)
    animations = gltf.get("animations") or []
    if not animations:
        raise ValueError("Uploaded .glb contains no animation channels")
    anim = animations[0]
    nodes = gltf.get("nodes") or []
    accessors = gltf.get("accessors") or []
    buffer_views = gltf.get("bufferViews") or []

    def _read_floats(acc_idx: int, comps: int) -> list[float]:
        acc = accessors[acc_idx]
        if int(acc.get("componentType", 0)) != 5126:
            raise ValueError(f"Unsupported animation accessor componentType {acc.get('componentType')}")
        bv = buffer_views[acc["bufferView"]]
        count = int(acc["count"])
        b_off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        stride = int(bv.get("byteStride") or (comps * 4))
        vals: list[float] = []
        for i in range(count):
            vals.extend(struct.unpack_from(f"<{comps}f", bin_chunk, b_off + i * stride))
        return vals

    bone_rot: dict[str, list[tuple[float, list[float]]]] = {}
    bone_pos: dict[str, list[tuple[float, list[float]]]] = {}
    max_t = 0.0

    for ch in anim.get("channels") or []:
        target = ch.get("target") or {}
        node_idx = target.get("node")
        path = target.get("path")
        if node_idx is None or node_idx >= len(nodes):
            continue
        node = nodes[node_idx]
        raw_name = node.get("name")
        if not raw_name:
            continue
        bone_name = _resolve_bone_name(str(raw_name), skel_def)
        if not bone_name:
            continue
        samp = anim["samplers"][ch["sampler"]]
        times = _read_floats(samp["input"], 1)
        if times:
            max_t = max(max_t, max(times))
        if path == "rotation":
            vals = _read_floats(samp["output"], 4)
            rlist = bone_rot.setdefault(bone_name, [])
            for i, t in enumerate(times):
                q = quat_normalize(vals[i * 4 : i * 4 + 4])
                rlist.append((round(float(t), 4), [round(c, 6) for c in q]))
        elif path == "translation":
            vals = _read_floats(samp["output"], 3)
            node_rest = node.get("translation")
            plist = bone_pos.setdefault(bone_name, [])
            for i, t in enumerate(times):
                vx, vy, vz = vals[i * 3 : i * 3 + 3]
                if isinstance(node_rest, list) and len(node_rest) >= 3:
                    off = [vx - float(node_rest[0]), vy - float(node_rest[1]), vz - float(node_rest[2])]
                else:
                    off = [vx, vy, vz]
                plist.append((round(float(t), 4), [round(c, 5) for c in off]))

    tracks: dict[str, list[dict[str, Any]]] = {}
    for bone, rkeys in bone_rot.items():
        pkeys = bone_pos.pop(bone, [])
        kfs: list[dict[str, Any]] = []
        for t, q in rkeys:
            pos_off = [0.0, 0.0, 0.0]
            if pkeys:
                nearest = min(pkeys, key=lambda item: abs(item[0] - t))
                pos_off = nearest[1]
            entry: dict[str, Any] = {
                "time_s": t,
                "rot_deg": quat_to_euler_xyz_deg(q),
                "rot_quat": q,
            }
            if any(abs(v) > 1e-4 for v in pos_off):
                entry["pos_offset"] = pos_off
            kfs.append(entry)
        tracks[bone] = kfs

    for bone, pkeys in bone_pos.items():
        kfs = []
        for t, pos_off in pkeys:
            entry = {
                "time_s": t,
                "rot_deg": [0.0, 0.0, 0.0],
                "rot_quat": [0.0, 0.0, 0.0, 1.0],
            }
            if any(abs(v) > 1e-4 for v in pos_off):
                entry["pos_offset"] = pos_off
            kfs.append(entry)
        tracks[bone] = kfs

    if not tracks:
        raise ValueError("No humanoid skeleton bone tracks matched in uploaded .glb")

    looping_opt = (anim.get("extras") or {}).get("looping")
    return round(max(0.05, max_t), 4), (bool(looping_opt) if looping_opt is not None else None), tracks


def normalize_tracks_payload(raw_tracks: dict[str, Any], skel_def: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    valid_bones = {b["name"] for b in skel_def.get("bones", [])}
    out: dict[str, list[dict[str, Any]]] = {}
    for bone, raw_keys in (raw_tracks or {}).items():
        if bone not in valid_bones or not isinstance(raw_keys, list) or not raw_keys:
            continue
        cleaned_keys: list[dict[str, Any]] = []
        for k in raw_keys:
            if not isinstance(k, dict):
                continue
            t = max(0.0, round(float(k.get("time_s", 0.0)), 4))
            rdeg_raw = k.get("rot_deg") or [0.0, 0.0, 0.0]
            rdeg = [round(float(rdeg_raw[i]), 3) if i < len(rdeg_raw) else 0.0 for i in range(3)]
            entry: dict[str, Any] = {"time_s": t, "rot_deg": rdeg}
            rq = k.get("rot_quat")
            if isinstance(rq, list) and len(rq) == 4:
                # Only keep explicit rot_quat if rot_deg wasn't edited away from it
                expected_deg = quat_to_euler_xyz_deg([float(c) for c in rq])
                if max(abs(expected_deg[i] - rdeg[i]) for i in range(3)) < 0.05:
                    entry["rot_quat"] = [round(c, 6) for c in quat_normalize([float(c) for c in rq])]
            po_raw = k.get("pos_offset")
            if isinstance(po_raw, list) and len(po_raw) >= 3:
                po = [round(float(po_raw[i]), 5) for i in range(3)]
                if any(abs(v) > 1e-4 for v in po):
                    entry["pos_offset"] = po
            cleaned_keys.append(entry)
        if cleaned_keys:
            cleaned_keys.sort(key=lambda item: item["time_s"])
            out[bone] = cleaned_keys
    return out


def read_animation_form_tracks(rec: dict[str, Any], resolve_vfs_fn) -> dict[str, Any]:
    skel_def = load_skeleton_def(resolve_vfs_fn)
    data = rec.get("data") or {}
    inline_tracks = data.get("tracks") or {}
    duration_s = float(data.get("duration_s") or 0.6)
    looping = bool(data.get("looping", False))

    if inline_tracks:
        norm = normalize_tracks_payload(inline_tracks, skel_def)
        # Fill in rot_deg when only rot_quat was stored
        for keys in norm.values():
            for k in keys:
                if "rot_quat" in k and k.get("rot_deg") == [0.0, 0.0, 0.0]:
                    k["rot_deg"] = quat_to_euler_xyz_deg(k["rot_quat"])
        return {
            "clip_name": data.get("clip_name") or "",
            "category": data.get("category") or "Custom",
            "duration_s": round(duration_s, 4),
            "looping": looping,
            "full_body": bool(data.get("full_body", False)),
            "preview_weapon": data.get("preview_weapon"),
            "clip_path": data.get("clip_path"),
            "tracks": norm,
        }

    clip_path = data.get("clip_path")
    if clip_path:
        disk = resolve_vfs_fn(clip_path)
        if disk is None or not disk.is_file():
            raise FileNotFoundError(f"Animation clip_path '{clip_path}' not found in VFS")
        if clip_path.endswith(".anim.yaml"):
            parsed = yaml.safe_load(disk.read_text(encoding="utf-8")) or {}
            tracks = normalize_tracks_payload(parsed.get("tracks") or {}, skel_def)
            dur = float(parsed.get("duration_s") or duration_s)
            return {
                "clip_name": data.get("clip_name") or parsed.get("name") or "",
                "category": data.get("category") or "Custom",
                "duration_s": round(dur, 4),
                "looping": looping,
                "full_body": bool(data.get("full_body", False)),
                "preview_weapon": data.get("preview_weapon"),
                "clip_path": clip_path,
                "tracks": tracks,
            }
        if clip_path.endswith(".glb"):
            dur, _loop_opt, tracks = parse_animation_glb_bytes(disk.read_bytes(), skel_def)
            return {
                "clip_name": data.get("clip_name") or "",
                "category": data.get("category") or "Custom",
                "duration_s": dur,
                "looping": looping,
                "full_body": bool(data.get("full_body", False)),
                "preview_weapon": data.get("preview_weapon"),
                "clip_path": clip_path,
                "tracks": tracks,
            }

    return {
        "clip_name": data.get("clip_name") or "",
        "category": data.get("category") or "Custom",
        "duration_s": round(duration_s, 4),
        "looping": looping,
        "full_body": bool(data.get("full_body", False)),
        "preview_weapon": data.get("preview_weapon"),
        "clip_path": clip_path,
        "tracks": {},
    }


def export_rigged_animation_glb_bytes(rec: dict[str, Any], resolve_vfs_fn) -> bytes:
    """Exports a standalone rigged character + animation glTF 2.0 binary (.glb) for Blender / Mixar / Blockbench."""
    skel_def = load_skeleton_def(resolve_vfs_fn)
    resolved = read_animation_form_tracks(rec, resolve_vfs_fn)
    body_disk = resolve_vfs_fn("meshes/actors/humanoid/male_body.glb")
    if body_disk is None or not body_disk.is_file():
        raise FileNotFoundError("meshes/actors/humanoid/male_body.glb not found in VFS")

    gltf, base_bin = _unpack_glb_chunks(body_disk.read_bytes())
    bin_data = bytearray(base_bin)
    buffer_views: list[dict[str, Any]] = list(gltf.get("bufferViews") or [])
    accessors: list[dict[str, Any]] = list(gltf.get("accessors") or [])

    def _append_bytes(payload: bytes) -> int:
        while len(bin_data) % 4 != 0:
            bin_data.append(0)
        off = len(bin_data)
        bin_data.extend(payload)
        bv_idx = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": off, "byteLength": len(payload)})
        return bv_idx

    bones = skel_def.get("bones") or []
    name_to_bone_idx = {b["name"]: i for i, b in enumerate(bones)}

    # Joint nodes live at glTF node indices 1..N; node 0 is the skinned mesh
    nodes: list[dict[str, Any]] = [{"name": "HumanoidBody", "mesh": 0, "skin": 0}]
    children_by_bone: dict[int, list[int]] = {i: [] for i in range(len(bones))}
    world_rest: list[list[float]] = [[0.0, 0.0, 0.0] for _ in bones]

    for i, b in enumerate(bones):
        rp = [float(v) for v in (b.get("rest_pos") or [0.0, 0.0, 0.0])]
        parent_name = b.get("parent")
        if parent_name and parent_name in name_to_bone_idx:
            pi = name_to_bone_idx[parent_name]
            children_by_bone[pi].append(i + 1)
            world_rest[i] = [world_rest[pi][0] + rp[0], world_rest[pi][1] + rp[1], world_rest[pi][2] + rp[2]]
        else:
            world_rest[i] = list(rp)

    for i, b in enumerate(bones):
        rp = [float(v) for v in (b.get("rest_pos") or [0.0, 0.0, 0.0])]
        nd: dict[str, Any] = {
            "name": b["name"],
            "translation": rp,
            "rotation": [0.0, 0.0, 0.0, 1.0],
        }
        if children_by_bone[i]:
            nd["children"] = children_by_bone[i]
        nodes.append(nd)

    # Inverse bind matrices (67 column-major 4x4 float32 translation(-world_rest))
    ibm_floats: list[float] = []
    for wr in world_rest:
        ibm_floats.extend([
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            -wr[0], -wr[1], -wr[2], 1.0,
        ])
    ibm_bv = _append_bytes(struct.pack(f"<{len(ibm_floats)}f", *ibm_floats))
    ibm_acc = len(accessors)
    accessors.append({
        "bufferView": ibm_bv,
        "byteOffset": 0,
        "componentType": 5126,
        "count": len(bones),
        "type": "MAT4",
    })

    gltf["nodes"] = nodes
    gltf["scenes"] = [{"nodes": [0, 1]}]
    gltf["scene"] = 0
    gltf["skins"] = [{
        "name": "HumanoidArmature",
        "skeleton": 1,
        "joints": [i + 1 for i in range(len(bones))],
        "inverseBindMatrices": ibm_acc,
    }]

    samplers: list[dict[str, Any]] = []
    channels: list[dict[str, Any]] = []
    tracks = resolved.get("tracks") or {}

    for bone_name, keys in tracks.items():
        if bone_name not in name_to_bone_idx or not keys:
            continue
        bi = name_to_bone_idx[bone_name]
        node_idx = bi + 1
        rest_p = [float(v) for v in (bones[bi].get("rest_pos") or [0.0, 0.0, 0.0])]

        times = [float(k["time_s"]) for k in keys]
        t_bv = _append_bytes(struct.pack(f"<{len(times)}f", *times))
        t_acc = len(accessors)
        accessors.append({
            "bufferView": t_bv,
            "byteOffset": 0,
            "componentType": 5126,
            "count": len(times),
            "type": "SCALAR",
            "min": [min(times)],
            "max": [max(times)],
        })

        rot_floats: list[float] = []
        for k in keys:
            rq = k.get("rot_quat")
            q = quat_normalize([float(c) for c in rq]) if (isinstance(rq, list) and len(rq) == 4) else quat_from_euler_xyz_deg(k.get("rot_deg") or [0.0, 0.0, 0.0])
            rot_floats.extend(q)
        r_bv = _append_bytes(struct.pack(f"<{len(rot_floats)}f", *rot_floats))
        r_acc = len(accessors)
        accessors.append({
            "bufferView": r_bv,
            "byteOffset": 0,
            "componentType": 5126,
            "count": len(times),
            "type": "VEC4",
        })
        r_samp = len(samplers)
        samplers.append({"input": t_acc, "output": r_acc, "interpolation": "LINEAR"})
        channels.append({"sampler": r_samp, "target": {"node": node_idx, "path": "rotation"}})

        if any(any(abs(float(v)) > 1e-4 for v in (k.get("pos_offset") or [0.0, 0.0, 0.0])) for k in keys):
            pos_floats: list[float] = []
            for k in keys:
                po = k.get("pos_offset") or [0.0, 0.0, 0.0]
                pos_floats.extend([rest_p[0] + float(po[0]), rest_p[1] + float(po[1]), rest_p[2] + float(po[2])])
            p_bv = _append_bytes(struct.pack(f"<{len(pos_floats)}f", *pos_floats))
            p_acc = len(accessors)
            accessors.append({
                "bufferView": p_bv,
                "byteOffset": 0,
                "componentType": 5126,
                "count": len(times),
                "type": "VEC3",
            })
            p_samp = len(samplers)
            samplers.append({"input": t_acc, "output": p_acc, "interpolation": "LINEAR"})
            channels.append({"sampler": p_samp, "target": {"node": node_idx, "path": "translation"}})

    gltf["bufferViews"] = buffer_views
    gltf["accessors"] = accessors
    if channels:
        gltf["animations"] = [{
            "name": resolved.get("clip_name") or "animation",
            "samplers": samplers,
            "channels": channels,
            "extras": {"looping": bool(resolved.get("looping", False))},
        }]
    return _pack_glb_chunks(gltf, bin_data)
