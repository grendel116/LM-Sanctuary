"""Live Blender Outfit & Morph Studio operators (morph & skin-weight conforming)."""

from __future__ import annotations

import math
from typing import Any

import bpy  # type: ignore[import-not-found]
from mathutils import Vector  # type: ignore[import-not-found]
from mathutils.kdtree import KDTree  # type: ignore[import-not-found]

from . import rig_ops


def find_reference_body(
    context: bpy.types.Context,
    exclude: set[bpy.types.Object] | None = None,
) -> bpy.types.Object | None:
    """Locate the scene's ReferenceBody or base body mesh carrying Shape Keys."""
    excluded = exclude or set()
    scene = getattr(context, "scene", None)
    if scene is None:
        return None
    fallback: bpy.types.Object | None = None
    for obj in scene.objects:
        if obj in excluded or obj.type != "MESH":
            continue
        sk = getattr(obj.data, "shape_keys", None)
        if sk is None or len(sk.key_blocks) <= 1:
            continue
        if obj.get("oasis_reference_body"):
            return obj
        in_body_col = any("body" in c.name.lower() for c in getattr(obj, "users_collection", ()))
        if "body" in obj.name.lower() or in_body_col:
            fallback = fallback or obj
    return fallback


def _build_edge_neighbors(mesh: bpy.types.Mesh, num_verts: int) -> list[list[int]]:
    neighbors: list[list[int]] = [[] for _ in range(num_verts)]
    for edge in mesh.edges:
        u, v = int(edge.vertices[0]), int(edge.vertices[1])
        if 0 <= u < num_verts and 0 <= v < num_verts and u != v:
            neighbors[u].append(v)
            neighbors[v].append(u)
    return neighbors


def _smooth_push_field(push: list[Vector], neighbors: list[list[int]]) -> list[Vector]:
    out: list[Vector] = []
    for i, p in enumerate(push):
        nbs = neighbors[i]
        if not nbs:
            out.append(p.copy())
            continue
        avg = Vector((0.0, 0.0, 0.0))
        for nb in nbs:
            avg += push[nb]
        avg /= float(len(nbs))
        out.append(p * 0.5 + avg * 0.5)
    return out


def _transfer_body_weights(
    cloth_obj: bpy.types.Object,
    body_obj: bpy.types.Object,
    knn_hits: list[list[tuple[int, float]]],
    *,
    preserve_cloth_weights: bool = True,
    rig_obj: bpy.types.Object | None = None,
) -> None:
    body_groups = {vg.index: vg.name for vg in body_obj.vertex_groups}
    body_vweights: list[list[tuple[str, float]]] = []
    for v in body_obj.data.vertices:
        entries = [
            (body_groups[g.group], float(g.weight))
            for g in v.groups
            if g.group in body_groups and float(g.weight) > 0.0
        ]
        body_vweights.append(entries)

    cloth_groups = {vg.index: vg.name for vg in cloth_obj.vertex_groups}
    num_cloth = len(cloth_obj.data.vertices)
    preserved_verts: set[int] = set()
    if preserve_cloth_weights:
        for i, v in enumerate(cloth_obj.data.vertices):
            if any(
                cloth_groups.get(g.group, "").startswith("Cloth") and float(g.weight) > 0.0
                for g in v.groups
            ):
                preserved_verts.add(i)

    clear_indices = [i for i in range(num_cloth) if i not in preserved_verts]
    if clear_indices:
        for vg in list(cloth_obj.vertex_groups):
            try:
                vg.remove(clear_indices)
            except Exception:
                pass

    group_cache = {vg.name: vg for vg in cloth_obj.vertex_groups}
    for i in clear_indices:
        accum: dict[str, float] = {}
        for b_idx, nbr_w in knn_hits[i]:
            if nbr_w <= 0.0:
                continue
            for gname, gwt in body_vweights[b_idx]:
                w_val = nbr_w * gwt
                if w_val > 0.0:
                    accum[gname] = accum.get(gname, 0.0) + w_val
        if not accum:
            continue
        top4 = sorted(accum.items(), key=lambda kv: kv[1], reverse=True)[:4]
        total = sum(wt for _, wt in top4)
        if total <= 1e-12:
            continue
        for gname, wt in top4:
            vg = group_cache.get(gname)
            if vg is None:
                vg = cloth_obj.vertex_groups.new(name=gname)
                group_cache[gname] = vg
            vg.add([i], float(wt / total), "REPLACE")

    if rig_obj is not None:
        arm_mods = [m for m in cloth_obj.modifiers if m.type == "ARMATURE"]
        mod = arm_mods[0] if arm_mods else cloth_obj.modifiers.new(name="OasisArmature", type="ARMATURE")
        mod.object = rig_obj
        if cloth_obj.parent is None:
            cloth_obj.parent = rig_obj
            cloth_obj.matrix_parent_inverse.identity()


def conform_blender_clothing_to_body(
    cloth_obj: bpy.types.Object,
    body_obj: bpy.types.Object,
    *,
    transfer_weights: bool = True,
    preserve_cloth_weights: bool = True,
    rig_obj: bpy.types.Object | None = None,
    k: int = 12,
    min_clearance: float = 0.0025,
    max_hug_dist: float = 0.08,
) -> list[str]:
    """Transfer all Shape Keys (and optionally vertex weights) from `body_obj` to `cloth_obj`."""
    body_sk = getattr(body_obj.data, "shape_keys", None)
    if body_sk is None or len(body_sk.key_blocks) <= 1:
        raise ValueError(f"Body mesh '{body_obj.name}' has no morph Shape Keys to transfer")

    body_mw = body_obj.matrix_world
    body_norm_mat = body_mw.to_3x3().inverted_safe().transposed()
    cloth_mw = cloth_obj.matrix_world
    cloth_inv_3x3 = cloth_mw.to_3x3().inverted_safe()

    body_basis_blocks = body_sk.key_blocks[0].data
    n_body = len(body_obj.data.vertices)
    if n_body == 0:
        raise ValueError(f"Body mesh '{body_obj.name}' has no vertices")

    body_world_pos = [body_mw @ body_basis_blocks[i].co for i in range(n_body)]
    body_world_norms = [(body_norm_mat @ body_obj.data.vertices[i].normal).normalized() for i in range(n_body)]

    kd = KDTree(n_body)
    for i, co in enumerate(body_world_pos):
        kd.insert(co, i)
    kd.balance()

    cloth_sk = getattr(cloth_obj.data, "shape_keys", None)
    if cloth_sk is None or len(cloth_sk.key_blocks) == 0:
        cloth_obj.shape_key_add(name="Basis", from_mix=False)
        cloth_sk = cloth_obj.data.shape_keys

    cloth_basis_blocks = cloth_sk.key_blocks[0].data
    n_cloth = len(cloth_obj.data.vertices)
    cloth_basis_local = [cloth_basis_blocks[i].co.copy() for i in range(n_cloth)]
    cloth_world_pos = [cloth_mw @ co for co in cloth_basis_local]

    k_eff = max(1, min(int(k), n_body))
    knn_hits: list[list[tuple[int, float]]] = []
    nearest_idx: list[int] = []
    basis_clearance: list[float] = []
    hug_mask: list[bool] = []

    for c_w in cloth_world_pos:
        raw_hits = kd.find_n(c_w, k_eff)
        idx0 = int(raw_hits[0][1])
        d_min = float(raw_hits[0][2])
        sigma = max(0.022, d_min * 0.85)
        raw_w = [math.exp(-((float(d) - d_min) / sigma) ** 2) for _, _, d in raw_hits]
        w_sum = max(sum(raw_w), 1e-12)
        knn_hits.append([(int(idx), wt / w_sum) for (_, idx, _), wt in zip(raw_hits, raw_w)])

        c_basis = float((c_w - body_world_pos[idx0]).dot(body_world_norms[idx0]))
        nearest_idx.append(idx0)
        basis_clearance.append(c_basis)
        hug_mask.append(-0.002 <= c_basis <= max_hug_dist)

    neighbors = _build_edge_neighbors(cloth_obj.data, n_cloth)
    transferred_names: list[str] = []

    for kb in body_sk.key_blocks[1:]:
        body_deltas_world = [
            (body_mw @ kb.data[i].co) - body_world_pos[i]
            for i in range(n_body)
        ]

        morphed_body_pos = [body_world_pos[i] + body_deltas_world[i] for i in range(n_body)]
        morphed_kd = KDTree(n_body)
        for i, co in enumerate(morphed_body_pos):
            morphed_kd.insert(co, i)
        morphed_kd.balance()

        deltas_world: list[Vector] = []
        push: list[Vector] = []
        any_pen = False
        for i, c_w in enumerate(cloth_world_pos):
            dw = Vector((0.0, 0.0, 0.0))
            for b_idx, wt in knn_hits[i]:
                dw += body_deltas_world[b_idx] * wt
            deltas_world.append(dw)

            p_vec = Vector((0.0, 0.0, 0.0))
            if hug_mask[i]:
                m_co, m_idx, d_m0 = morphed_kd.find(c_w + dw)
                c_morphed = float((c_w + dw - m_co).dot(body_world_norms[int(m_idx)]))
                target_c = max(basis_clearance[i], min_clearance)
                if float(d_m0) < max_hug_dist and c_morphed < target_c:
                    p_vec = body_world_norms[int(m_idx)] * (target_c - c_morphed)
                    any_pen = True
            push.append(p_vec)

        if any_pen:
            push = _smooth_push_field(push, neighbors)
            for i in range(n_cloth):
                deltas_world[i] += push[i]
                if hug_mask[i]:
                    m_co, m_idx, d_m2 = morphed_kd.find(cloth_world_pos[i] + deltas_world[i])
                    c_m2 = float((cloth_world_pos[i] + deltas_world[i] - m_co).dot(body_world_norms[int(m_idx)]))
                    target_c = max(basis_clearance[i], min_clearance)
                    if float(d_m2) < max_hug_dist and c_m2 < target_c:
                        deltas_world[i] += body_world_norms[int(m_idx)] * (target_c - c_m2)

        cloth_kb = cloth_sk.key_blocks.get(kb.name)
        if cloth_kb is None:
            cloth_kb = cloth_obj.shape_key_add(name=kb.name, from_mix=False)
        cloth_kb.slider_min = kb.slider_min
        cloth_kb.slider_max = kb.slider_max

        for i in range(n_cloth):
            delta_local = cloth_inv_3x3 @ deltas_world[i]
            cloth_kb.data[i].co = cloth_basis_local[i] + delta_local

        transferred_names.append(kb.name)

    if transfer_weights:
        _transfer_body_weights(
            cloth_obj,
            body_obj,
            knn_hits,
            preserve_cloth_weights=preserve_cloth_weights,
            rig_obj=rig_obj,
        )

    return transferred_names


def sync_morph_preview(self: Any, context: bpy.types.Context) -> None:
    """Apply the selected preview Shape Key weight across body and clothing meshes simultaneously."""
    scene = getattr(context, "scene", None)
    if scene is None:
        return
    target_name = str(getattr(scene, "sanctuary_morph_preview_name", "NONE") or "NONE")
    weight = float(getattr(scene, "sanctuary_morph_preview_weight", 0.0) or 0.0)
    for obj in scene.objects:
        if obj.type != "MESH":
            continue
        sk = getattr(obj.data, "shape_keys", None)
        if sk is None or len(sk.key_blocks) <= 1:
            continue
        for kb in sk.key_blocks[1:]:
            kb.value = weight if kb.name == target_name else 0.0


class SANCTUARY_OT_conform_clothing(bpy.types.Operator):
    """Transfer all Shape Keys (and optional weights) from the reference body to selected clothing"""

    bl_idname = "sanctuary.conform_clothing"
    bl_label = "Conform Clothing to Body"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        selected_meshes = [o for o in context.selected_objects if o.type == "MESH"]
        if not selected_meshes:
            self.report({"ERROR"}, "Select at least one clothing MESH object to conform")
            return {"CANCELLED"}

        active = context.view_layer.objects.active
        body_obj = None
        if (
            len(selected_meshes) >= 2
            and active in selected_meshes
            and getattr(active.data, "shape_keys", None) is not None
            and len(active.data.shape_keys.key_blocks) > 1
            and any("body" in o.name.lower() for o in (active,))
        ):
            body_obj = active
            targets = [o for o in selected_meshes if o != body_obj and not o.get("oasis_reference_body")]
        else:
            targets = [o for o in selected_meshes if not o.get("oasis_reference_body")]
            body_obj = find_reference_body(context, exclude=set(targets))

        if body_obj is None:
            self.report({"ERROR"}, "No reference body with Shape Keys found. Click 'Import Ref Body' first.")
            return {"CANCELLED"}
        if not targets:
            self.report({"ERROR"}, "Select a non-reference clothing MESH object")
            return {"CANCELLED"}

        scene = context.scene
        transfer_weights = bool(getattr(scene, "sanctuary_transfer_weights", True))
        preserve_cloth = bool(getattr(scene, "sanctuary_preserve_cloth_weights", True))
        rig = rig_ops.find_or_check_rig(context)

        transferred: list[str] = []
        for cloth_obj in targets:
            transferred = conform_blender_clothing_to_body(
                cloth_obj,
                body_obj,
                transfer_weights=transfer_weights,
                preserve_cloth_weights=preserve_cloth,
                rig_obj=rig,
            )

        sync_morph_preview(scene, context)
        self.report(
            {"INFO"},
            f"Conformed {len(targets)} mesh(es) to {body_obj.name} ({len(transferred)} morphs)",
        )
        return {"FINISHED"}
