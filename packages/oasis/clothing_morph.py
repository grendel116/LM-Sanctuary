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

_PRESERVED_PHYSICS_BONE_PREFIXES: tuple[str, ...] = (
    "HairFront",
    "HairSide",
    "HairBack",
    "WingMount",
    "WingRoot",
    "WingMid",
    "WingTip",
    "PelvisMount",
    "Tail",
    "Anatomy",
    "Scrotum",
    "Breast",
    "Glute",
    "Belly",
    "ThighSoft",
)
_SOCKET_BONE_PREFIXES: tuple[str, ...] = ("WeaponHand", "EquipNode", "ShieldNode")
_ARM_BONES: frozenset[str] = frozenset({
    "UpperArm.L", "Forearm.L", "Hand.L",
    "UpperArm.R", "Forearm.R", "Hand.R",
})
_LEFT_LEG_BONES: frozenset[str] = frozenset({"Thigh.L", "Calf.L", "Foot.L", "Toe.L", "ThighSoft.L"})
_RIGHT_LEG_BONES: frozenset[str] = frozenset({"Thigh.R", "Calf.R", "Foot.R", "Toe.R", "ThighSoft.R"})

_SNUG_REGIONS: frozenset[str] = frozenset({
    "head", "head_mount", "eyes", "hair", "brows", "eyebrows", "facial_hair", "ears",
    "back", "wings", "tail", "pelvis", "pelvis_attachment", "genital",
})


def default_clearance_for_region(region: str) -> float:
    r = (region or "auto").strip().lower()
    if r in _SNUG_REGIONS:
        return 0.0005
    if r == "footwear":
        return 0.0025
    return 0.003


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


def _resolve_skin_joint_names(gltf: dict[str, Any]) -> list[str] | None:
    skins = gltf.get("skins") or []
    nodes = gltf.get("nodes") or []
    if not skins:
        return None
    joints = skins[0].get("joints") or []
    if not joints:
        return None
    names: list[str] = []
    for ni in joints:
        idx = int(ni)
        if 0 <= idx < len(nodes):
            names.append(str(nodes[idx].get("name") or f"joint_{idx}"))
        else:
            names.append(f"joint_{idx}")
    return names


def _world_m_parts(world_m: list[float] | None) -> tuple[np.ndarray, np.ndarray]:
    """Convert forge3d column-major 4x4 list to `(R_3x3, t_3)`."""
    if world_m is None or len(world_m) != 16:
        return np.eye(3, dtype=np.float32), np.zeros(3, dtype=np.float32)
    mat = np.asarray(world_m, dtype=np.float32).reshape((4, 4)).T
    return mat[:3, :3].copy(), mat[:3, 3].copy()


def _transform_points(pos: np.ndarray, r3: np.ndarray, t3: np.ndarray) -> np.ndarray:
    return (pos @ r3.T) + t3[None, :]


def _transform_vectors(vecs: np.ndarray, r3: np.ndarray) -> np.ndarray:
    return vecs @ r3.T


def _transform_normals(norms: np.ndarray, r3: np.ndarray) -> np.ndarray:
    try:
        inv_r3 = np.linalg.inv(r3)
    except np.linalg.LinAlgError:
        inv_r3 = r3.T
    out = norms @ inv_r3
    lens = np.linalg.norm(out, axis=1, keepdims=True)
    valid = lens[:, 0] > 1e-6
    out[valid] /= lens[valid]
    out[~valid] = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    return out.astype(np.float32)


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


def _masked_knn(
    queries: np.ndarray,
    points: np.ndarray,
    candidate_mask: np.ndarray,
    k: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Run KNN restricted to `candidate_mask` (boolean over `points`), mapping indices back to `points`."""
    cand_indices = np.flatnonzero(candidate_mask)
    if len(cand_indices) == 0:
        cand_indices = np.arange(len(points), dtype=np.int64)
    k_target = max(1, min(int(k), len(points)))
    k_eff = max(1, min(k_target, len(cand_indices)))
    sub_idx, sub_dist = _chunked_knn(queries, points[cand_indices], k=k_eff)
    mapped = cand_indices[sub_idx]
    if k_eff < k_target:
        pad = k_target - k_eff
        mapped = np.pad(mapped, ((0, 0), (0, pad)), mode="edge")
        sub_dist = np.pad(sub_dist, ((0, 0), (0, pad)), mode="constant", constant_values=1e4)
    return mapped, sub_dist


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


def _is_preserved_bone_name(name: str) -> bool:
    return any(name.startswith(pref) for pref in _PRESERVED_PHYSICS_BONE_PREFIXES)


def _is_socket_bone_name(name: str) -> bool:
    return any(name.startswith(pref) for pref in _SOCKET_BONE_PREFIXES)


def _partitioned_body_knn(
    cloth_pos: np.ndarray,
    body_pos: np.ndarray,
    *,
    region: str,
    body_joints: np.ndarray | None,
    body_weights: np.ndarray | None,
    body_joint_names: list[str] | None,
    k: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Perform anatomically partitioned KNN so torso/arms & thigh.L/thigh.R never cross-bleed."""
    n_body = len(body_pos)
    m_cloth = len(cloth_pos)
    r_low = (region or "auto").strip().lower()

    # Determine dominant bone name per body vertex if available
    dom_names: list[str] | None = None
    is_arm_body = np.zeros(n_body, dtype=bool)
    is_left_leg_body = np.zeros(n_body, dtype=bool)
    is_right_leg_body = np.zeros(n_body, dtype=bool)
    is_head_body = np.zeros(n_body, dtype=bool)
    is_neck_body = np.zeros(n_body, dtype=bool)

    if body_joints is not None and body_weights is not None and body_joint_names:
        best_slots = np.argmax(body_weights, axis=1)
        best_j = body_joints[np.arange(n_body), best_slots]
        n_j = len(body_joint_names)
        dom_names = [body_joint_names[int(j)] if 0 <= int(j) < n_j else "" for j in best_j]
        for idx, bname in enumerate(dom_names):
            if bname in _ARM_BONES:
                is_arm_body[idx] = True
            elif bname in _LEFT_LEG_BONES:
                is_left_leg_body[idx] = True
            elif bname in _RIGHT_LEG_BONES:
                is_right_leg_body[idx] = True
            elif bname == "Head":
                is_head_body[idx] = True
            elif bname == "Neck":
                is_neck_body[idx] = True

    all_idx = np.empty((m_cloth, min(k, n_body)), dtype=np.int64)
    all_dist = np.empty((m_cloth, min(k, n_body)), dtype=np.float32)

    if r_low in ("head", "eyes", "hair", "brows", "eyebrows", "facial_hair", "ears") and (
        np.any(is_head_body) or np.any(is_neck_body)
    ):
        head_only = is_head_body if np.any(is_head_body) else (is_head_body | is_neck_body)
        head_neck = is_head_body | is_neck_body
        high_q = cloth_pos[:, 1] >= 1.50
        if np.any(high_q):
            idx, dist = _masked_knn(cloth_pos[high_q], body_pos, head_only, k=k)
            all_idx[high_q], all_dist[high_q] = idx, dist
        low_q = ~high_q
        if np.any(low_q):
            idx, dist = _masked_knn(cloth_pos[low_q], body_pos, head_neck, k=k)
            all_idx[low_q], all_dist[low_q] = idx, dist
        return all_idx, all_dist

    max_abs_x = float(np.max(np.abs(cloth_pos[:, 0]))) if m_cloth > 0 else 0.0
    torso_only_upper = r_low in ("upper_body", "swimwear", "torso") or (r_low == "auto" and max_abs_x < 0.22)

    # Group each cloth vertex by anatomical isolation constraints
    lower_left = (cloth_pos[:, 1] < 0.86) & (cloth_pos[:, 0] > 0.005)
    lower_right = (cloth_pos[:, 1] < 0.86) & (cloth_pos[:, 0] < -0.005)
    in_torso_core = (np.abs(cloth_pos[:, 0]) < 0.145) & (cloth_pos[:, 1] < 1.38)
    in_distal_arm = np.abs(cloth_pos[:, 0]) > 0.21

    for i_mask, b_mask_fn in [
        # Lower legs: L/R thigh isolation (plus exclude arms)
        (lower_left, lambda: (~is_right_leg_body) & (~is_arm_body) & (body_pos[:, 0] >= -0.005)),
        (lower_right, lambda: (~is_left_leg_body) & (~is_arm_body) & (body_pos[:, 0] <= 0.005)),
    ]:
        if np.any(i_mask):
            cmask = b_mask_fn()
            idx, dist = _masked_knn(cloth_pos[i_mask], body_pos, cmask, k=k)
            all_idx[i_mask], all_dist[i_mask] = idx, dist

    remaining = ~(lower_left | lower_right)
    if np.any(remaining):
        if torso_only_upper:
            cmask = ~is_arm_body
            idx, dist = _masked_knn(cloth_pos[remaining], body_pos, cmask, k=k)
            all_idx[remaining], all_dist[remaining] = idx, dist
        else:
            q_torso = remaining & in_torso_core
            q_arm = remaining & (~q_torso) & in_distal_arm
            q_mid = remaining & (~q_torso) & (~q_arm)
            if np.any(q_torso):
                idx, dist = _masked_knn(cloth_pos[q_torso], body_pos, ~is_arm_body, k=k)
                all_idx[q_torso], all_dist[q_torso] = idx, dist
            if np.any(q_arm):
                cmask = is_arm_body if np.any(is_arm_body) else np.ones(n_body, dtype=bool)
                idx, dist = _masked_knn(cloth_pos[q_arm], body_pos, cmask, k=k)
                all_idx[q_arm], all_dist[q_arm] = idx, dist
            if np.any(q_mid):
                idx, dist = _chunked_knn(cloth_pos[q_mid], body_pos, k=min(k, n_body))
                all_idx[q_mid], all_dist[q_mid] = idx, dist

    return all_idx, all_dist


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
    body_joint_names: list[str] | None = None,
    cloth_joint_names: list[str] | None = None,
    target_joint_names: list[str] | None = None,
    region: str = "auto",
    k: int = 12,
    min_clearance: float | None = None,
    max_hug_dist: float = 0.08,
    transfer_weights: bool = False,
    preserve_cloth_weights: bool = True,
    cloth_tris: np.ndarray | None = None,
) -> tuple[dict[str, np.ndarray], tuple[np.ndarray, np.ndarray] | None]:
    """Transfer smooth surface morph deltas and anatomically partitioned skin weights."""
    body_pos = np.asarray(body_pos, dtype=np.float32)
    body_norms = np.asarray(body_norms, dtype=np.float32)
    cloth_pos = np.asarray(cloth_pos, dtype=np.float32)
    if len(body_pos) == 0 or len(cloth_pos) == 0:
        return ({name: np.zeros_like(cloth_pos) for name in body_morph_deltas}, None)

    clearance_val = (
        float(min_clearance) if min_clearance is not None else default_clearance_for_region(region)
    )

    knn_idx, knn_d = _partitioned_body_knn(
        cloth_pos,
        body_pos,
        region=region,
        body_joints=np.asarray(body_joints, dtype=np.int64) if body_joints is not None else None,
        body_weights=np.asarray(body_weights, dtype=np.float32) if body_weights is not None else None,
        body_joint_names=body_joint_names,
        k=k,
    )
    idx_0 = knn_idx[:, 0]
    d_min = knn_d[:, 0]
    sigma = np.maximum(0.022, d_min * 0.85)
    w = np.exp(-((knn_d - d_min[:, None]) / sigma[:, None]) ** 2).astype(np.float32)
    w /= np.maximum(np.sum(w, axis=1, keepdims=True), 1e-12)

    c_basis = np.sum((cloth_pos - body_pos[idx_0]) * body_norms[idx_0], axis=1)
    hug_mask = (c_basis >= -0.002) & (c_basis <= max_hug_dist)
    target_clearance = np.maximum(c_basis, clearance_val)

    out_morphs: dict[str, np.ndarray] = {}
    ordered_names = sorted(body_morph_deltas.keys(), key=lambda nm: (0 if nm == "female" else 1, nm))
    for name in ordered_names:
        delta_body = body_morph_deltas[name]
        db = np.asarray(delta_body, dtype=np.float32)
        delta_c = np.sum(w[:, :, None] * db[knn_idx], axis=1).astype(np.float32)
        if np.any(hug_mask):
            is_fem_cond = name.startswith("female_") and "female" in body_morph_deltas and "female" in out_morphs
            base_b = (body_pos + np.asarray(body_morph_deltas["female"], dtype=np.float32)) if is_fem_cond else body_pos
            base_c = (cloth_pos + out_morphs["female"]) if is_fem_cond else cloth_pos
            morphed_body = base_b + db
            c_morphed_pos = base_c + delta_c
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

                c_morphed2_pos = base_c + delta_c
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

        tgt_names = target_joint_names or body_joint_names or cloth_joint_names
        tgt_by_name = {nm: i for i, nm in enumerate(tgt_names)} if tgt_names else None

        # Remap tables from body_joint_names -> target index & exclude sockets
        body_to_tgt: dict[int, int] = {}
        if body_joint_names and tgt_by_name:
            for bi, bname in enumerate(body_joint_names):
                if not _is_socket_bone_name(bname) and bname in tgt_by_name:
                    body_to_tgt[bi] = tgt_by_name[bname]

        cloth_bones = set(cloth_bone_indices or set())
        cloth_to_tgt: dict[int, int] = {}
        if cloth_joint_names:
            for ci, cname in enumerate(cloth_joint_names):
                if _is_preserved_bone_name(cname):
                    cloth_bones.add(ci)
                if tgt_by_name and cname in tgt_by_name:
                    cloth_to_tgt[ci] = tgt_by_name[cname]

        r_low = (region or "auto").strip().lower()
        strict_head_only = r_low in ("head", "eyes", "brows", "eyebrows", "facial_hair", "ears")
        head_tgt_idx = tgt_by_name.get("Head") if tgt_by_name else None
        neck_tgt_idx = tgt_by_name.get("Neck") if tgt_by_name else None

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
                if cloth_to_tgt:
                    kept: dict[int, float] = {}
                    for j, wt in zip(cloth_joints[i], cloth_weights[i]):
                        fw = float(wt)
                        if fw > 0.0:
                            ti = cloth_to_tgt.get(int(j), int(j))
                            kept[ti] = kept.get(ti, 0.0) + fw
                    top4 = sorted(kept.items(), key=lambda kv: kv[1], reverse=True)[:4]
                    tot = sum(v for _, v in top4)
                    if tot > 1e-12:
                        for slot, (ji, wt) in enumerate(top4):
                            new_j[i, slot] = ji
                            new_w[i, slot] = wt / tot
                        continue
                else:
                    row_w = np.asarray(cloth_weights[i], dtype=np.float32)
                    tot = float(np.sum(row_w))
                    new_j[i] = cloth_joints[i]
                    new_w[i] = row_w / tot if tot > 1e-12 else np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
                    continue

            if strict_head_only and head_tgt_idx is not None:
                if cloth_pos[i, 1] >= 1.50 or neck_tgt_idx is None:
                    new_j[i, 0] = head_tgt_idx
                    new_w[i, 0] = 1.0
                    continue

            accum: dict[int, float] = {}
            for nbr_slot, b_idx in enumerate(knn_idx[i]):
                nbr_w = float(w[i, nbr_slot])
                if nbr_w <= 0.0:
                    continue
                for j_id, j_wt in zip(bj[b_idx], bw[b_idx]):
                    wt = float(j_wt) * nbr_w
                    if wt > 0.0:
                        ji_raw = int(j_id)
                        if body_to_tgt:
                            if ji_raw not in body_to_tgt:
                                continue
                            ji = body_to_tgt[ji_raw]
                        else:
                            ji = ji_raw
                        accum[ji] = accum.get(ji, 0.0) + wt

            if not accum:
                new_j[i, 0] = head_tgt_idx if (strict_head_only and head_tgt_idx is not None) else 0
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
) -> tuple[
    np.ndarray,
    np.ndarray,
    dict[str, np.ndarray],
    np.ndarray | None,
    np.ndarray | None,
    list[str] | None,
]:
    """Collect world-transformed body vertex positions, normals, morph deltas, and skin weights."""
    meshes = body_gltf.get("meshes") or []
    body_joint_names = _resolve_skin_joint_names(body_gltf)
    pos_chunks: list[np.ndarray] = []
    norm_chunks: list[np.ndarray] = []
    joint_chunks: list[np.ndarray] = []
    weight_chunks: list[np.ndarray] = []
    morph_names: list[str] = []
    morph_chunks: dict[str, list[np.ndarray]] = {}

    for mesh_idx, world_m in forge3d._collect_mesh_instances(body_gltf):
        mesh = meshes[mesh_idx]
        r3, t3 = _world_m_parts(world_m)
        target_names = list((mesh.get("extras") or {}).get("targetNames") or [])
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            raw_pos = _read_accessor_array(body_gltf, body_bin, int(attrs["POSITION"])).astype(np.float32)
            nv = len(raw_pos)
            pos = _transform_points(raw_pos, r3, t3)
            tris: np.ndarray | None = None
            if "indices" in prim:
                idx_arr = _read_accessor_array(body_gltf, body_bin, int(prim["indices"])).astype(np.int64).ravel()
                if len(idx_arr) >= 3:
                    tris = idx_arr[: (len(idx_arr) // 3) * 3].reshape(-1, 3)
            if "NORMAL" in attrs:
                raw_norms = _read_accessor_array(body_gltf, body_bin, int(attrs["NORMAL"])).astype(np.float32)
                norms = _transform_normals(raw_norms, r3)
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
                raw_d = _read_accessor_array(body_gltf, body_bin, int(tmap["POSITION"])).astype(np.float32)
                prim_deltas[tname] = _transform_vectors(raw_d, r3)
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
        padded = morph_chunks[tname]
        if len(padded) < len(pos_chunks):
            prefix = [np.zeros((len(c), 3), dtype=np.float32) for c in pos_chunks[: len(pos_chunks) - len(padded)]]
            padded = prefix + padded
        morph_deltas[tname] = np.vstack(padded)

    body_joints = np.vstack(joint_chunks) if len(joint_chunks) == len(pos_chunks) else None
    body_weights = np.vstack(weight_chunks) if len(weight_chunks) == len(pos_chunks) else None
    return body_pos, body_norms, morph_deltas, body_joints, body_weights, body_joint_names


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


def _attach_body_skin_if_missing(
    cloth_gltf: dict[str, Any],
    cloth_bin_buf: bytearray,
    body_gltf: dict[str, Any],
    body_bin: bytes,
) -> list[str] | None:
    """Attach canonical `skins[0]` & skeleton node hierarchy from `body_gltf` when clothing has no skin."""
    if cloth_gltf.get("skins"):
        return _resolve_skin_joint_names(cloth_gltf)
    body_skins = body_gltf.get("skins") or []
    body_nodes = body_gltf.get("nodes") or []
    if not body_skins or not body_nodes:
        return None
    skin0 = body_skins[0]
    joints = [int(j) for j in (skin0.get("joints") or [])]
    if not joints:
        return None

    # Collect full joint closure (joint nodes + any ancestor/child skeleton nodes)
    parent_of: dict[int, int] = {}
    for pi, n in enumerate(body_nodes):
        for ci in n.get("children") or []:
            parent_of[int(ci)] = pi
    keep_set: set[int] = set(joints)
    stack = list(joints)
    while stack:
        cur = stack.pop()
        if cur in parent_of:
            par = parent_of[cur]
            if par not in keep_set and "mesh" not in body_nodes[par]:
                keep_set.add(par)
                stack.append(par)

    cloth_nodes = cloth_gltf.setdefault("nodes", [])
    remap: dict[int, int] = {}
    for old_i in sorted(keep_set):
        remap[old_i] = len(cloth_nodes)
        cloth_nodes.append(copy.deepcopy(body_nodes[old_i]))

    for old_i, new_i in remap.items():
        nd = cloth_nodes[new_i]
        nd.pop("mesh", None)
        nd.pop("skin", None)
        if "children" in nd:
            nd["children"] = [remap[int(c)] for c in nd["children"] if int(c) in remap]
            if not nd["children"]:
                nd.pop("children", None)

    new_skin: dict[str, Any] = {
        "name": skin0.get("name") or "Armature",
        "joints": [remap[j] for j in joints],
    }
    if isinstance(skin0.get("skeleton"), int) and int(skin0["skeleton"]) in remap:
        new_skin["skeleton"] = remap[int(skin0["skeleton"])]
    if "inverseBindMatrices" in skin0:
        ibm_i = int(skin0["inverseBindMatrices"])
        ibm_arr = _read_accessor_array(body_gltf, body_bin, ibm_i).astype(np.float32)
        new_skin["inverseBindMatrices"] = _append_accessor(
            cloth_gltf, cloth_bin_buf, ibm_arr, component_type=5126, acc_type="MAT4"
        )
    cloth_gltf["skins"] = [new_skin]

    for nd in cloth_nodes:
        if "mesh" in nd and "skin" not in nd:
            nd["skin"] = 0

    scenes = cloth_gltf.setdefault("scenes", [{"nodes": []}])
    scene_i = int(cloth_gltf.get("scene") or 0)
    if 0 <= scene_i < len(scenes):
        root_joints = [remap[j] for j in sorted(keep_set) if parent_of.get(j) not in keep_set]
        sc_nodes = scenes[scene_i].setdefault("nodes", [])
        for rj in root_joints:
            if rj not in sc_nodes:
                sc_nodes.append(rj)

    return _resolve_skin_joint_names(cloth_gltf)


def conform_clothing_glb_to_body_glb(
    cloth_glb_bytes: bytes,
    body_glb_bytes: bytes,
    *,
    region: str = "auto",
    min_clearance: float | None = None,
    transfer_weights: bool = False,
    preserve_cloth_weights: bool = True,
    cloth_bone_indices: set[int] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Transfer all body morph targets (and anatomically partitioned skin weights) onto a clothing GLB."""
    body_gltf, body_bin = forge3d._parse_glb_chunks(body_glb_bytes)
    (
        body_pos,
        body_norms,
        body_morph_deltas,
        body_joints,
        body_weights,
        body_joint_names,
    ) = _extract_body_geometry(body_gltf, body_bin)
    if not body_morph_deltas:
        raise ValueError("Body GLB contains no morph targets to transfer")

    cloth_gltf_raw, cloth_bin_raw = forge3d._parse_glb_chunks(cloth_glb_bytes)
    cloth_gltf = copy.deepcopy(cloth_gltf_raw)
    bin_buf = bytearray(cloth_bin_raw)

    cloth_joint_names = _resolve_skin_joint_names(cloth_gltf)
    target_joint_names = cloth_joint_names
    if transfer_weights:
        if cloth_joint_names is None:
            target_joint_names = _attach_body_skin_if_missing(cloth_gltf, bin_buf, body_gltf, body_bin)
        elif body_joint_names:
            target_joint_names = cloth_joint_names

    # Map mesh_idx -> node world_m so vertices are fitted in world space without altering local mesh transforms
    mesh_world_mats: dict[int, list[float]] = {}
    for m_idx, wm in forge3d._collect_mesh_instances(cloth_gltf):
        mesh_world_mats.setdefault(m_idx, wm)

    morph_names = list(body_morph_deltas.keys())
    total_verts = 0
    transferred_any_weights = False

    for mesh_idx, mesh in enumerate(cloth_gltf.get("meshes") or []):
        prims = mesh.get("primitives") or []
        if not prims:
            continue
        r3, t3 = _world_m_parts(mesh_world_mats.get(mesh_idx))
        try:
            inv_r3_t = np.linalg.inv(r3).T.astype(np.float32)
        except np.linalg.LinAlgError:
            inv_r3_t = r3.astype(np.float32)

        for prim in prims:
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            raw_cloth_pos = _read_accessor_array(cloth_gltf, cloth_bin_raw, int(attrs["POSITION"])).astype(np.float32)
            cloth_pos_w = _transform_points(raw_cloth_pos, r3, t3)
            total_verts += len(raw_cloth_pos)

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

            out_morphs_w, out_skin = conform_mesh_morphs_and_weights(
                body_pos,
                body_norms,
                body_morph_deltas,
                cloth_pos_w,
                body_joints=body_joints,
                body_weights=body_weights,
                cloth_joints=cloth_joints,
                cloth_weights=cloth_weights,
                cloth_bone_indices=cloth_bone_indices,
                body_joint_names=body_joint_names,
                cloth_joint_names=cloth_joint_names,
                target_joint_names=target_joint_names,
                region=region,
                min_clearance=min_clearance,
                transfer_weights=transfer_weights,
                preserve_cloth_weights=preserve_cloth_weights,
                cloth_tris=cloth_tris,
            )

            new_targets: list[dict[str, int]] = []
            for mname in morph_names:
                delta_local = (out_morphs_w[mname] @ inv_r3_t).astype("<f4")
                acc_idx = _append_accessor(
                    cloth_gltf,
                    bin_buf,
                    delta_local,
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
        "region": region,
        "min_clearance": min_clearance if min_clearance is not None else default_clearance_for_region(region),
        "morph_targets": morph_names,
        "vertex_count": total_verts,
        "transferred_weights": transferred_any_weights,
    }


def _pack_u16_vec4(arr: np.ndarray) -> bytes:
    """Helper for testing or direct packing of u16 VEC4."""
    return b"".join(struct.pack("<4H", *(int(x) for x in row)) for row in arr)
