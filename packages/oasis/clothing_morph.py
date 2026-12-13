"""Headless BodySlide-style morph & skin-weight conformer for Oasis GLB clothing."""

from __future__ import annotations

import copy
import struct
from typing import Any

import numpy as np

from oasis import forge3d

_COMP_DTYPES: dict[int, str] = {
    5120: "<i1",
    5121: "<u1",
    5122: "<i2",
    5123: "<u2",
    5125: "<u4",
    5126: "<f4",
}
_TYPE_WIDTHS: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT4": 16,
}


def _read_accessor_array(gltf: dict[str, Any], bin_bytes: bytes, acc_idx: int) -> np.ndarray:
    """Read a glTF accessor into a contiguous NumPy array handling sparse, byteStride & normalization."""
    acc = gltf["accessors"][acc_idx]
    comp = int(acc["componentType"])
    acc_type = str(acc["type"])
    count = int(acc["count"])
    width = _TYPE_WIDTHS[acc_type]
    dt = np.dtype(_COMP_DTYPES[comp])
    elem_bytes = dt.itemsize * width
    if count == 0:
        return np.zeros((0, width) if width > 1 else (0,), dtype=dt)

    if acc.get("bufferView") is not None:
        _, view, stride = forge3d._read_accessor_slice(gltf, bin_bytes, acc_idx)
        raw_bytes = bytes(view[: (count - 1) * stride + elem_bytes])
        if stride == elem_bytes:
            arr = np.frombuffer(raw_bytes, dtype=dt, count=count * width)
        else:
            arr = np.empty(count * width, dtype=dt)
            raw_mv = memoryview(raw_bytes)
            for i in range(count):
                seg = np.frombuffer(raw_mv[i * stride : i * stride + elem_bytes], dtype=dt, count=width)
                arr[i * width : (i + 1) * width] = seg
    else:
        arr = np.zeros(count * width, dtype=dt)

    if width > 1:
        arr = arr.reshape((count, width))

    sparse = acc.get("sparse")
    if isinstance(sparse, dict):
        sp_count = int(sparse.get("count") or 0)
        if sp_count > 0:
            if not arr.flags.writeable:
                arr = arr.copy()
            bvs = gltf["bufferViews"]
            sp_idx_def = sparse["indices"]
            idx_bv = bvs[int(sp_idx_def["bufferView"])]
            idx_off = int(idx_bv.get("byteOffset", 0)) + int(sp_idx_def.get("byteOffset", 0))
            idx_dt = np.dtype(_COMP_DTYPES[int(sp_idx_def["componentType"])])
            idx_end = idx_off + sp_count * idx_dt.itemsize
            if idx_end > len(bin_bytes):
                raise ValueError(f"Sparse indices slice out of bounds on accessor {acc_idx}")
            sp_indices = np.frombuffer(bin_bytes[idx_off:idx_end], dtype=idx_dt, count=sp_count)
            if int(np.max(sp_indices)) >= count:
                raise ValueError(f"Sparse accessor {acc_idx} index out of bounds (count={count})")

            sp_val_def = sparse["values"]
            val_bv = bvs[int(sp_val_def["bufferView"])]
            val_off = int(val_bv.get("byteOffset", 0)) + int(sp_val_def.get("byteOffset", 0))
            val_end = val_off + sp_count * elem_bytes
            if val_end > len(bin_bytes):
                raise ValueError(f"Sparse values slice out of bounds on accessor {acc_idx}")
            sp_vals = np.frombuffer(bin_bytes[val_off:val_end], dtype=dt, count=sp_count * width)
            if width > 1:
                sp_vals = sp_vals.reshape((sp_count, width))
            arr[sp_indices] = sp_vals

    if acc.get("normalized"):
        arr = arr.astype(np.float32)
        if comp == 5121:
            arr /= 255.0
        elif comp == 5123:
            arr /= 65535.0
        elif comp == 5120:
            arr = np.maximum(arr / 127.0, -1.0)
        elif comp == 5122:
            arr = np.maximum(arr / 32767.0, -1.0)
    return arr


def _compute_smooth_normals(pos: np.ndarray, tris: np.ndarray | None) -> np.ndarray:
    norms = np.zeros_like(pos, dtype=np.float32)
    if tris is not None and len(tris) > 0:
        p0 = pos[tris[:, 0]]
        p1 = pos[tris[:, 1]]
        p2 = pos[tris[:, 2]]
        fn = np.cross(p1 - p0, p2 - p0)
        np.add.at(norms, tris[:, 0], fn)
        np.add.at(norms, tris[:, 1], fn)
        np.add.at(norms, tris[:, 2], fn)
    lens = np.linalg.norm(norms, axis=1, keepdims=True)
    valid = lens[:, 0] > 1e-6
    norms[valid] /= lens[valid]
    norms[~valid] = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    return norms


def _chunked_knn(
    queries: np.ndarray,
    points: np.ndarray,
    k: int,
    chunk_size: int = 512,
) -> tuple[np.ndarray, np.ndarray]:
    """Return sorted `(indices, distances)` of shape `(M, k)` without O(M*N) peak RAM."""
    m = len(queries)
    n = len(points)
    k_eff = max(1, min(int(k), n))
    out_idx = np.empty((m, k_eff), dtype=np.int64)
    out_dist = np.empty((m, k_eff), dtype=np.float32)
    pts_t = points.astype(np.float32, copy=False)

    for start in range(0, m, chunk_size):
        end = min(m, start + chunk_size)
        q = queries[start:end].astype(np.float32, copy=False)
        diff = q[:, None, :] - pts_t[None, :, :]
        d2 = np.sum(diff * diff, axis=-1)
        if k_eff < n:
            cand = np.argpartition(d2, kth=k_eff - 1, axis=1)[:, :k_eff]
            cand_d2 = np.take_along_axis(d2, cand, axis=1)
            order = np.argsort(cand_d2, axis=1)
            sorted_idx = np.take_along_axis(cand, order, axis=1)
            sorted_d2 = np.take_along_axis(cand_d2, order, axis=1)
        else:
            order = np.argsort(d2, axis=1)
            sorted_idx = order[:, :k_eff]
            sorted_d2 = np.take_along_axis(d2, sorted_idx, axis=1)
        out_idx[start:end] = sorted_idx
        out_dist[start:end] = np.sqrt(np.maximum(sorted_d2, 0.0))

    return out_idx, out_dist


def _smooth_edge_field(field: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Apply one gentle Laplacian pass (`0.5 * self + 0.5 * neighbor_avg`) over triangle edges."""
    if len(tris) == 0 or len(field) == 0:
        return field
    e01 = tris[:, [0, 1]]
    e12 = tris[:, [1, 2]]
    e20 = tris[:, [2, 0]]
    raw_edges = np.vstack((e01, e12, e20))
    raw_edges = np.sort(raw_edges, axis=1)
    edges = np.unique(raw_edges, axis=0)
    edges = edges[edges[:, 0] != edges[:, 1]]
    if len(edges) == 0:
        return field

    u = edges[:, 0]
    v = edges[:, 1]
    neigh_sum = np.zeros_like(field, dtype=np.float32)
    neigh_cnt = np.zeros(len(field), dtype=np.float32)
    np.add.at(neigh_sum, u, field[v])
    np.add.at(neigh_sum, v, field[u])
    np.add.at(neigh_cnt, u, 1.0)
    np.add.at(neigh_cnt, v, 1.0)

    out = field.copy()
    has_nb = neigh_cnt > 0.0
    out[has_nb] = 0.5 * field[has_nb] + 0.5 * (neigh_sum[has_nb] / neigh_cnt[has_nb, None])
    return out


def conform_mesh_morphs_and_weights(
    body_pos: np.ndarray,
    body_norms: np.ndarray,
    body_morph_deltas: dict[str, np.ndarray],
    cloth_pos: np.ndarray,
    *,
    body_joints: np.ndarray | None = None,
    body_weights: np.ndarray | None = None,
    cloth_joints: np.ndarray | None = None,
    cloth_weights: np.ndarray | None = None,
    cloth_bone_indices: set[int] | None = None,
    k: int = 12,
    min_clearance: float = 0.0025,
    max_hug_dist: float = 0.08,
    transfer_weights: bool = False,
    preserve_cloth_weights: bool = True,
    cloth_tris: np.ndarray | None = None,
) -> tuple[dict[str, np.ndarray], tuple[np.ndarray, np.ndarray] | None]:
    """Transfer smooth surface morph deltas and optional skin weights from body to clothing."""
    body_pos = np.asarray(body_pos, dtype=np.float32)
    body_norms = np.asarray(body_norms, dtype=np.float32)
    cloth_pos = np.asarray(cloth_pos, dtype=np.float32)
    if len(body_pos) == 0 or len(cloth_pos) == 0:
        return ({name: np.zeros_like(cloth_pos) for name in body_morph_deltas}, None)

    knn_idx, knn_d = _chunked_knn(cloth_pos, body_pos, k=k)
    idx_0 = knn_idx[:, 0]
    d_min = knn_d[:, 0]
    sigma = np.maximum(0.022, d_min * 0.85)
    w = np.exp(-((knn_d - d_min[:, None]) / sigma[:, None]) ** 2).astype(np.float32)
    w /= np.maximum(np.sum(w, axis=1, keepdims=True), 1e-12)

    c_basis = np.sum((cloth_pos - body_pos[idx_0]) * body_norms[idx_0], axis=1)
    hug_mask = (c_basis >= -0.002) & (c_basis <= max_hug_dist)
    target_clearance = np.maximum(c_basis, min_clearance)

    out_morphs: dict[str, np.ndarray] = {}
    for name, delta_body in body_morph_deltas.items():
        db = np.asarray(delta_body, dtype=np.float32)
        delta_c = np.sum(w[:, :, None] * db[knn_idx], axis=1).astype(np.float32)
        if np.any(hug_mask):
            morphed_body = body_pos + db
            c_morphed_pos = cloth_pos + delta_c
            m_idx, m_d = _chunked_knn(c_morphed_pos, morphed_body, k=1)
            idx_m0 = m_idx[:, 0]
            d_m0 = m_d[:, 0]
            c_morphed = np.sum((c_morphed_pos - morphed_body[idx_m0]) * body_norms[idx_m0], axis=1)
            pen = hug_mask & (d_m0 < max_hug_dist) & (c_morphed < target_clearance)
            if np.any(pen):
                push = np.zeros_like(delta_c)
                push[pen] = body_norms[idx_m0[pen]] * (target_clearance[pen] - c_morphed[pen])[:, None]
                if cloth_tris is not None and len(cloth_tris) > 0:
                    push = _smooth_edge_field(push, np.asarray(cloth_tris, dtype=np.int64))
                delta_c = delta_c + push

                # Final exact clamp so no hugging vertex ends inside the morphed surface.
                c_morphed2_pos = cloth_pos + delta_c
                m2_idx, m2_d = _chunked_knn(c_morphed2_pos, morphed_body, k=1)
                idx_m2 = m2_idx[:, 0]
                d_m2 = m2_d[:, 0]
                c_morphed2 = np.sum((c_morphed2_pos - morphed_body[idx_m2]) * body_norms[idx_m2], axis=1)
                still_pen = hug_mask & (d_m2 < max_hug_dist) & (c_morphed2 < target_clearance)
                if np.any(still_pen):
                    delta_c[still_pen] += (
                        body_norms[idx_m2[still_pen]] * (target_clearance[still_pen] - c_morphed2[still_pen])[:, None]
                    )

        out_morphs[name] = delta_c.astype(np.float32)

    out_skin: tuple[np.ndarray, np.ndarray] | None = None
    if transfer_weights and body_joints is not None and body_weights is not None:
        bj = np.asarray(body_joints, dtype=np.int64)
        bw = np.asarray(body_weights, dtype=np.float32)
        m_verts = len(cloth_pos)
        new_j = np.zeros((m_verts, 4), dtype=np.uint16)
        new_w = np.zeros((m_verts, 4), dtype=np.float32)
        cloth_bones = cloth_bone_indices or set()

        for i in range(m_verts):
            if (
                preserve_cloth_weights
                and cloth_joints is not None
                and cloth_weights is not None
                and cloth_bones
                and any(
                    int(j) in cloth_bones and float(wt) > 0.0
                    for j, wt in zip(cloth_joints[i], cloth_weights[i])
                )
            ):
                new_j[i] = cloth_joints[i]
                new_w[i] = cloth_weights[i]
                continue

            accum: dict[int, float] = {}
            for nbr_slot, b_idx in enumerate(knn_idx[i]):
                nbr_w = float(w[i, nbr_slot])
                if nbr_w <= 0.0:
                    continue
                for j_id, j_wt in zip(bj[b_idx], bw[b_idx]):
                    wt = float(j_wt) * nbr_w
                    if wt > 0.0:
                        ji = int(j_id)
                        accum[ji] = accum.get(ji, 0.0) + wt

            if not accum:
                new_w[i, 0] = 1.0
                continue
            top4 = sorted(accum.items(), key=lambda kv: kv[1], reverse=True)[:4]
            total_w = sum(wt for _, wt in top4)
            if total_w <= 1e-12:
                new_w[i, 0] = 1.0
                continue
            for slot, (ji, wt) in enumerate(top4):
                new_j[i, slot] = ji
                new_w[i, slot] = wt / total_w

        out_skin = (new_j, new_w)

    return out_morphs, out_skin


def _extract_body_geometry(
    body_gltf: dict[str, Any],
    body_bin: bytes,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray], np.ndarray | None, np.ndarray | None]:
    """Collect concatenated body vertex positions, normals, morph deltas, and skin weights."""
    meshes = body_gltf.get("meshes") or []
    pos_chunks: list[np.ndarray] = []
    norm_chunks: list[np.ndarray] = []
    joint_chunks: list[np.ndarray] = []
    weight_chunks: list[np.ndarray] = []
    morph_names: list[str] = []
    morph_chunks: dict[str, list[np.ndarray]] = {}

    for mesh_idx, _world_m in forge3d._collect_mesh_instances(body_gltf):
        mesh = meshes[mesh_idx]
        target_names = list((mesh.get("extras") or {}).get("targetNames") or [])
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            pos = _read_accessor_array(body_gltf, body_bin, int(attrs["POSITION"])).astype(np.float32)
            nv = len(pos)
            tris: np.ndarray | None = None
            if "indices" in prim:
                idx_arr = _read_accessor_array(body_gltf, body_bin, int(prim["indices"])).astype(np.int64).ravel()
                if len(idx_arr) >= 3:
                    tris = idx_arr[: (len(idx_arr) // 3) * 3].reshape(-1, 3)
            if "NORMAL" in attrs:
                norms = _read_accessor_array(body_gltf, body_bin, int(attrs["NORMAL"])).astype(np.float32)
            else:
                norms = _compute_smooth_normals(pos, tris)

            pos_chunks.append(pos)
            norm_chunks.append(norms)

            if "JOINTS_0" in attrs and "WEIGHTS_0" in attrs:
                joint_chunks.append(_read_accessor_array(body_gltf, body_bin, int(attrs["JOINTS_0"])).astype(np.int64))
                weight_chunks.append(_read_accessor_array(body_gltf, body_bin, int(attrs["WEIGHTS_0"])).astype(np.float32))

            targets = prim.get("targets") or []
            prim_deltas: dict[str, np.ndarray] = {}
            for ti, tmap in enumerate(targets):
                if "POSITION" not in tmap:
                    continue
                tname = target_names[ti] if ti < len(target_names) else f"target_{ti}"
                if tname not in morph_names:
                    morph_names.append(tname)
                prim_deltas[tname] = _read_accessor_array(body_gltf, body_bin, int(tmap["POSITION"])).astype(np.float32)
            for tname in morph_names:
                morph_chunks.setdefault(tname, []).append(
                    prim_deltas.get(tname, np.zeros((nv, 3), dtype=np.float32))
                )

    if not pos_chunks:
        raise ValueError("Body GLB contains no POSITION primitives")

    body_pos = np.vstack(pos_chunks)
    body_norms = np.vstack(norm_chunks)
    morph_deltas: dict[str, np.ndarray] = {}
    for tname in morph_names:
        # Pad earlier primitives if a later primitive introduced a morph target name
        padded = morph_chunks[tname]
        if len(padded) < len(pos_chunks):
            prefix = [np.zeros((len(c), 3), dtype=np.float32) for c in pos_chunks[: len(pos_chunks) - len(padded)]]
            padded = prefix + padded
        morph_deltas[tname] = np.vstack(padded)

    body_joints = np.vstack(joint_chunks) if len(joint_chunks) == len(pos_chunks) else None
    body_weights = np.vstack(weight_chunks) if len(weight_chunks) == len(pos_chunks) else None
    return body_pos, body_norms, morph_deltas, body_joints, body_weights


def _append_accessor(
    gltf: dict[str, Any],
    bin_buf: bytearray,
    arr: np.ndarray,
    *,
    component_type: int,
    acc_type: str,
    target: int | None = None,
    include_minmax: bool = False,
) -> int:
    while len(bin_buf) % 4 != 0:
        bin_buf.append(0)
    raw = arr.tobytes()
    byte_offset = len(bin_buf)
    bin_buf.extend(raw)

    bvs = gltf.setdefault("bufferViews", [])
    bv_idx = len(bvs)
    bv: dict[str, Any] = {
        "buffer": 0,
        "byteOffset": byte_offset,
        "byteLength": len(raw),
    }
    if target is not None:
        bv["target"] = target
    bvs.append(bv)

    accs = gltf.setdefault("accessors", [])
    acc_idx = len(accs)
    acc: dict[str, Any] = {
        "bufferView": bv_idx,
        "byteOffset": 0,
        "componentType": component_type,
        "count": int(arr.shape[0]),
        "type": acc_type,
    }
    if include_minmax and arr.shape[0] > 0:
        acc["min"] = [float(v) for v in np.min(arr, axis=0)]
        acc["max"] = [float(v) for v in np.max(arr, axis=0)]
    accs.append(acc)
    return acc_idx


def conform_clothing_glb_to_body_glb(
    cloth_glb_bytes: bytes,
    body_glb_bytes: bytes,
    *,
    transfer_weights: bool = False,
    preserve_cloth_weights: bool = True,
    cloth_bone_indices: set[int] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Transfer all body morph targets (and optionally skin weights) onto a clothing GLB."""
    body_gltf, body_bin = forge3d._parse_glb_chunks(body_glb_bytes)
    body_pos, body_norms, body_morph_deltas, body_joints, body_weights = _extract_body_geometry(
        body_gltf, body_bin
    )
    if not body_morph_deltas:
        raise ValueError("Body GLB contains no morph targets to transfer")

    cloth_gltf_raw, cloth_bin_raw = forge3d._parse_glb_chunks(cloth_glb_bytes)
    cloth_gltf = copy.deepcopy(cloth_gltf_raw)
    bin_buf = bytearray(cloth_bin_raw)

    morph_names = list(body_morph_deltas.keys())
    total_verts = 0
    transferred_any_weights = False

    for mesh in cloth_gltf.get("meshes") or []:
        prims = mesh.get("primitives") or []
        if not prims:
            continue
        for prim in prims:
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            cloth_pos = _read_accessor_array(cloth_gltf, cloth_bin_raw, int(attrs["POSITION"])).astype(np.float32)
            total_verts += len(cloth_pos)

            cloth_tris: np.ndarray | None = None
            if "indices" in prim:
                idx_arr = _read_accessor_array(cloth_gltf, cloth_bin_raw, int(prim["indices"])).astype(np.int64).ravel()
                if len(idx_arr) >= 3:
                    cloth_tris = idx_arr[: (len(idx_arr) // 3) * 3].reshape(-1, 3)

            cloth_joints = (
                _read_accessor_array(cloth_gltf, cloth_bin_raw, int(attrs["JOINTS_0"])).astype(np.uint16)
                if "JOINTS_0" in attrs
                else None
            )
            cloth_weights = (
                _read_accessor_array(cloth_gltf, cloth_bin_raw, int(attrs["WEIGHTS_0"])).astype(np.float32)
                if "WEIGHTS_0" in attrs
                else None
            )

            out_morphs, out_skin = conform_mesh_morphs_and_weights(
                body_pos,
                body_norms,
                body_morph_deltas,
                cloth_pos,
                body_joints=body_joints,
                body_weights=body_weights,
                cloth_joints=cloth_joints,
                cloth_weights=cloth_weights,
                cloth_bone_indices=cloth_bone_indices,
                transfer_weights=transfer_weights,
                preserve_cloth_weights=preserve_cloth_weights,
                cloth_tris=cloth_tris,
            )

            new_targets: list[dict[str, int]] = []
            for mname in morph_names:
                acc_idx = _append_accessor(
                    cloth_gltf,
                    bin_buf,
                    np.asarray(out_morphs[mname], dtype="<f4"),
                    component_type=5126,
                    acc_type="VEC3",
                    target=34962,
                    include_minmax=True,
                )
                new_targets.append({"POSITION": acc_idx})
            prim["targets"] = new_targets

            if out_skin is not None:
                new_j, new_w = out_skin
                j_acc = _append_accessor(
                    cloth_gltf,
                    bin_buf,
                    np.asarray(new_j, dtype="<u2"),
                    component_type=5123,
                    acc_type="VEC4",
                    target=34962,
                    include_minmax=False,
                )
                w_acc = _append_accessor(
                    cloth_gltf,
                    bin_buf,
                    np.asarray(new_w, dtype="<f4"),
                    component_type=5126,
                    acc_type="VEC4",
                    target=34962,
                    include_minmax=False,
                )
                attrs["JOINTS_0"] = j_acc
                attrs["WEIGHTS_0"] = w_acc
                transferred_any_weights = True

        extras = mesh.setdefault("extras", {})
        extras["targetNames"] = list(morph_names)

    while len(bin_buf) % 4 != 0:
        bin_buf.append(0)
    buffers = cloth_gltf.setdefault("buffers", [{"byteLength": len(bin_buf)}])
    buffers[0]["byteLength"] = len(bin_buf)

    out_bytes = forge3d._pack_glb(cloth_gltf, bytes(bin_buf))
    return out_bytes, {
        "ok": True,
        "morph_targets": morph_names,
        "vertex_count": total_verts,
        "transferred_weights": transferred_any_weights,
    }


def _pack_u16_vec4(arr: np.ndarray) -> bytes:
    """Helper for testing or direct packing of u16 VEC4."""
    return b"".join(struct.pack("<4H", *(int(x) for x in row)) for row in arr)
