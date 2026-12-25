"""Pure-Python + NumPy glTF 2.0 (.glb) chunk I/O & canonical 91-bone skeleton binding."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import numpy as np

_GLB_MAGIC = 0x46546C67
_CHUNK_JSON = 0x4E4F534A
_CHUNK_BIN = 0x004E4942

_COMP_DTYPE = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}
_TYPE_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def parse_glb(raw: bytes) -> tuple[dict[str, Any], bytes]:
    if len(raw) < 20:
        raise ValueError("Invalid GLB: file too short")
    magic, ver, _ = struct.unpack_from("<3I", raw, 0)
    if magic != _GLB_MAGIC or ver != 2:
        raise ValueError(f"Invalid GLB header: magic=0x{magic:x} ver={ver}")
    off = 12
    gltf: dict[str, Any] | None = None
    bb = b""
    while off + 8 <= len(raw):
        clen, ctype = struct.unpack_from("<2I", raw, off)
        off += 8
        chunk = raw[off : off + clen]
        off += clen
        if ctype == _CHUNK_JSON:
            gltf = json.loads(chunk.decode("utf-8").rstrip(" \0"))
        elif ctype == _CHUNK_BIN:
            bb = chunk
    if gltf is None:
        raise ValueError("Invalid GLB: missing JSON chunk")
    return gltf, bb


def pack_glb(gltf: dict[str, Any], bb: bytes | bytearray) -> bytes:
    buf = bytearray(bb)
    while len(buf) % 4 != 0:
        buf.append(0)
    for bv in gltf.get("bufferViews") or []:
        if "byteOffset" not in bv:
            bv["byteOffset"] = 0
    gltf["buffers"] = [{"byteLength": len(buf)}]
    jb = bytearray(json.dumps(gltf, separators=(",", ":")).encode("utf-8"))
    while len(jb) % 4 != 0:
        jb.append(0x20)
    total = 12 + 8 + len(jb) + 8 + len(buf)
    return (
        struct.pack("<3I", _GLB_MAGIC, 2, total)
        + struct.pack("<2I", len(jb), _CHUNK_JSON)
        + bytes(jb)
        + struct.pack("<2I", len(buf), _CHUNK_BIN)
        + bytes(buf)
    )


def read_accessor(gltf: dict[str, Any], bb: bytes, acc_idx: int) -> np.ndarray:
    acc = gltf["accessors"][acc_idx]
    cnt = int(acc["count"])
    dt = np.dtype(_COMP_DTYPE[int(acc["componentType"])])
    w = _TYPE_WIDTH[str(acc["type"])]
    if cnt == 0:
        return np.zeros((0, w) if w > 1 else (0,), dtype=dt)
    if acc.get("bufferView") is not None:
        bv = gltf["bufferViews"][int(acc["bufferView"])]
        off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        stride = int(bv.get("byteStride") or 0)
        elem = dt.itemsize * w
        if stride in (0, elem):
            arr = np.frombuffer(bb, dtype=dt, count=cnt * w, offset=off).copy()
            if w > 1:
                arr = arr.reshape((cnt, w))
        else:
            arr = np.empty((cnt, w) if w > 1 else (cnt,), dtype=dt)
            for i in range(cnt):
                row = np.frombuffer(bb, dtype=dt, count=w, offset=off + i * stride)
                arr[i] = row if w > 1 else row[0]
    else:
        arr = np.zeros((cnt, w) if w > 1 else (cnt,), dtype=dt)

    sparse = acc.get("sparse")
    if isinstance(sparse, dict) and int(sparse.get("count") or 0) > 0:
        sp_n = int(sparse["count"])
        si = sparse["indices"]
        si_bv = gltf["bufferViews"][int(si["bufferView"])]
        si_off = int(si_bv.get("byteOffset", 0)) + int(si.get("byteOffset", 0))
        sp_idx = np.frombuffer(bb, dtype=np.dtype(_COMP_DTYPE[int(si["componentType"])]), count=sp_n, offset=si_off)
        sv = sparse["values"]
        sv_bv = gltf["bufferViews"][int(sv["bufferView"])]
        sv_off = int(sv_bv.get("byteOffset", 0)) + int(sv.get("byteOffset", 0))
        sp_val = np.frombuffer(bb, dtype=dt, count=sp_n * w, offset=sv_off)
        if w > 1:
            sp_val = sp_val.reshape((sp_n, w))
        arr[sp_idx] = sp_val
    return arr


def load_skeleton_info(skeleton_glb_path: Path) -> dict[str, Any]:
    gltf, _ = parse_glb(Path(skeleton_glb_path).read_bytes())
    nodes = gltf.get("nodes") or []
    parent_of: dict[int, int] = {}
    for pi, nd in enumerate(nodes):
        for ci in nd.get("children") or []:
            parent_of[int(ci)] = pi
    skins = gltf.get("skins") or []
    joint_indices = [int(j) for j in skins[0].get("joints", [])] if skins else list(range(len(nodes)))

    bones: list[dict[str, Any]] = []
    world_pos: dict[str, tuple[float, float, float]] = {}
    for ni in joint_indices:
        nd = nodes[ni]
        name = str(nd.get("name") or f"joint_{ni}")
        pi = parent_of.get(ni)
        pname = str(nodes[pi].get("name")) if pi is not None and 0 <= pi < len(nodes) else None
        tr = nd.get("translation") or [0.0, 0.0, 0.0]
        loc = (float(tr[0]), float(tr[1]), float(tr[2]))
        rr = nd.get("rotation") or [0.0, 0.0, 0.0, 1.0]
        r_quat = (float(rr[0]), float(rr[1]), float(rr[2]), float(rr[3]))
        if pname and pname in world_pos:
            pw = world_pos[pname]
            wp = (pw[0] + loc[0], pw[1] + loc[1], pw[2] + loc[2])
        else:
            wp = loc
        world_pos[name] = wp
        bones.append({"name": name, "parent": pname, "rest_pos": list(loc), "rest_rot": list(r_quat), "world_pos": list(wp)})

    return {
        "bones": bones,
        "names": [b["name"] for b in bones],
        "world_pos": world_pos,
        "nodes": nodes,
        "extras": gltf.get("extras") or {},
    }


def translation_ibm(wp: tuple[float, float, float]) -> np.ndarray:
    m = np.eye(4, dtype=np.float32)
    m[3, 0] = -float(wp[0])
    m[3, 1] = -float(wp[1])
    m[3, 2] = -float(wp[2])
    return m.reshape(16)


def canonicalize_skinned_glb_to_skeleton(
    glb_path: Path,
    skeleton_glb_path: Path,
    *,
    require_skin: bool = True,
) -> None:
    """Remap JOINTS_0/WEIGHTS_0 and rebuild skins[0] to exact canonical skeleton.glb joint order (0..N-1)."""
    skel = load_skeleton_info(skeleton_glb_path)
    skel_names: list[str] = skel["names"]
    skel_world: dict[str, tuple[float, float, float]] = skel["world_pos"]
    name_to_canon = {nm: i for i, nm in enumerate(skel_names)}
    parent_by_name = {b["name"]: b["parent"] for b in skel["bones"]}

    gltf, bb_raw = parse_glb(Path(glb_path).read_bytes())
    bb = bytearray(bb_raw)
    nodes = gltf.get("nodes") or []
    skins = gltf.get("skins") or []
    if not skins:
        if require_skin:
            raise ValueError(f"Exported skinned GLB '{glb_path.name}' has 0 skins[] (armature export dropped skinning)")
        # Ensure bufferView byteOffsets even on static GLBs
        Path(glb_path).write_bytes(pack_glb(gltf, bb))
        return

    skin = skins[0]
    old_joints = [int(j) for j in skin.get("joints") or []]
    old_to_canon: dict[int, int] = {}
    for oi, ni in enumerate(old_joints):
        nm = str(nodes[ni].get("name") or "") if 0 <= ni < len(nodes) else ""
        if nm in name_to_canon:
            old_to_canon[oi] = name_to_canon[nm]
        else:
            # Walk up parent chain in skeleton or fallback to Root (0)
            cur = parent_by_name.get(nm)
            while cur and cur not in name_to_canon:
                cur = parent_by_name.get(cur)
            old_to_canon[oi] = name_to_canon.get(cur or "", 0)

    def _append_bin(raw_bytes: bytes, target: int | None = None) -> int:
        while len(bb) % 4 != 0:
            bb.append(0)
        off = len(bb)
        bb.extend(raw_bytes)
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": off, "byteLength": len(raw_bytes)}
        if target is not None:
            bv["target"] = target
        gltf.setdefault("bufferViews", []).append(bv)
        return len(gltf["bufferViews"]) - 1

    # Remap JOINTS_0 and re-normalize WEIGHTS_0 across every primitive
    for mesh in gltf.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            if "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs:
                if require_skin:
                    raise ValueError(f"Exported skinned GLB '{glb_path.name}' primitive lacks JOINTS_0/WEIGHTS_0")
                continue
            j_arr = read_accessor(gltf, bytes(bb), int(attrs["JOINTS_0"])).astype(np.int64)
            w_arr = read_accessor(gltf, bytes(bb), int(attrs["WEIGHTS_0"])).astype(np.float32)
            if require_skin and (len(w_arr) == 0 or float(w_arr.sum(axis=1).max()) <= 1e-5):
                raise ValueError(f"Exported skinned GLB '{glb_path.name}' has all-zero WEIGHTS_0")
            n_v = len(j_arr)
            new_j = np.zeros((n_v, 4), dtype=np.uint8 if len(skel_names) <= 255 else np.uint16)
            new_w = np.zeros((n_v, 4), dtype=np.float32)
            for vi in range(n_v):
                acc_w: dict[int, float] = {}
                for k in range(4):
                    wk = float(w_arr[vi, k])
                    if wk <= 1e-6:
                        continue
                    cj = old_to_canon.get(int(j_arr[vi, k]), 0)
                    acc_w[cj] = acc_w.get(cj, 0.0) + wk
                if not acc_w:
                    acc_w[0] = 1.0
                top4 = sorted(acc_w.items(), key=lambda kv: kv[1], reverse=True)[:4]
                tot = sum(w for _, w in top4) or 1.0
                for k, (cj, wk) in enumerate(top4):
                    new_j[vi, k] = cj
                    new_w[vi, k] = wk / tot

            j_comp = 5121 if new_j.dtype == np.uint8 else 5123
            jbv = _append_bin(new_j.tobytes(), target=34962)
            gltf["accessors"].append({
                "bufferView": jbv,
                "byteOffset": 0,
                "componentType": j_comp,
                "count": n_v,
                "type": "VEC4",
            })
            attrs["JOINTS_0"] = len(gltf["accessors"]) - 1

            wbv = _append_bin(new_w.tobytes(), target=34962)
            gltf["accessors"].append({
                "bufferView": wbv,
                "byteOffset": 0,
                "componentType": 5126,
                "count": n_v,
                "type": "VEC4",
            })
            attrs["WEIGHTS_0"] = len(gltf["accessors"]) - 1

    # Copy canonical skeleton.glb node transforms and exact inverseBindMatrices
    skel_gltf, skel_bb = parse_glb(Path(skeleton_glb_path).read_bytes())
    skel_nodes_raw = skel_gltf.get("nodes") or []
    skel_node_by_name = {str(nd.get("name") or ""): nd for nd in skel_nodes_raw}
    skel_ibm_by_name: dict[str, np.ndarray] = {}
    if skel_gltf.get("skins"):
        s0 = skel_gltf["skins"][0]
        if "inverseBindMatrices" in s0:
            raw_ibms = read_accessor(skel_gltf, skel_bb, int(s0["inverseBindMatrices"])).astype("<f4")
            for k, j_ni in enumerate(s0.get("joints") or []):
                if k < len(raw_ibms) and 0 <= int(j_ni) < len(skel_nodes_raw):
                    jnm = str(skel_nodes_raw[int(j_ni)].get("name") or "")
                    if jnm:
                        skel_ibm_by_name[jnm] = raw_ibms[k].reshape(16)

    # Rebuild canonical skeleton nodes & skins[0]
    mesh_nodes = [nd for nd in nodes if "mesh" in nd]
    new_nodes: list[dict[str, Any]] = []
    children_of: dict[str, list[int]] = {nm: [] for nm in skel_names}
    for b in skel["bones"]:
        if b["parent"] in children_of:
            children_of[b["parent"]].append(name_to_canon[b["name"]])
    for b in skel["bones"]:
        src_nd = skel_node_by_name.get(b["name"]) or {}
        nd: dict[str, Any] = {
            "name": b["name"],
            "translation": list(src_nd.get("translation") or [round(float(x), 6) for x in b["rest_pos"]]),
        }
        if "rotation" in src_nd:
            nd["rotation"] = list(src_nd["rotation"])
        if "scale" in src_nd:
            nd["scale"] = list(src_nd["scale"])
        if children_of[b["name"]]:
            nd["children"] = children_of[b["name"]]
        new_nodes.append(nd)

    mesh_node_indices: list[int] = []
    for mnd in mesh_nodes:
        clean_mnd = {"name": mnd.get("name") or "Mesh", "mesh": mnd["mesh"], "skin": 0}
        mesh_node_indices.append(len(new_nodes))
        new_nodes.append(clean_mnd)

    ibms = np.stack(
        [skel_ibm_by_name.get(nm, translation_ibm(skel_world[nm])) for nm in skel_names],
        axis=0,
    ).astype("<f4")
    ibm_bv = _append_bin(ibms.tobytes())
    gltf["accessors"].append({
        "bufferView": ibm_bv,
        "byteOffset": 0,
        "componentType": 5126,
        "count": len(skel_names),
        "type": "MAT4",
    })
    ibm_acc = len(gltf["accessors"]) - 1

    gltf["nodes"] = new_nodes
    gltf["skins"] = [{"name": "OasisHumanoid", "joints": list(range(len(skel_names))), "inverseBindMatrices": ibm_acc}]
    gltf["scene"] = 0
    gltf["scenes"] = [{"name": "Scene", "nodes": [0, *mesh_node_indices]}]

    Path(glb_path).write_bytes(pack_glb(gltf, bb))


def weld_seam_normals_between_glbs(
    body_glb_path: Path,
    head_glb_path: Path,
    *,
    body_seam_indices: list[int] | None = None,
    head_seam_indices: list[int] | None = None,
    write_body: bool = True,
    write_head: bool = True,
    match_tol_m: float = 5e-4,
) -> float:
    """Weld Basis NORMAL and shared morph target NORMAL deltas identically across matched head/body seam pairs.

    Returns the maximum seam normal angle error (degrees) after welding.
    """
    import math

    bg, bbb_raw = parse_glb(Path(body_glb_path).read_bytes())
    hg, hbb_raw = parse_glb(Path(head_glb_path).read_bytes())
    bprim = bg["meshes"][0]["primitives"][0]
    hprim = hg["meshes"][0]["primitives"][0]
    if "POSITION" not in bprim["attributes"] or "POSITION" not in hprim["attributes"]:
        return 0.0
    if "NORMAL" not in bprim["attributes"] or "NORMAL" not in hprim["attributes"]:
        return 0.0

    bp = read_accessor(bg, bbb_raw, int(bprim["attributes"]["POSITION"])).astype(np.float64)
    hp = read_accessor(hg, hbb_raw, int(hprim["attributes"]["POSITION"])).astype(np.float64)
    bn = read_accessor(bg, bbb_raw, int(bprim["attributes"]["NORMAL"])).astype(np.float32).copy()
    hn = read_accessor(hg, hbb_raw, int(hprim["attributes"]["NORMAL"])).astype(np.float32).copy()

    b_cands = [int(i) for i in body_seam_indices if 0 <= int(i) < len(bp)] if body_seam_indices else list(range(len(bp)))
    h_cands = [int(i) for i in head_seam_indices if 0 <= int(i) < len(hp)] if head_seam_indices else list(range(len(hp)))
    if not b_cands or not h_cands:
        return 0.0

    b_cand_arr = np.asarray(b_cands, dtype=np.int64)
    b_cand_pts = bp[b_cand_arr]
    tol2 = match_tol_m * match_tol_m
    pairs: list[tuple[int, int]] = []
    pos_groups: dict[int, tuple[list[int], list[int]]] = {}
    for hi in h_cands:
        d2 = np.sum((b_cand_pts - hp[hi][None, :]) ** 2, axis=1)
        matching_b = [int(b_cand_arr[idx]) for idx in np.where(d2 <= tol2)[0]]
        if not matching_b:
            continue
        rep_b = min(matching_b)
        grp = pos_groups.setdefault(rep_b, (matching_b, []))
        grp[1].append(int(hi))
        for bi in matching_b:
            pairs.append((bi, int(hi)))
    if not pairs:
        return 0.0

    # Weld Basis normals per position group so UV-split duplicates agree to 0.0000 deg
    for b_grp, h_grp in pos_groups.values():
        if write_body and write_head:
            avg = np.sum(bn[b_grp].astype(np.float64), axis=0) + np.sum(hn[h_grp].astype(np.float64), axis=0)
            ln = float(np.linalg.norm(avg))
            if ln > 1e-8:
                u = (avg / ln).astype(np.float32)
                for bi in b_grp:
                    bn[bi] = u
                for hi in h_grp:
                    hn[hi] = u
        elif write_head and not write_body:
            avg = np.sum(bn[b_grp].astype(np.float64), axis=0)
            ln = float(np.linalg.norm(avg))
            u = (avg / max(ln, 1e-8)).astype(np.float32) if ln > 1e-8 else bn[b_grp[0]]
            for hi in h_grp:
                hn[hi] = u
        elif write_body and not write_head:
            avg = np.sum(hn[h_grp].astype(np.float64), axis=0)
            ln = float(np.linalg.norm(avg))
            u = (avg / max(ln, 1e-8)).astype(np.float32) if ln > 1e-8 else hn[h_grp[0]]
            for bi in b_grp:
                bn[bi] = u

    # Weld shared morph target NORMAL deltas
    b_tnames = list((bg["meshes"][0].get("extras") or {}).get("targetNames") or [])
    h_tnames = list((hg["meshes"][0].get("extras") or {}).get("targetNames") or [])
    b_tmap = {b_tnames[i]: i for i in range(min(len(b_tnames), len(bprim.get("targets") or [])))}
    h_tmap = {h_tnames[i]: i for i in range(min(len(h_tnames), len(hprim.get("targets") or [])))}

    b_norm_targets: dict[int, np.ndarray] = {}
    h_norm_targets: dict[int, np.ndarray] = {}
    for tname, bi_t in b_tmap.items():
        if tname not in h_tmap:
            continue
        hi_t = h_tmap[tname]
        bt = bprim["targets"][bi_t]
        ht = hprim["targets"][hi_t]
        if "NORMAL" not in bt or "NORMAL" not in ht:
            continue
        bnd = read_accessor(bg, bbb_raw, int(bt["NORMAL"])).astype(np.float32).copy()
        hnd = read_accessor(hg, hbb_raw, int(ht["NORMAL"])).astype(np.float32).copy()
        for b_grp, h_grp in pos_groups.values():
            if write_body and write_head:
                avg_n = (
                    np.sum((bn[b_grp] + bnd[b_grp]).astype(np.float64), axis=0)
                    + np.sum((hn[h_grp] + hnd[h_grp]).astype(np.float64), axis=0)
                )
                ln = float(np.linalg.norm(avg_n))
                if ln > 1e-8:
                    u = (avg_n / ln).astype(np.float32)
                    for bi in b_grp:
                        bnd[bi] = u - bn[bi]
                    for hi in h_grp:
                        hnd[hi] = u - hn[hi]
            elif write_head and not write_body:
                avg_n = np.sum((bn[b_grp] + bnd[b_grp]).astype(np.float64), axis=0)
                ln = float(np.linalg.norm(avg_n))
                u = (avg_n / ln).astype(np.float32) if ln > 1e-8 else (bn[b_grp[0]] + bnd[b_grp[0]])
                for hi in h_grp:
                    hnd[hi] = u - hn[hi]
            elif write_body and not write_head:
                avg_n = np.sum((hn[h_grp] + hnd[h_grp]).astype(np.float64), axis=0)
                ln = float(np.linalg.norm(avg_n))
                u = (avg_n / ln).astype(np.float32) if ln > 1e-8 else (hn[h_grp[0]] + hnd[h_grp[0]])
                for bi in b_grp:
                    bnd[bi] = u - bn[bi]
        b_norm_targets[int(bt["NORMAL"])] = bnd
        h_norm_targets[int(ht["NORMAL"])] = hnd

    def _rewrite_glb(path: Path, g: dict[str, Any], bb_raw: bytes, base_n: np.ndarray, t_ns: dict[int, np.ndarray]) -> None:
        bb_mut = bytearray(bb_raw)
        prim = g["meshes"][0]["primitives"][0]

        def _put(acc_i: int, arr: np.ndarray, is_attr: bool) -> None:
            raw = np.asarray(arr, dtype="<f4").tobytes()
            while len(bb_mut) % 4 != 0:
                bb_mut.append(0)
            bo = len(bb_mut)
            bb_mut.extend(raw)
            bv_i = len(g["bufferViews"])
            bv = {"buffer": 0, "byteOffset": bo, "byteLength": len(raw)}
            if is_attr:
                bv["target"] = 34962
            g["bufferViews"].append(bv)
            acc = g["accessors"][acc_i]
            acc["bufferView"] = bv_i
            acc["byteOffset"] = 0
            acc.pop("sparse", None)
            acc["min"] = [float(x) for x in arr.min(axis=0)]
            acc["max"] = [float(x) for x in arr.max(axis=0)]

        _put(int(prim["attributes"]["NORMAL"]), base_n, True)
        for acc_i, arr in t_ns.items():
            _put(acc_i, arr, False)
        path.write_bytes(pack_glb(g, bb_mut))

    if write_body:
        _rewrite_glb(Path(body_glb_path), bg, bbb_raw, bn, b_norm_targets)
    if write_head:
        _rewrite_glb(Path(head_glb_path), hg, hbb_raw, hn, h_norm_targets)

    max_ang = 0.0
    for bi, hi in pairs:
        dot = float(np.clip(np.dot(bn[bi], hn[hi]) / max(float(np.linalg.norm(bn[bi]) * np.linalg.norm(hn[hi])), 1e-8), -1.0, 1.0))
        max_ang = max(max_ang, math.degrees(math.acos(dot)))
    return float(max_ang)


def weld_seam_weights_between_glbs(
    body_glb_path: Path,
    head_glb_path: Path,
    *,
    body_seam_indices: list[int] | None = None,
    head_seam_indices: list[int] | None = None,
    write_body: bool = True,
    write_head: bool = True,
    match_tol_m: float = 5e-4,
) -> int:
    """Enforce bit-identical 4-bone JOINTS_0 + WEIGHTS_0 across matched head/body seam pairs.

    Returns the count of matched seam pairs updated.
    """
    bg, bbb_raw = parse_glb(Path(body_glb_path).read_bytes())
    hg, hbb_raw = parse_glb(Path(head_glb_path).read_bytes())
    bskins = bg.get("skins") or []
    hskins = hg.get("skins") or []
    if not bskins or not hskins:
        return 0
    bprim = bg["meshes"][0]["primitives"][0]
    hprim = hg["meshes"][0]["primitives"][0]
    battrs = bprim.get("attributes") or {}
    hattrs = hprim.get("attributes") or {}
    for req in ("POSITION", "JOINTS_0", "WEIGHTS_0"):
        if req not in battrs or req not in hattrs:
            return 0

    bp = read_accessor(bg, bbb_raw, int(battrs["POSITION"])).astype(np.float64)
    hp = read_accessor(hg, hbb_raw, int(hattrs["POSITION"])).astype(np.float64)
    bj = read_accessor(bg, bbb_raw, int(battrs["JOINTS_0"])).astype(np.int64).copy()
    hj = read_accessor(hg, hbb_raw, int(hattrs["JOINTS_0"])).astype(np.int64).copy()
    bw = read_accessor(bg, bbb_raw, int(battrs["WEIGHTS_0"])).astype(np.float32).copy()
    hw = read_accessor(hg, hbb_raw, int(hattrs["WEIGHTS_0"])).astype(np.float32).copy()

    bnodes = bg.get("nodes") or []
    hnodes = hg.get("nodes") or []
    bnames = [str(bnodes[ji].get("name") or "") for ji in bskins[0].get("joints") or []]
    hnames = [str(hnodes[ji].get("name") or "") for ji in hskins[0].get("joints") or []]
    bname_to_idx = {nm: i for i, nm in enumerate(bnames)}
    hname_to_idx = {nm: i for i, nm in enumerate(hnames)}

    b_cands = [int(i) for i in body_seam_indices if 0 <= int(i) < len(bp)] if body_seam_indices else list(range(len(bp)))
    h_cands = [int(i) for i in head_seam_indices if 0 <= int(i) < len(hp)] if head_seam_indices else list(range(len(hp)))
    if not b_cands or not h_cands:
        return 0

    b_cand_arr = np.asarray(b_cands, dtype=np.int64)
    b_cand_pts = bp[b_cand_arr]
    tol2 = match_tol_m * match_tol_m
    pos_groups: dict[int, tuple[list[int], list[int]]] = {}
    for hi in h_cands:
        d2 = np.sum((b_cand_pts - hp[hi][None, :]) ** 2, axis=1)
        matching_b = [int(b_cand_arr[idx]) for idx in np.where(d2 <= tol2)[0]]
        if not matching_b:
            continue
        rep_b = min(matching_b)
        grp = pos_groups.setdefault(rep_b, (matching_b, []))
        grp[1].append(int(hi))
    if not pos_groups:
        return 0

    def _unpack(j_row: np.ndarray, w_row: np.ndarray, names: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for k in range(4):
            wk = float(w_row[k])
            ji = int(j_row[k])
            if wk > 1e-6 and 0 <= ji < len(names):
                nm = names[ji]
                out[nm] = out.get(nm, 0.0) + wk
        return out

    def _pack(w_map: dict[str, float], idx_map: dict[str, int]) -> tuple[list[int], list[float]]:
        valid = [(nm, w) for nm, w in w_map.items() if nm in idx_map and w > 1e-6]
        valid.sort(key=lambda kv: (-kv[1], kv[0]))
        top4 = valid[:4]
        if not top4:
            fallback = "Neck" if "Neck" in idx_map else next(iter(idx_map), "")
            return ([idx_map.get(fallback, 0), 0, 0, 0], [1.0, 0.0, 0.0, 0.0])
        tot = float(sum(w for _, w in top4)) or 1.0
        j_out = [0, 0, 0, 0]
        w_out = [0.0, 0.0, 0.0, 0.0]
        for k, (nm, w) in enumerate(top4):
            j_out[k] = int(idx_map[nm])
            w_out[k] = float(np.float32(w / tot))
        rem = float(np.float32(1.0 - sum(w_out[1:])))
        if rem > 0.0:
            w_out[0] = rem
        return j_out, w_out

    pair_count = 0
    for b_grp, h_grp in pos_groups.values():
        b_maps = [_unpack(bj[bi], bw[bi], bnames) for bi in b_grp]
        h_maps = [_unpack(hj[hi], hw[hi], hnames) for hi in h_grp]
        all_b_keys = {k for m in b_maps for k in m}
        all_h_keys = {k for m in h_maps for k in m}
        avg_b = {k: sum(m.get(k, 0.0) for m in b_maps) / len(b_maps) for k in all_b_keys}
        avg_h = {k: sum(m.get(k, 0.0) for m in h_maps) / len(h_maps) for k in all_h_keys}
        if write_body and write_head:
            merged = {nm: 0.5 * (avg_b.get(nm, 0.0) + avg_h.get(nm, 0.0)) for nm in all_b_keys | all_h_keys}
        elif write_head and not write_body:
            merged = avg_b
        else:
            merged = avg_h
        bj_new, bw_new = _pack(merged, bname_to_idx)
        hj_new, hw_new = _pack(merged, hname_to_idx)
        if write_body:
            for bi in b_grp:
                bj[bi] = bj_new
                bw[bi] = bw_new
        if write_head:
            for hi in h_grp:
                hj[hi] = hj_new
                hw[hi] = hw_new
        pair_count += len(h_grp)

    def _rewrite_weights(path: Path, g: dict[str, Any], bb_raw: bytes, j_arr: np.ndarray, w_arr: np.ndarray) -> None:
        bb_mut = bytearray(bb_raw)
        prim = g["meshes"][0]["primitives"][0]
        attrs = prim["attributes"]
        orig_j_acc = g["accessors"][int(attrs["JOINTS_0"])]
        j_comp = int(orig_j_acc.get("componentType", 5121))
        j_dtype = np.uint8 if j_comp == 5121 else np.uint16
        for acc_key, raw in (
            ("JOINTS_0", np.asarray(j_arr, dtype=j_dtype).tobytes()),
            ("WEIGHTS_0", np.asarray(w_arr, dtype="<f4").tobytes()),
        ):
            while len(bb_mut) % 4 != 0:
                bb_mut.append(0)
            bo = len(bb_mut)
            bb_mut.extend(raw)
            bv_i = len(g["bufferViews"])
            g["bufferViews"].append({"buffer": 0, "byteOffset": bo, "byteLength": len(raw), "target": 34962})
            acc = g["accessors"][int(attrs[acc_key])]
            acc["bufferView"] = bv_i
            acc["byteOffset"] = 0
            acc.pop("sparse", None)
        path.write_bytes(pack_glb(g, bb_mut))

    if write_body:
        _rewrite_weights(Path(body_glb_path), bg, bbb_raw, bj, bw)
    if write_head:
        _rewrite_weights(Path(head_glb_path), hg, hbb_raw, hj, hw)
    return pair_count
