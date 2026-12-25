"""BodySlide, Focused Head/Face Sliders, Modular Part Swapper, and Sculpt Neck-Seam Lock."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import bpy
import numpy as np
from mathutils import Vector

from . import glb_io, rig_ops, vfs_io

RUNTIME_MORPH_KEYS = (
    "female",
    "slim",
    "muscular",
    "large",
    "female_slim",
    "female_muscular",
    "female_large",
    "proportions",
)

CORE_NEUTRAL_VPATHS = {
    "body": "meshes/actors/humanoid/body_base.glb",
    "head": "meshes/actors/humanoid/heads/head_default.glb",
    "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
}

# In-memory cache per Blender session keyed by object name so numpy arrays stay fast
_NEUTRAL_CACHE: dict[str, dict[str, Any]] = {}
_MORPH_BANK_CACHE: dict[str, dict[str, Any]] = {}
_SCULPT_SNAPSHOT: dict[str, np.ndarray] = {}
_ATTACHMENT_SNAPSHOTS: dict[str, dict[str, Any]] = {}


def clear_session_caches() -> None:
    _NEUTRAL_CACHE.clear()
    _MORPH_BANK_CACHE.clear()
    _SCULPT_SNAPSHOT.clear()
    _ATTACHMENT_SNAPSHOTS.clear()


def get_morph_bank(ctx: vfs_io.VfsContext, force_reload: bool = False) -> dict[str, Any]:
    layer_sig = "|".join(str(d) for _, _, ds in ctx.plugin_layers for d in ds)
    key = f"{ctx.repo_root}::{ctx.loadorder_path}::{layer_sig}"
    if force_reload or key not in _MORPH_BANK_CACHE:
        _MORPH_BANK_CACHE[key] = vfs_io.load_merged_morph_bank(ctx)
    return _MORPH_BANK_CACHE[key]


def _gltf_delta_to_bl(delta_gltf: np.ndarray) -> np.ndarray:
    out = np.empty_like(delta_gltf, dtype=np.float32)
    out[:, 0] = delta_gltf[:, 0]
    out[:, 1] = -delta_gltf[:, 2]
    out[:, 2] = delta_gltf[:, 1]
    return out


def _read_mesh_basis_coords(obj: bpy.types.Object) -> np.ndarray:
    kb = getattr(obj.data, "shape_keys", None)
    if kb and "Basis" in kb.key_blocks:
        pts = kb.key_blocks["Basis"].data
        arr = np.empty(len(pts) * 3, dtype=np.float32)
        pts.foreach_get("co", arr)
        return arr.reshape((-1, 3))
    vs = obj.data.vertices
    arr = np.empty(len(vs) * 3, dtype=np.float32)
    vs.foreach_get("co", arr)
    return arr.reshape((-1, 3))


def _write_mesh_basis_and_runtime_keys(
    obj: bpy.types.Object,
    new_basis: np.ndarray,
    runtime_deltas: dict[str, np.ndarray],
) -> None:
    kb = getattr(obj.data, "shape_keys", None)
    if kb and "Basis" in kb.key_blocks:
        kb.key_blocks["Basis"].data.foreach_set("co", new_basis.astype(np.float32).ravel())
        for kname, r_delta in runtime_deltas.items():
            if kname in kb.key_blocks and len(r_delta) == len(new_basis):
                shifted = (new_basis + r_delta).astype(np.float32)
                kb.key_blocks[kname].data.foreach_set("co", shifted.ravel())
    obj.data.vertices.foreach_set("co", new_basis.astype(np.float32).ravel())
    obj.data.update()


def _build_body_pivot_guard(obj: bpy.types.Object) -> dict[str, Any]:
    """Build per-vertex weight masks so BodySlide sculpting preserves skeleton.glb finger, wrist, knee, and ankle pivots."""
    n_v = len(obj.data.vertices)
    vg_names = {vg.index: vg.name for vg in obj.vertex_groups}
    finger_prefixes = ("Thumb", "Index", "Middle", "Ring", "Pinky")

    w_arm_hand = np.zeros(n_v, dtype=np.float32)
    w_hand_fingers = np.zeros(n_v, dtype=np.float32)
    w_foot_toes = np.zeros(n_v, dtype=np.float32)
    w_calf_l = np.zeros(n_v, dtype=np.float32)
    w_calf_r = np.zeros(n_v, dtype=np.float32)

    for vi, v in enumerate(obj.data.vertices):
        for g in v.groups:
            bn = vg_names.get(g.group, "")
            w = float(g.weight)
            if w <= 1e-6:
                continue
            if bn in ("UpperArm.L", "UpperArm.R", "Forearm.L", "Forearm.R", "Hand.L", "Hand.R") or bn.startswith(finger_prefixes):
                w_arm_hand[vi] += w
            if bn in ("Hand.L", "Hand.R") or bn.startswith(finger_prefixes):
                w_hand_fingers[vi] += w
            if bn in ("Foot.L", "Foot.R", "Toe.L", "Toe.R"):
                w_foot_toes[vi] += w
            if bn == "Calf.L":
                w_calf_l[vi] += w
            elif bn == "Calf.R":
                w_calf_r[vi] += w

    return {
        "arm_hand_scale": np.clip(1.0 - w_arm_hand, 0.0, 1.0)[:, None],
        "hand_finger_scale": np.clip(1.0 - w_hand_fingers, 0.0, 1.0)[:, None],
        "foot_toe_scale": np.clip(1.0 - w_foot_toes, 0.0, 1.0)[:, None],
        "calf_l_mask": w_calf_l > 0.25,
        "calf_r_mask": w_calf_r > 0.25,
    }


def _read_core_neutral_basis_and_runtime_deltas(
    core_glb_path: Path,
) -> tuple[np.ndarray, dict[str, np.ndarray]] | None:
    """Read pristine neutral Basis vertices and runtime morph deltas from a core .glb in Blender coords."""
    gltf, bb = glb_io.parse_glb(core_glb_path.read_bytes())
    meshes = gltf.get("meshes") or []
    if not meshes or not (meshes[0].get("primitives") or []):
        return None
    prim = meshes[0]["primitives"][0]
    pos_acc = (prim.get("attributes") or {}).get("POSITION")
    if pos_acc is None:
        return None
    pos_gltf = glb_io.read_accessor(gltf, bb, int(pos_acc)).astype(np.float32)
    if len(pos_gltf) == 0:
        return None
    basis_bl = _gltf_delta_to_bl(pos_gltf)

    target_names = list(((meshes[0].get("extras") or {}).get("targetNames")) or [])
    runtime_deltas: dict[str, np.ndarray] = {}
    for ti, tgt in enumerate(prim.get("targets") or []):
        if ti >= len(target_names):
            break
        tname = str(target_names[ti])
        if tname not in RUNTIME_MORPH_KEYS or "POSITION" not in tgt:
            continue
        d_gltf = glb_io.read_accessor(gltf, bb, int(tgt["POSITION"])).astype(np.float32)
        if len(d_gltf) == len(basis_bl):
            runtime_deltas[tname] = _gltf_delta_to_bl(d_gltf)
    return basis_bl, runtime_deltas


_SEAM_RING_WEIGHTS = (0.0, 0.25, 0.65, 0.90)


def _compute_seam_ring_falloff(obj: bpy.types.Object, seam_indices: list[int]) -> np.ndarray | None:
    """Compute smooth 0..3 topological ring falloff around neck seam (0.0 on R0, 0.25 R1, 0.65 R2, 0.90 R3)."""
    n_v = len(obj.data.vertices)
    if n_v == 0 or not seam_indices:
        return None
    valid_seeds = [int(i) for i in seam_indices if 0 <= int(i) < n_v]
    if not valid_seeds:
        return None

    key_map: dict[tuple[float, float, float], list[int]] = {}
    v_to_k: list[tuple[float, float, float]] = []
    for v in obj.data.vertices:
        k = (round(float(v.co.x), 4), round(float(v.co.y), 4), round(float(v.co.z), 4))
        key_map.setdefault(k, []).append(v.index)
        v_to_k.append(k)

    adj: dict[tuple[float, float, float], set[tuple[float, float, float]]] = {k: set() for k in key_map}
    for poly in obj.data.polygons:
        pvs = list(poly.vertices)
        m = len(pvs)
        for idx in range(m):
            ka = v_to_k[pvs[idx]]
            kb = v_to_k[pvs[(idx + 1) % m]]
            if ka != kb:
                adj[ka].add(kb)
                adj[kb].add(ka)

    ring_dist: dict[tuple[float, float, float], int] = {}
    frontier: set[tuple[float, float, float]] = {v_to_k[i] for i in valid_seeds}
    for r_i in range(len(_SEAM_RING_WEIGHTS)):
        if not frontier:
            break
        nxt: set[tuple[float, float, float]] = set()
        for k in frontier:
            if k not in ring_dist:
                ring_dist[k] = r_i
                for nb in adj.get(k, ()):
                    if nb not in ring_dist:
                        nxt.add(nb)
        frontier = nxt

    falloff = np.ones((n_v, 1), dtype=np.float32)
    for k, d in ring_dist.items():
        w = _SEAM_RING_WEIGHTS[d]
        for vi in key_map[k]:
            falloff[vi, 0] = w
    return falloff


def _eval_slider_delta_bl(
    n_verts: int,
    sliders: Any,
    d_map: dict[str, np.ndarray],
    seam_idx: list[int],
    guard: dict[str, Any] | None,
) -> np.ndarray:
    """Evaluate active BodySlide/Face sliders into a Blender-space vertex displacement array."""
    acc_gltf = np.zeros((n_verts, 3), dtype=np.float32)
    for item in sliders:
        v = float(item.value)
        if abs(v) <= 1e-5:
            continue
        if v > 0.0 and item.pos_target:
            tid, w = item.pos_target, v
        elif v < 0.0 and item.neg_target:
            tid, w = item.neg_target, -v
        else:
            continue
        arr = d_map.get(tid)
        if arr is not None and len(arr) == n_verts:
            contrib = w * arr
            if guard is not None:
                # Keep hands, 30 finger knuckles, and feet/toes locked to skeleton.glb pivots;
                # prevent torso/chest/shoulder sliders from shifting arm/hand/finger centers.
                if not tid.startswith(("arms/", "hands/")):
                    contrib = contrib * guard["arm_hand_scale"]
                else:
                    contrib = contrib * guard["hand_finger_scale"]
                contrib = contrib * guard["foot_toe_scale"]
            acc_gltf += contrib

    if guard is not None:
        # Remove rigid centroid drift on knees/calves so calf sculpting stays radial around Calf.L/R
        for cm in (guard["calf_l_mask"], guard["calf_r_mask"]):
            if np.any(cm):
                acc_gltf[cm] -= acc_gltf[cm].mean(axis=0, keepdims=True)

    total_bl = _gltf_delta_to_bl(acc_gltf)
    if seam_idx:
        valid_seam = [i for i in seam_idx if 0 <= i < len(total_bl)]
        if valid_seam:
            total_bl[valid_seam] = 0.0
    return total_bl


def cache_neutral_geometry(obj: bpy.types.Object, slot: str) -> None:
    """Record unmodified neutral Basis and runtime shape-key deltas for non-destructive evaluation."""
    basis = _read_mesh_basis_coords(obj)
    runtime_deltas: dict[str, np.ndarray] = {}
    kb = getattr(obj.data, "shape_keys", None)
    if kb and "Basis" in kb.key_blocks:
        for kname in RUNTIME_MORPH_KEYS:
            if kname in kb.key_blocks:
                sk_arr = np.empty(len(basis) * 3, dtype=np.float32)
                kb.key_blocks[kname].data.foreach_get("co", sk_arr)
                runtime_deltas[kname] = sk_arr.reshape((-1, 3)) - basis
    _NEUTRAL_CACHE[obj.name] = {
        "slot": slot,
        "basis": basis.copy(),
        "runtime_deltas": runtime_deltas,
        "sculpt_delta": np.zeros_like(basis, dtype=np.float32),
        "pivot_guard": _build_body_pivot_guard(obj) if slot == "body" else None,
        "is_core_topology": False,
        "core_vpath": CORE_NEUTRAL_VPATHS.get(slot, ""),
    }


def init_non_destructive_slot_cache(
    ctx: vfs_io.VfsContext,
    obj: bpy.types.Object,
    slot: str,
    sliders: Any,
    bank: dict[str, Any],
) -> None:
    """Pin neutral Basis to pristine core mesh and extract orthogonal sculpt_delta = loaded - (core + sliders)."""
    loaded_basis = _read_mesh_basis_coords(obj)
    loaded_runtime_deltas: dict[str, np.ndarray] = {}
    kb = getattr(obj.data, "shape_keys", None)
    if kb and "Basis" in kb.key_blocks:
        for kname in RUNTIME_MORPH_KEYS:
            if kname in kb.key_blocks:
                sk_arr = np.empty(len(loaded_basis) * 3, dtype=np.float32)
                kb.key_blocks[kname].data.foreach_get("co", sk_arr)
                loaded_runtime_deltas[kname] = sk_arr.reshape((-1, 3)) - loaded_basis

    guard = _build_body_pivot_guard(obj) if slot == "body" else None
    core_vp = CORE_NEUTRAL_VPATHS.get(slot, "")
    core_disk = vfs_io.resolve_vfs(ctx, core_vp) if core_vp else None
    parsed_core = (
        _read_core_neutral_basis_and_runtime_deltas(core_disk)
        if core_disk is not None and core_disk.is_file()
        else None
    )

    seam_idx = (
        (bank.get("body_seam_indices") or [])
        if slot == "body"
        else (bank.get("head_seam_indices") or [])
        if slot == "head"
        else []
    )
    seam_falloff = _compute_seam_ring_falloff(obj, seam_idx)

    if parsed_core is not None and len(parsed_core[0]) == len(loaded_basis):
        core_basis, core_runtime = parsed_core
        runtime_deltas = dict(loaded_runtime_deltas)
        runtime_deltas.update(core_runtime)
        cur_vp = str(obj.get("oasis_vpath") or "")
        if cur_vp and cur_vp != core_vp:
            d_key = "body_deltas" if slot == "body" else "head_deltas" if slot == "head" else "eyes_deltas"
            d_map = bank.get(d_key) or {}
            slider_delta_bl = _eval_slider_delta_bl(len(core_basis), sliders, d_map, seam_idx, guard)
            if seam_falloff is not None and len(seam_falloff) == len(slider_delta_bl):
                slider_delta_bl = slider_delta_bl * seam_falloff
            raw_sculpt = loaded_basis - (core_basis + slider_delta_bl)
            raw_sculpt[np.abs(raw_sculpt) < 1e-5] = 0.0
            if seam_idx:
                valid_seam = [i for i in seam_idx if 0 <= i < len(raw_sculpt)]
                if valid_seam:
                    raw_sculpt[valid_seam] = 0.0
            sculpt_delta = raw_sculpt.astype(np.float32)
        else:
            sculpt_delta = np.zeros_like(core_basis, dtype=np.float32)

        _NEUTRAL_CACHE[obj.name] = {
            "slot": slot,
            "basis": core_basis.copy(),
            "runtime_deltas": runtime_deltas,
            "sculpt_delta": sculpt_delta,
            "pivot_guard": guard,
            "seam_falloff": seam_falloff,
            "is_core_topology": True,
            "core_vpath": core_vp,
        }
        return

    _NEUTRAL_CACHE[obj.name] = {
        "slot": slot,
        "basis": loaded_basis.copy(),
        "runtime_deltas": loaded_runtime_deltas,
        "sculpt_delta": np.zeros_like(loaded_basis, dtype=np.float32),
        "pivot_guard": guard,
        "seam_falloff": seam_falloff,
        "is_core_topology": False,
        "core_vpath": core_vp,
    }


_SLOT_CANONICAL_ALIAS = {
    "wings": "back",
    "pelvis_attachment": "pelvis",
    "genital": "pelvis",
    "eyebrows": "brows",
}

_SLOT_EQUIV_GROUPS: dict[str, tuple[str, ...]] = {
    "back": ("back", "wings"),
    "wings": ("back", "wings"),
    "pelvis": ("pelvis", "pelvis_attachment", "genital"),
    "pelvis_attachment": ("pelvis", "pelvis_attachment", "genital"),
    "genital": ("pelvis", "pelvis_attachment", "genital"),
    "brows": ("brows", "eyebrows"),
    "eyebrows": ("brows", "eyebrows"),
}

_SLOT_DEFAULT_SOCKETS = {
    "hair": "head_mount",
    "back": "back_mount",
    "tail": "tail_mount",
    "pelvis": "pelvis_mount",
    "head_mount": "head_mount",
}


def _socket_rel_matrix_np(
    context: bpy.types.Context,
    obj: bpy.types.Object,
    arm_obj: bpy.types.Object | None,
    skel_path: Path | None,
    attach_socket: str,
    female_weight: float,
) -> np.ndarray:
    from mathutils import Matrix

    if arm_obj is None or skel_path is None or not skel_path.is_file():
        return np.array(obj.matrix_world, dtype=np.float32)
    prev_pose_pos = getattr(arm_obj.data, "pose_position", "POSE")
    prev_arm_scl = arm_obj.scale.copy()
    arm_obj.data.pose_position = "REST"
    arm_obj.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()
    try:
        _, mat_sock_bl = rig_ops.resolve_socket_bl_matrix(skel_path, attach_socket, female_weight)
        sock_world = arm_obj.matrix_world @ mat_sock_bl
        rel = sock_world.inverted() @ obj.matrix_world
        return np.array(rel, dtype=np.float32)
    finally:
        arm_obj.data.pose_position = prev_pose_pos
        arm_obj.scale = prev_arm_scl
        context.view_layer.update()


def _record_attachment_snapshot(
    context: bpy.types.Context,
    obj: bpy.types.Object,
    skel_path: Path | None,
    female_weight: float,
) -> None:
    sock = str(obj.get("oasis_attach_socket") or _SLOT_DEFAULT_SOCKETS.get(str(obj.get("oasis_slot") or ""), "head_mount"))
    arm_obj = bpy.data.objects.get("OasisHumanoid")
    _ATTACHMENT_SNAPSHOTS[obj.name] = {
        "verts": _read_mesh_basis_coords(obj).copy(),
        "rel_mat": _socket_rel_matrix_np(context, obj, arm_obj, skel_path, sock, female_weight),
    }


def _is_attachment_dirty(
    context: bpy.types.Context,
    obj: bpy.types.Object,
    skel_path: Path | None,
    female_weight: float,
) -> bool:
    snap = _ATTACHMENT_SNAPSHOTS.get(obj.name)
    if snap is None:
        return True
    cur_verts = _read_mesh_basis_coords(obj)
    if cur_verts.shape != snap["verts"].shape or float(np.max(np.abs(cur_verts - snap["verts"]))) > 1e-5:
        return True
    sock = str(obj.get("oasis_attach_socket") or _SLOT_DEFAULT_SOCKETS.get(str(obj.get("oasis_slot") or ""), "head_mount"))
    arm_obj = bpy.data.objects.get("OasisHumanoid")
    cur_rel = _socket_rel_matrix_np(context, obj, arm_obj, skel_path, sock, female_weight)
    return float(np.max(np.abs(cur_rel - snap["rel_mat"]))) > 1e-5


def export_active_head_attachment(
    context: bpy.types.Context,
    *,
    target_slot: str = "hair",
    target_editor_id: str | None = None,
) -> dict[str, Any]:
    """Bake Object-Mode fit tweaks + vertex edits on the active/staged head attachment and save cleanly into .oesp."""
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    pid, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
    arm = bpy.data.objects.get("OasisHumanoid")
    skel_p = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")

    head_slots = ("hair", "head_mount", "facial_hair", "brows")
    obj: bpy.types.Object | None = None
    act = context.view_layer.objects.active
    if act is not None and not act.get("oasis_reference_body"):
        if act.type == "MESH" and (act.get("oasis_slot") in head_slots or act.get("oasis_attach_socket") == "head_mount"):
            obj = act
        elif act.type == "ARMATURE" and act.name != "OasisHumanoid":
            for ch in act.children:
                if ch.type == "MESH" and not ch.get("oasis_reference_body"):
                    obj = ch
                    break
    if obj is None:
        for cand_slot in (target_slot, "hair", "head_mount"):
            cand = find_actor_slot_obj(cand_slot)
            if cand is not None:
                obj = cand
                break
    if obj is None or obj.type != "MESH":
        raise RuntimeError("No head-mounted hair or attachment mesh found in scene")

    slot = canonicalize_slot_name(str(obj.get("oasis_slot") or target_slot or "hair"))
    local_arm: bpy.types.Object | None = None
    local_arm_nm = str(obj.get("oasis_local_armature") or "")
    if local_arm_nm and local_arm_nm in bpy.data.objects and bpy.data.objects[local_arm_nm].type == "ARMATURE":
        local_arm = bpy.data.objects[local_arm_nm]
    else:
        for mod in obj.modifiers:
            if mod.type == "ARMATURE" and mod.object is not None and mod.object.name != "OasisHumanoid":
                local_arm = mod.object
                break
        if local_arm is None and obj.parent is not None and obj.parent.type == "ARMATURE" and obj.parent.name != "OasisHumanoid":
            local_arm = obj.parent

    eff_id = (target_editor_id or getattr(st, "actor_editor_id", "") or (st.editor_id if st.record_type == "Actor" else "")).strip()
    slug = (eff_id.split(":", 1)[-1] if eff_id else "actor_custom").strip()
    slug = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in slug) or "actor_custom"

    orig_vp = str(obj.get("oasis_vpath") or "").strip()
    orig_disk = vfs_io.resolve_vfs(ctx, orig_vp) if orig_vp else None
    plugin_resolved = plugin_dir.resolve()
    in_writable_plugin = False
    if orig_disk is not None:
        try:
            in_writable_plugin = orig_disk.resolve().is_relative_to(plugin_resolved)
        except Exception:
            in_writable_plugin = False

    if orig_vp and in_writable_plugin:
        out_vp = orig_vp
    elif orig_vp and orig_vp.startswith("meshes/"):
        out_vp = orig_vp
    else:
        subdir = "head_mount" if slot == "head_mount" else "hair"
        out_vp = f"meshes/actors/humanoid/{subdir}/{slug}_{slot}.glb"

    out_disk = plugin_dir / Path(*out_vp.split("/"))
    attach_socket = str(obj.get("oasis_attach_socket") or _SLOT_DEFAULT_SOCKETS.get(slot, "head_mount"))
    physics_mode = str(obj.get("oasis_physics_mode") or ("hair_chain" if local_arm is not None else "none"))
    use_skin_pigment = bool(obj.get("oasis_use_skin_pigment", False))

    rig_ops.bake_and_export_socket_attachment(
        context,
        obj,
        local_arm,
        arm,
        skel_p,
        out_disk,
        attach_socket=attach_socket,
        physics_mode=physics_mode,
        use_skin_pigment=use_skin_pigment,
        female_weight=float(st.female),
    )
    obj["oasis_vpath"] = out_vp
    obj["oasis_attach_socket"] = attach_socket
    obj["oasis_physics_mode"] = physics_mode
    obj["oasis_use_skin_pigment"] = use_skin_pigment
    _record_attachment_snapshot(context, obj, skel_p, float(st.female))
    return {
        "plugin_id": pid,
        "slot": slot,
        "vpath": out_vp,
        "disk_path": str(out_disk),
        "attach_socket": attach_socket,
        "physics_mode": physics_mode,
        "exported_vpaths": [out_vp],
    }


def _body_mesh_vpath(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        return str(entry.get("path") or "").strip()
    return ""


def canonicalize_slot_name(slot: str) -> str:
    s = str(slot or "").strip()
    return _SLOT_CANONICAL_ALIAS.get(s, s)


def find_actor_slot_obj(slot: str) -> bpy.types.Object | None:
    targets = _SLOT_EQUIV_GROUPS.get(slot, (slot,))
    for t in targets:
        for obj in bpy.data.objects:
            if obj.type == "MESH" and obj.get("oasis_slot") == t and not obj.get("oasis_reference_body"):
                return obj
    return None


def _all_morphable_actor_meshes() -> list[bpy.types.Object]:
    return [
        o
        for o in bpy.data.objects
        if o.type == "MESH"
        and (
            o.get("oasis_slot")
            or o.get("oasis_equipped_outfit")
            or o.get("oasis_reference_body")
            or o.get("oasis_outfit_target")
        )
    ]


def populate_scene_sliders_from_bank(scene: bpy.types.Scene, bank: dict[str, Any]) -> None:
    st = scene.oasis_studio
    st.sliders.clear()
    s_groups = bank.get("slider_groups") or {}
    for tab_key in ("bodyslide", "face"):
        for grp in s_groups.get(tab_key) or []:
            gid = str(grp.get("id") or "custom")
            glabel = str(grp.get("label") or gid)
            for sl in grp.get("sliders") or []:
                # Skip core build sliders from the regional collection (they have dedicated top-level sliders)
                if tab_key == "bodyslide" and gid == "build":
                    continue
                item = st.sliders.add()
                item.slider_id = str(sl["id"])
                item.label = str(sl.get("label") or sl["id"])
                item.tab = tab_key
                item.group_id = gid
                item.group_label = glabel
                item.pos_target = str(sl.get("pos_target") or "")
                item.neg_target = str(sl.get("neg_target") or "")
                item.min_val = float(sl.get("min", -1.0 if item.neg_target else 0.0))
                item.max_val = float(sl.get("max", 1.0))
                item.value = float(sl.get("default", 0.0))


def apply_core_runtime_sliders(context: bpy.types.Context) -> None:
    """Drive live runtime shape keys with gender-conditioned macro blending & preview height."""
    st = context.scene.oasis_studio
    wf = max(0.0, min(1.0, float(st.female)))
    ws = max(0.0, min(1.0, float(st.slim)))
    wm = max(0.0, min(1.0, float(st.muscular)))
    wl = max(0.0, min(1.0, float(st.large)))
    for obj in _all_morphable_actor_meshes():
        kb = getattr(obj.data, "shape_keys", None)
        if not kb:
            continue
        if "female" in kb.key_blocks:
            kb.key_blocks["female"].value = wf
        for base_k, fem_k, val in (
            ("slim", "female_slim", ws),
            ("muscular", "female_muscular", wm),
            ("large", "female_large", wl),
        ):
            if fem_k in kb.key_blocks:
                if base_k in kb.key_blocks:
                    kb.key_blocks[base_k].value = (1.0 - wf) * val
                kb.key_blocks[fem_k].value = wf * val
            elif base_k in kb.key_blocks:
                kb.key_blocks[base_k].value = val

    arm = bpy.data.objects.get("OasisHumanoid")
    if arm is not None:
        skel_str = str(arm.get("oasis_skeleton_path") or "").strip()
        if skel_str:
            skel_p = Path(skel_str)
            if skel_p.is_file():
                changed_rig = rig_ops.sync_armature_rest_for_morphs(context, arm, skel_p, {"female": wf})
                if not changed_rig:
                    rig_ops.update_socket_attachment_mounts(context, arm, skel_p, wf)
        if st.active_tab in ("BODYSLIDE", "HEAD_PARTS"):
            s = max(0.5, min(1.5, float(st.actor_scale)))
            arm.scale = (s, s, s)
    context.view_layer.update()


def apply_morph_sliders_live(context: bpy.types.Context) -> dict[str, float]:
    """Evaluate all active BodySlide + Head/Face sliders onto body, head, and eyes non-destructively."""
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    bank = get_morph_bank(ctx)

    body_obj = find_actor_slot_obj("body")
    head_obj = find_actor_slot_obj("head")
    eyes_obj = find_actor_slot_obj("eyes")

    b_deltas = bank.get("body_deltas") or {}
    h_deltas = bank.get("head_deltas") or {}
    e_deltas = bank.get("eyes_deltas") or {}
    h_seam = bank.get("head_seam_indices") or []
    b_seam = bank.get("body_seam_indices") or []

    stats = {"body_max_mm": 0.0, "head_max_mm": 0.0, "eyes_max_mm": 0.0}

    for slot_name, obj, d_map, seam_idx in (
        ("body", body_obj, b_deltas, b_seam),
        ("head", head_obj, h_deltas, h_seam),
        ("eyes", eyes_obj, e_deltas, []),
    ):
        if obj is None:
            continue
        if obj.name not in _NEUTRAL_CACHE:
            init_non_destructive_slot_cache(ctx, obj, slot_name, st.sliders, bank)
        cache = _NEUTRAL_CACHE[obj.name]
        base = cache["basis"]
        sculpt = cache["sculpt_delta"]
        guard = cache.get("pivot_guard") if slot_name == "body" else None

        slider_bl = _eval_slider_delta_bl(len(base), st.sliders, d_map, seam_idx, guard)
        seam_falloff = cache.get("seam_falloff")
        if seam_falloff is None and seam_idx:
            seam_falloff = _compute_seam_ring_falloff(obj, seam_idx)
            cache["seam_falloff"] = seam_falloff
        if seam_falloff is not None and len(seam_falloff) == len(slider_bl):
            slider_bl = slider_bl * seam_falloff
        total_bl = slider_bl + sculpt
        if seam_idx:
            valid_seam = [i for i in seam_idx if 0 <= i < len(total_bl)]
            if valid_seam:
                total_bl[valid_seam] = 0.0

        new_basis = base + total_bl
        _write_mesh_basis_and_runtime_keys(obj, new_basis, cache["runtime_deltas"])
        stats[f"{slot_name}_max_mm"] = round(float(np.max(np.linalg.norm(total_bl, axis=1))) * 1000.0, 3)

    apply_core_runtime_sliders(context)
    return stats


def pin_neck_seam(
    context: bpy.types.Context,
    body_obj: bpy.types.Object | None = None,
    head_obj: bpy.types.Object | None = None,
) -> float:
    """Enforce exact 0.000000 m neck seam lock across Basis and all runtime shape keys on body & head."""
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    bank = get_morph_bank(ctx)
    contract = vfs_io.load_neck_seam_contract(ctx) or {}

    body_obj = body_obj or find_actor_slot_obj("body")
    head_obj = head_obj or find_actor_slot_obj("head")

    b_seam = contract.get("body_seam_glb_indices") or bank.get("body_seam_indices") or []
    h_seam = contract.get("head_seam_glb_indices") or bank.get("head_seam_indices") or []

    for slot_name, obj, seam_idx in (("body", body_obj, b_seam), ("head", head_obj, h_seam)):
        if obj is None or not seam_idx:
            continue
        if obj.name not in _NEUTRAL_CACHE:
            cache_neutral_geometry(obj, slot_name)
        cache = _NEUTRAL_CACHE[obj.name]
        cur_basis = _read_mesh_basis_coords(obj)
        valid_seam = [i for i in seam_idx if 0 <= i < len(cur_basis)]
        if valid_seam:
            # Restore exact neutral canonical seam coordinates on R0 & zero sculpt delta on seam (leaves R1..R3 feather intact)
            cur_basis[valid_seam] = cache["basis"][valid_seam]
            cache["sculpt_delta"][valid_seam] = 0.0
            _write_mesh_basis_and_runtime_keys(obj, cur_basis, cache["runtime_deltas"])

    # Measure maximum neck-seam gap between body and head seam rings across Basis + runtime keys
    max_gap = 0.0
    if body_obj is not None and head_obj is not None and b_seam and h_seam:
        b_valid = [i for i in b_seam if 0 <= i < len(body_obj.data.vertices)]
        h_valid = [i for i in h_seam if 0 <= i < len(head_obj.data.vertices)]
        if b_valid and h_valid:
            b_pts = _read_mesh_basis_coords(body_obj)[b_valid]
            h_pts = _read_mesh_basis_coords(head_obj)[h_valid]
            for hp in h_pts:
                d = float(np.min(np.linalg.norm(b_pts - hp[None, :], axis=1)))
                max_gap = max(max_gap, d)
            # Also verify across every shared runtime shape key
            b_kb = getattr(body_obj.data, "shape_keys", None)
            h_kb = getattr(head_obj.data, "shape_keys", None)
            if b_kb and h_kb:
                for kname in RUNTIME_MORPH_KEYS:
                    if kname in b_kb.key_blocks and kname in h_kb.key_blocks:
                        bp_k = np.array([b_kb.key_blocks[kname].data[i].co[:] for i in b_valid], dtype=np.float32)
                        hp_k = np.array([h_kb.key_blocks[kname].data[i].co[:] for i in h_valid], dtype=np.float32)
                        for hp in hp_k:
                            d = float(np.min(np.linalg.norm(bp_k - hp[None, :], axis=1)))
                            max_gap = max(max_gap, d)

    context.view_layer.update()
    return float(max_gap)


def toggle_sculpt_lock(context: bpy.types.Context, target_slot: str = "head") -> tuple[bool, float]:
    """Toggle Sculpt Mode with X-symmetry ON and automatic neck-seam pin restoration on exit."""
    st = context.scene.oasis_studio
    obj = find_actor_slot_obj(target_slot) or find_actor_slot_obj("body") or find_actor_slot_obj("head")
    if obj is None:
        raise RuntimeError(f"No '{target_slot}' mesh found in scene")

    if obj.name not in _NEUTRAL_CACHE:
        cache_neutral_geometry(obj, target_slot)

    if context.mode == "SCULPT" or st.sculpt_lock_active:
        rig_ops.ensure_object_mode(context, obj)
        # Record user freehand sculpt delta relative to pre-sculpt Basis snapshot across any sculpted objects
        for obj_name, snap in list(_SCULPT_SNAPSHOT.items()):
            s_obj = bpy.data.objects.get(obj_name)
            if s_obj is not None and obj_name in _NEUTRAL_CACHE:
                cur = _read_mesh_basis_coords(s_obj)
                if len(cur) == len(snap):
                    d_sc = cur - snap
                    fo = _NEUTRAL_CACHE[obj_name].get("seam_falloff")
                    if fo is not None and len(fo) == len(d_sc):
                        d_sc = d_sc * fo
                    _NEUTRAL_CACHE[obj_name]["sculpt_delta"] += d_sc
        _SCULPT_SNAPSHOT.clear()
        apply_morph_sliders_live(context)
        max_gap = pin_neck_seam(context)
        st.sculpt_lock_active = False
        return False, max_gap

    # Enter Sculpt Mode with X-symmetry
    rig_ops.ensure_object_mode(context, obj)
    rig_ops.deselect_all_objects(context)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    _SCULPT_SNAPSHOT[obj.name] = _read_mesh_basis_coords(obj).copy()
    try:
        rig_ops.safe_mode_set(context, "SCULPT", obj)
        if hasattr(obj, "use_mesh_mirror_x"):
            obj.use_mesh_mirror_x = True
        if hasattr(context.scene.tool_settings, "sculpt") and context.scene.tool_settings.sculpt:
            context.scene.tool_settings.sculpt.use_symmetry_x = True
    except Exception:
        # Headless contexts without a VIEW_3D area may skip mode switch; snapshot still protects seam
        pass
    st.sculpt_lock_active = True
    return True, 0.0


def swap_modular_part(context: bpy.types.Context, slot: str, vpath: str) -> bpy.types.Object | None:
    """Replace an actor modular part slot (head, eyes, hair, facial_hair, brows, head_mount, back, tail, pelvis)."""
    canon_slot = canonicalize_slot_name(slot)
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    skel_p = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")
    arm = bpy.data.objects.get("OasisHumanoid")
    if arm is None:
        if skel_p is None:
            raise FileNotFoundError("skeleton.glb not found in VFS")
        arm = rig_ops.build_armature_from_skeleton_glb(context, skel_p, context_mode="actor")

    # Remove previous object(s) (and any local sub-armatures) across canonical/legacy aliases of this slot
    while True:
        prev = find_actor_slot_obj(canon_slot)
        if prev is None:
            break
        _NEUTRAL_CACHE.pop(prev.name, None)
        local_arm_nm = str(prev.get("oasis_local_armature") or "")
        bpy.data.objects.remove(prev, do_unlink=True)
        if local_arm_nm and local_arm_nm in bpy.data.objects:
            bpy.data.objects.remove(bpy.data.objects[local_arm_nm], do_unlink=True)
    rig_ops.purge_orphan_datablocks()

    if not vpath or vpath == "__NONE__":
        return None

    disk = vfs_io.resolve_vfs(ctx, vpath)
    if disk is None or not disk.is_file():
        raise FileNotFoundError(f"Modular part '{vpath}' not found in VFS")

    att_meta = rig_ops.read_glb_attachment_meta(disk)
    default_sock = _SLOT_DEFAULT_SOCKETS.get(canon_slot)
    if (att_meta or default_sock) and skel_p is not None:
        imp = rig_ops.import_socket_attachment_to_rig(
            context,
            disk,
            arm,
            skel_p,
            female_weight=float(st.female),
            name_prefix=f"{canon_slot}_",
            default_socket=default_sock,
        )
        primary = imp.get("mesh")
    else:
        meshes = rig_ops.import_skinned_glb_to_rig(context, disk, arm, name_prefix=f"{canon_slot}_")
        primary = meshes[0] if meshes else None
    if primary is None:
        return None
    primary["oasis_slot"] = canon_slot
    primary["oasis_vpath"] = vpath
    if att_meta or default_sock:
        _record_attachment_snapshot(context, primary, skel_p, float(st.female))
    if canon_slot in ("body", "head", "eyes"):
        bank = get_morph_bank(ctx)
        init_non_destructive_slot_cache(ctx, primary, canon_slot, st.sliders, bank)
        apply_morph_sliders_live(context)
    else:
        apply_core_runtime_sliders(context)
    return primary


def load_actor_into_scene(
    context: bpy.types.Context,
    *,
    editor_id: str = "",
    actor_data: dict[str, Any] | None = None,
    starting_outfit_meshes: list[dict[str, str]] | None = None,
    preserve_saved_state: bool = False,
) -> dict[str, Any]:
    """Reset scene and assemble an Actor with OasisHumanoid, modular body_meshes, and morph bank sliders."""
    clear_session_caches()
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    data = dict(actor_data or {})

    # Clear existing scene objects cleanly without context poll errors
    rig_ops.ensure_object_mode(context)
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    rig_ops.purge_orphan_datablocks()

    skel_vp = str(data.get("skeleton_path") or "meshes/actors/humanoid/skeleton.glb")
    skel_disk = vfs_io.resolve_vfs(ctx, skel_vp)
    if skel_disk is None:
        layer_dbg = "; ".join(f"{pid}:{[str(d) for d in ds]}" for _, pid, ds in ctx.plugin_layers)
        st.status_msg = f"ERROR: Missing skeleton '{skel_vp}'"
        print(f"[Oasis Studio ERROR] Missing skeleton '{skel_vp}'. Layers: {layer_dbg}")
        raise FileNotFoundError(f"Actor skeleton '{skel_vp}' not found in VFS (layers: {layer_dbg})")
    arm = rig_ops.build_armature_from_skeleton_glb(context, skel_disk, context_mode="actor")

    body_meshes = dict(data.get("body_meshes") or {})
    if not body_meshes:
        body_meshes = {
            "body": "meshes/actors/humanoid/body_base.glb",
            "head": "meshes/actors/humanoid/heads/head_default.glb",
            "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
        }

    init_wf = float((data.get("body_morphs") or {}).get("female", 1.0 if data.get("sex") == "female" else 0.0))
    loaded_slots: dict[str, str] = {}
    loaded_objs: dict[str, bpy.types.Object] = {}
    missing_slots: list[str] = []
    for slot, raw_entry in body_meshes.items():
        vpath = _body_mesh_vpath(raw_entry)
        if not vpath:
            continue
        disk = vfs_io.resolve_vfs(ctx, str(vpath))
        if disk is None or not disk.is_file():
            missing_slots.append(f"{slot}={vpath}")
            continue
        att_meta = rig_ops.read_glb_attachment_meta(disk)
        canon_slot = canonicalize_slot_name(slot)
        default_sock = _SLOT_DEFAULT_SOCKETS.get(canon_slot)
        if att_meta or default_sock:
            imp = rig_ops.import_socket_attachment_to_rig(
                context,
                disk,
                arm,
                skel_disk,
                female_weight=init_wf,
                name_prefix=f"{canon_slot}_",
                default_socket=default_sock,
            )
            primary = imp.get("mesh")
        else:
            meshes = rig_ops.import_skinned_glb_to_rig(context, disk, arm, name_prefix=f"{canon_slot}_")
            primary = meshes[0] if meshes else None
        if primary is None:
            missing_slots.append(f"{slot}={vpath} (empty GLB)")
            continue
        primary["oasis_slot"] = canon_slot
        primary["oasis_vpath"] = str(vpath)
        if att_meta or default_sock:
            _record_attachment_snapshot(context, primary, skel_disk, init_wf)
        loaded_objs[canon_slot] = primary
        loaded_slots[canon_slot] = str(vpath)

    if missing_slots or not loaded_slots:
        layer_dbg = "; ".join(f"{pid}:{[str(d) for d in ds]}" for _, pid, ds in ctx.plugin_layers)
        msg = f"Missing actor meshes: {', '.join(missing_slots or ['no body_meshes'])}"
        st.status_msg = f"ERROR: {msg}"
        print(f"[Oasis Studio ERROR] {msg}. Layers: {layer_dbg}")
        raise FileNotFoundError(f"{msg} (layers: {layer_dbg})")

    for entry in starting_outfit_meshes or []:
        vp = str(entry.get("vpath") or "").strip()
        slot = str(entry.get("slot") or "outfit").strip() or "outfit"
        if not vp:
            continue
        disk = vfs_io.resolve_vfs(ctx, vp)
        if disk is None or not disk.is_file():
            continue
        meshes = rig_ops.import_skinned_glb_to_rig(context, disk, arm, name_prefix=f"outfit_{slot}_")
        if meshes:
            meshes[0]["oasis_equipped_outfit"] = slot
            meshes[0]["oasis_vpath"] = vp
            loaded_slots[f"outfit:{slot}"] = vp

    bank = get_morph_bank(ctx, force_reload=True)
    populate_scene_sliders_from_bank(context.scene, bank)
    if len(st.sliders) == 0 and any(k in loaded_slots for k in ("body", "head")):
        layer_dbg = "; ".join(f"{pid}:{[str(d) for d in ds]}" for _, pid, ds in ctx.plugin_layers)
        msg = "core_bodyslide morph bank failed to load (0 sliders)"
        st.status_msg = f"ERROR: {msg}"
        print(f"[Oasis Studio ERROR] {msg}. Layers: {layer_dbg}")
        raise FileNotFoundError(f"{msg} (layers: {layer_dbg})")

    from . import suppress_updates

    morphs = dict(data.get("body_morphs") or {})
    saved_body_sliders: dict[str, float] = {}
    for k, v in dict(data.get("studio_body_sliders") or {}).items():
        try:
            saved_body_sliders[str(k)] = max(-1.5, min(1.5, float(v)))
        except (TypeError, ValueError):
            pass
    saved_face_sliders: dict[str, float] = {}
    for k, v in dict(data.get("studio_face_sliders") or {}).items():
        try:
            saved_face_sliders[str(k)] = max(-1.5, min(1.5, float(v)))
        except (TypeError, ValueError):
            pass

    with suppress_updates():
        st.editor_id = editor_id or st.editor_id
        st.actor_editor_id = st.editor_id
        st.record_type = "Actor"
        st.female = float(morphs.get("female", 1.0 if data.get("sex") == "female" else 0.0))
        st.slim = float(morphs.get("slim", 0.0))
        st.muscular = float(morphs.get("muscular", 0.0))
        st.large = float(morphs.get("large", 0.0))
        default_h = 1.803 - 0.101 * max(0.0, min(1.0, float(st.female)))
        if data.get("scale") is not None and float(data.get("scale") or 0.0) > 0.0:
            raw_scale = float(data["scale"])
        elif data.get("height_m") is not None and float(data.get("height_m") or 0.0) > 0.4:
            raw_scale = float(data["height_m"]) / default_h
        else:
            raw_scale = 1.0
        st.actor_scale = max(0.5, min(1.5, raw_scale))
        st.sculpt_lock_active = False

        for item in st.sliders:
            src = saved_body_sliders if item.tab == "bodyslide" else saved_face_sliders if item.tab == "face" else {}
            if item.slider_id in src:
                item.value = float(src[item.slider_id])

        for slot_k in ("body", "head", "eyes"):
            obj = loaded_objs.get(slot_k)
            if obj is not None:
                init_non_destructive_slot_cache(ctx, obj, slot_k, st.sliders, bank)

        if not preserve_saved_state:
            saved_state = {
                "editor_id": st.editor_id,
                "skeleton_path": skel_vp,
                "sex": "female" if st.female >= 0.5 else "male",
                "scale": round(float(st.actor_scale), 3),
                "body_morphs": {k: float(v) for k, v in morphs.items()},
                "studio_body_sliders": dict(saved_body_sliders),
                "studio_face_sliders": dict(saved_face_sliders),
                "body_meshes": {k: v for k, v in loaded_slots.items() if not k.startswith("outfit:")},
                "starting_outfit_meshes": list(starting_outfit_meshes or []),
            }
            st.saved_actor_state_json = json.dumps(saved_state)

        slot_to_prop = {
            "head": "part_head",
            "eyes": "part_eyes",
            "hair": "part_hair",
            "facial_hair": "part_facial_hair",
            "brows": "part_brows",
            "eyebrows": "part_brows",
            "head_mount": "part_head_mount",
            "back": "part_back",
            "wings": "part_back",
            "tail": "part_tail",
            "pelvis": "part_pelvis",
            "pelvis_attachment": "part_pelvis",
            "genital": "part_pelvis",
        }
        for prop_nm in (
            "part_head",
            "part_eyes",
            "part_hair",
            "part_facial_hair",
            "part_brows",
            "part_head_mount",
            "part_back",
            "part_tail",
            "part_pelvis",
        ):
            try:
                setattr(st, prop_nm, "__NONE__")
            except (TypeError, ValueError):
                pass
        for slot_k, prop_nm in slot_to_prop.items():
            vp = loaded_slots.get(slot_k)
            if vp:
                try:
                    setattr(st, prop_nm, vp)
                except (TypeError, ValueError) as exc:
                    print(f"[Oasis Studio WARN] Failed to select {prop_nm}={vp!r}: {exc}")

    arm.data.pose_position = "REST"
    apply_morph_sliders_live(context)
    return {"armature": arm.name, "slots": loaded_slots, "slider_count": len(st.sliders)}


def reset_sliders(context: bpy.types.Context, *, tab: str | None = None, group_id: str | None = None) -> None:
    """Zero sliders non-destructively (never destroys sculpted mesh deltas or modular part picks)."""
    from . import suppress_updates

    st = context.scene.oasis_studio
    with suppress_updates():
        for item in st.sliders:
            if tab and item.tab != tab:
                continue
            if group_id and item.group_id != group_id:
                continue
            item.value = 0.0
        if (tab is None or tab == "bodyslide") and group_id is None:
            st.slim = 0.0
            st.muscular = 0.0
            st.large = 0.0
            st.actor_scale = 1.0
    apply_morph_sliders_live(context)


def export_actor_custom_meshes(
    context: bpy.types.Context,
    *,
    scope: str = "all",
    target_editor_id: str | None = None,
) -> dict[str, Any]:
    """Validate neck seam (0.0000m) and export tab-scoped Actor meshes preserving runtime shape keys.

    scope:
      - 'body': exports/syncs ONLY body + core body_morphs/scale (leaves head/eyes/parts untouched).
      - 'head_parts': exports/syncs ONLY head/eyes/modular parts with welded collar seam (leaves body/morphs untouched).
      - 'all': exports/syncs both.
    """
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    pid, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
    arm = bpy.data.objects.get("OasisHumanoid")
    skel_p = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")
    if arm is None or skel_p is None:
        raise RuntimeError("OasisHumanoid armature or skeleton.glb missing")

    rig_ops.ensure_object_mode(context, arm)
    if context.mode == "SCULPT" or st.sculpt_lock_active:
        toggle_sculpt_lock(context)
    max_gap = pin_neck_seam(context)
    if max_gap >= 1e-4:
        raise RuntimeError(f"Neck seam gap check failed: {max_gap:.6f} m (must be < 0.0001 m)")

    saved_state: dict[str, Any] = {}
    if getattr(st, "saved_actor_state_json", "").strip():
        try:
            saved_state = json.loads(st.saved_actor_state_json)
        except Exception:
            saved_state = {}

    # Seed from authoritative saved body_meshes so untouched slots (e.g. pelvis_attachment, wings) are never lost
    updated_body_meshes: dict[str, str] = dict(saved_state.get("body_meshes") or {})
    live_slots: dict[str, bpy.types.Object] = {}
    for obj in bpy.data.objects:
        if obj.type == "MESH" and obj.get("oasis_slot") and not obj.get("oasis_reference_body"):
            s = str(obj["oasis_slot"])
            live_slots[s] = obj
            if s not in updated_body_meshes and obj.get("oasis_vpath"):
                updated_body_meshes[s] = str(obj["oasis_vpath"])

    export_slots = (
        ("body",)
        if scope == "body"
        else ("head", "eyes")
        if scope == "head_parts"
        else ("body", "head", "eyes")
    )

    prev_scale = arm.scale.copy()
    arm.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()

    eff_id = (target_editor_id or getattr(st, "actor_editor_id", "") or (st.editor_id if st.record_type == "Actor" else "")).strip()
    slug = (eff_id.split(":", 1)[-1] if eff_id else "actor_custom").strip()
    slug = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in slug) or "actor_custom"

    exported_vpaths: list[str] = []
    exported_disk_by_slot: dict[str, Path] = {}
    slot_subdir = {
        "body": "meshes/actors/humanoid/bodies",
        "head": "meshes/actors/humanoid/heads",
        "eyes": "meshes/actors/humanoid/eyes",
    }

    try:
        for slot in export_slots:
            obj = live_slots.get(slot)
            if obj is None:
                continue
            orig_vp = str(updated_body_meshes.get(slot) or obj.get("oasis_vpath") or "")
            updated_body_meshes[slot] = orig_vp
            cache = _NEUTRAL_CACHE.get(obj.name)
            cur_basis = _read_mesh_basis_coords(obj)
            changed = cache is None or float(np.max(np.abs(cur_basis - cache["basis"]))) > 1e-5
            if changed:
                out_vp = f"{slot_subdir[slot]}/{slug}_{slot}.glb"
                out_disk = plugin_dir / Path(*out_vp.split("/"))
                rig_ops.export_mesh_object_to_glb(
                    context, obj, arm, out_disk, skel_p, export_morph=True
                )
                updated_body_meshes[slot] = out_vp
                obj["oasis_vpath"] = out_vp
                exported_vpaths.append(out_vp)
                exported_disk_by_slot[slot] = out_disk
            elif cache and cache.get("is_core_topology") and cache.get("core_vpath"):
                # Sliders and freehand sculpt both at 0.0 -> point cleanly back to pristine core base
                core_vp = str(cache["core_vpath"])
                updated_body_meshes[slot] = core_vp
                obj["oasis_vpath"] = core_vp

        if scope in ("body", "all"):
            for ps in ("back", "tail", "pelvis"):
                if ps in live_slots and live_slots[ps].get("oasis_vpath"):
                    updated_body_meshes[ps] = str(live_slots[ps]["oasis_vpath"])
                elif ps in updated_body_meshes and ps not in live_slots:
                    updated_body_meshes.pop(ps, None)
            updated_body_meshes.pop("wings", None)
            updated_body_meshes.pop("pelvis_attachment", None)
            updated_body_meshes.pop("genital", None)

        if scope in ("head_parts", "all"):
            for ps in ("hair", "head_mount"):
                if ps in live_slots and _is_attachment_dirty(context, live_slots[ps], skel_p, float(st.female)):
                    att_res = export_active_head_attachment(context, target_slot=ps, target_editor_id=eff_id)
                    if att_res.get("vpath"):
                        updated_body_meshes[ps] = str(att_res["vpath"])
                        exported_vpaths.extend(att_res.get("exported_vpaths") or [])
            for ps in ("hair", "facial_hair", "brows", "ears", "head_mount"):
                if ps in live_slots and live_slots[ps].get("oasis_vpath"):
                    updated_body_meshes[ps] = str(live_slots[ps]["oasis_vpath"])
                elif ps in updated_body_meshes and ps not in live_slots:
                    updated_body_meshes.pop(ps, None)

        # Weld collar seam Basis & morph normal deltas identically between exported head/body and VFS counterpart
        if "body" in exported_disk_by_slot or "head" in exported_disk_by_slot:
            contract = vfs_io.load_neck_seam_contract(ctx) or {}
            bank = get_morph_bank(ctx)
            b_seam = contract.get("body_seam_glb_indices") or bank.get("body_seam_indices") or None
            h_seam = contract.get("head_seam_glb_indices") or bank.get("head_seam_indices") or None
            body_disk = exported_disk_by_slot.get("body") or (
                vfs_io.resolve_vfs(ctx, updated_body_meshes.get("body", ""))
                if updated_body_meshes.get("body")
                else None
            )
            head_disk = exported_disk_by_slot.get("head") or (
                vfs_io.resolve_vfs(ctx, updated_body_meshes.get("head", ""))
                if updated_body_meshes.get("head")
                else None
            )
            if body_disk is not None and head_disk is not None and body_disk.is_file() and head_disk.is_file():
                glb_io.weld_seam_normals_between_glbs(
                    body_disk,
                    head_disk,
                    body_seam_indices=b_seam,
                    head_seam_indices=h_seam,
                    write_body="body" in exported_disk_by_slot,
                    write_head="head" in exported_disk_by_slot,
                )
                glb_io.weld_seam_weights_between_glbs(
                    body_disk,
                    head_disk,
                    body_seam_indices=b_seam,
                    head_seam_indices=h_seam,
                    write_body="body" in exported_disk_by_slot,
                    write_head="head" in exported_disk_by_slot,
                )
    finally:
        arm.scale = prev_scale
        context.view_layer.update()

    body_recipe: dict[str, float] = {
        sl.slider_id: round(float(sl.value), 4)
        for sl in st.sliders
        if sl.tab == "bodyslide" and abs(float(sl.value)) > 1e-4
    }
    face_recipe: dict[str, float] = {
        sl.slider_id: round(float(sl.value), 4)
        for sl in st.sliders
        if sl.tab == "face" and abs(float(sl.value)) > 1e-4
    }

    clean_morphs: dict[str, float] = {}
    for k, v in (
        ("female", float(st.female)),
        ("slim", float(st.slim)),
        ("muscular", float(st.muscular)),
        ("large", float(st.large)),
    ):
        if v > 0.001:
            clean_morphs[k] = round(v, 3)

    s = round(max(0.5, min(1.5, float(st.actor_scale))), 3)
    base_h = 1.803 - 0.101 * max(0.0, min(1.0, float(st.female)))

    if scope == "head_parts":
        saved_state["body_meshes"] = dict(updated_body_meshes)
        saved_state["studio_face_sliders"] = dict(face_recipe)
        st.saved_actor_state_json = json.dumps(saved_state)
        data_patch: dict[str, Any] = {
            "body_meshes": updated_body_meshes,
            "studio_face_sliders": face_recipe,
        }
    elif scope == "body":
        saved_state["body_meshes"] = dict(updated_body_meshes)
        saved_state["body_morphs"] = dict(clean_morphs)
        saved_state["studio_body_sliders"] = dict(body_recipe)
        saved_state["scale"] = s
        saved_state["sex"] = "female" if st.female >= 0.5 else "male"
        st.saved_actor_state_json = json.dumps(saved_state)
        data_patch = {
            "sex": saved_state["sex"],
            "scale": s,
            "height_m": round(base_h * s, 3),
            "body_morphs": clean_morphs,
            "studio_body_sliders": body_recipe,
            "body_meshes": updated_body_meshes,
        }
    else:
        saved_state["body_meshes"] = dict(updated_body_meshes)
        saved_state["body_morphs"] = dict(clean_morphs)
        saved_state["studio_body_sliders"] = dict(body_recipe)
        saved_state["studio_face_sliders"] = dict(face_recipe)
        saved_state["scale"] = s
        saved_state["sex"] = "female" if st.female >= 0.5 else "male"
        st.saved_actor_state_json = json.dumps(saved_state)
        data_patch = {
            "sex": saved_state["sex"],
            "scale": s,
            "height_m": round(base_h * s, 3),
            "body_morphs": clean_morphs,
            "studio_body_sliders": body_recipe,
            "studio_face_sliders": face_recipe,
            "body_meshes": updated_body_meshes,
        }

    return {
        "plugin_id": pid,
        "scope": scope,
        "max_seam_gap_m": round(max_gap, 6),
        "exported_vpaths": exported_vpaths,
        "data_patch": data_patch,
    }
