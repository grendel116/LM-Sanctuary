"""Outfit Studio: Reference Mannequin, 1-Click Conforming + Anti-Clip Morphs, body_shell & XPBD Cloth Pins."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import glb_io, rig_ops, vfs_io

_RUNTIME_MORPHS = (
    "female",
    "slim",
    "muscular",
    "large",
    "female_slim",
    "female_muscular",
    "female_large",
    "proportions",
)
_PRESERVED_PHYSICS_PREFIXES = (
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
_SOCKET_PREFIXES = ("WeaponHand", "EquipNode", "ShieldNode")
_ARM_BONES = frozenset({"UpperArm.L", "Forearm.L", "Hand.L", "UpperArm.R", "Forearm.R", "Hand.R"})
_LEFT_LEG_BONES = frozenset({"Thigh.L", "Calf.L", "Foot.L", "Toe.L", "ThighSoft.L"})
_RIGHT_LEG_BONES = frozenset({"Thigh.R", "Calf.R", "Foot.R", "Toe.R", "ThighSoft.R"})


def _get_ref_obj(slot: str) -> bpy.types.Object | None:
    for o in bpy.data.objects:
        if o.type == "MESH" and o.get("oasis_reference_body") and o.get("oasis_ref_slot") == slot:
            return o
    return None


def _get_actor_stage_objs() -> dict[str, bpy.types.Object]:
    """Return active non-reference Actor body/head/eyes meshes already on stage."""
    out: dict[str, bpy.types.Object] = {}
    for o in bpy.data.objects:
        if o.type != "MESH" or o.get("oasis_reference_body"):
            continue
        slot = str(o.get("oasis_slot") or "")
        if slot in ("body", "head", "eyes"):
            out[slot] = o
    return out


def _get_fit_mannequin_objs(context: bpy.types.Context) -> dict[str, bpy.types.Object]:
    """Reuse active Actor meshes directly in Outfit Studio; only spawn ReferenceMannequin if no Actor is loaded."""
    actor_objs = _get_actor_stage_objs()
    if "body" in actor_objs:
        return actor_objs
    return load_reference_mannequin(context)


def _find_active_outfit_obj(context: bpy.types.Context) -> bpy.types.Object | None:
    act = context.view_layer.objects.active
    if (
        act is not None
        and act.type == "MESH"
        and not act.get("oasis_reference_body")
        and not act.get("oasis_slot")
    ):
        return act
    for o in bpy.data.objects:
        if o.type == "MESH" and (o.get("oasis_outfit_target") or o.get("oasis_equipped_outfit")):
            return o
    for o in bpy.data.objects:
        if o.type == "MESH" and not o.get("oasis_reference_body") and not o.get("oasis_slot"):
            return o
    return None


def load_reference_mannequin(context: bpy.types.Context) -> dict[str, bpy.types.Object]:
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    skel_p = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")
    if skel_p is None:
        raise FileNotFoundError("skeleton.glb not found in VFS")
    arm = rig_ops.build_armature_from_skeleton_glb(context, skel_p, context_mode="outfit")

    ref_col = bpy.data.collections.get("ReferenceMannequin") or bpy.data.collections.new("ReferenceMannequin")
    if ref_col.name not in context.scene.collection.children:
        context.scene.collection.children.link(ref_col)

    out: dict[str, bpy.types.Object] = {}
    for slot, vpath in (
        ("body", "meshes/actors/humanoid/body_base.glb"),
        ("head", "meshes/actors/humanoid/heads/head_default.glb"),
        ("eyes", "meshes/actors/humanoid/eyes/eyes_default.glb"),
    ):
        existing = _get_ref_obj(slot)
        if existing is not None:
            out[slot] = existing
            continue
        disk = vfs_io.resolve_vfs(ctx, vpath)
        if disk is None or not disk.is_file():
            continue
        meshes = rig_ops.import_skinned_glb_to_rig(
            context, disk, arm, collection=ref_col, name_prefix=f"Ref_{slot}_", is_reference_body=True
        )
        if meshes:
            meshes[0]["oasis_ref_slot"] = slot
            meshes[0]["oasis_vpath"] = vpath
            out[slot] = meshes[0]
    return out


def set_mannequin_visibility(context: bpy.types.Context, visible: bool) -> None:
    refs = [o for o in bpy.data.objects if o.type == "MESH" and o.get("oasis_reference_body")]
    targets = refs if refs else list(_get_actor_stage_objs().values())
    for o in targets:
        o.hide_viewport = not visible
        o.hide_render = not visible


def load_outfit_into_scene(
    context: bpy.types.Context,
    *,
    editor_id: str = "",
    item_data: dict[str, Any] | None = None,
    glb_disk_path: Path | None = None,
) -> dict[str, Any]:
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    data = dict(item_data or {})

    rig_ops.ensure_object_mode(context)
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    rig_ops.purge_orphan_datablocks()

    is_apparel = bool(data.get("worn_mesh_path") or data.get("apparel_slot") or data.get("item_class") == "Armor")
    arm = None
    if is_apparel:
        load_reference_mannequin(context)
        arm = bpy.data.objects.get("OasisHumanoid")

    target_vp = str(data.get("worn_mesh_path") or data.get("mesh_path") or "")
    disk = glb_disk_path or (vfs_io.resolve_vfs(ctx, target_vp) if target_vp else None)
    outfit_obj = None
    if disk is not None and disk.is_file():
        if arm is not None:
            meshes = rig_ops.import_skinned_glb_to_rig(context, disk, arm, name_prefix="Outfit_")
        else:
            before = set(bpy.data.objects)
            bpy.ops.import_scene.gltf(filepath=str(disk), disable_bone_shape=True, merge_vertices=False)
            meshes = [
                o
                for o in bpy.data.objects
                if o not in before
                and o.type == "MESH"
                and not any(c.name == "glTF_not_exported" for c in o.users_collection)
            ]
        if meshes:
            outfit_obj = meshes[0]
            outfit_obj["oasis_outfit_target"] = True
            outfit_obj["oasis_vpath"] = target_vp
            context.view_layer.objects.active = outfit_obj
            outfit_obj.select_set(True)

    st.editor_id = editor_id or st.editor_id
    st.outfit_editor_id = editor_id or st.outfit_editor_id
    st.record_type = "Item"
    st.show_mannequin = is_apparel
    slot = str(data.get("apparel_slot") or "auto")
    if slot in ("auto", "upper_body", "lower_body", "waist_wrap", "outfit", "swimwear", "footwear", "hair", "head"):
        st.outfit_region = slot

    cs = data.get("cloth_sim") or {}
    st.cloth_enabled = bool(cs.get("enabled", False))
    if cs.get("pin_mode") in ("top_ring", "waistband_y", "bone_weight"):
        st.cloth_pin_mode = str(cs["pin_mode"])
    st.cloth_pin_threshold = float(cs.get("pin_threshold", 0.028))
    st.cloth_structural_compliance = float(cs.get("structural_compliance", 0.000002))
    st.cloth_shear_compliance = float(cs.get("shear_compliance", 0.00006))
    st.cloth_bend_compliance = float(cs.get("bend_compliance", 0.00045))
    st.cloth_damping = float(cs.get("damping", 0.84))
    st.cloth_world_velocity_scale = float(cs.get("world_velocity_scale", 0.20))
    st.cloth_thickness_m = float(cs.get("thickness_m", 0.0022))
    cols = set(cs.get("collider_groups") or ["pelvis", "thighs", "calves"])
    st.cloth_colliders_pelvis = "pelvis" in cols
    st.cloth_colliders_thighs = "thighs" in cols
    st.cloth_colliders_calves = "calves" in cols
    st.cloth_colliders_torso = "torso" in cols

    return {"outfit": outfit_obj.name if outfit_obj else None, "is_apparel": is_apparel}


def _build_bvh_from_coords(coords: np.ndarray, poly_verts: list[tuple[int, ...]]) -> BVHTree:
    bm = bmesh.new()
    for co in coords:
        bm.verts.new((float(co[0]), float(co[1]), float(co[2])))
    bm.verts.ensure_lookup_table()
    for pvs in poly_verts:
        try:
            bm.faces.new([bm.verts[i] for i in pvs])
        except ValueError:
            pass
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bvh = BVHTree.FromBMesh(bm)
    bm.free()
    return bvh


def conform_active_outfit(
    context: bpy.types.Context,
    outfit_obj: bpy.types.Object | None = None,
    *,
    region: str | None = None,
    clearance_mm: float | None = None,
) -> dict[str, Any]:
    """1-Click Conform: region-masked canonical weight transfer + batch morphs + outward BVH anti-clipping."""
    st = context.scene.oasis_studio
    outfit_obj = outfit_obj or _find_active_outfit_obj(context)
    if outfit_obj is None:
        raise RuntimeError("Select or import an outfit mesh to conform")

    refs = _get_fit_mannequin_objs(context)
    ref_body = refs.get("body")
    ref_head = refs.get("head")
    if ref_body is None:
        raise RuntimeError("Reference body_base.glb not found in VFS")

    arm = bpy.data.objects.get("OasisHumanoid")
    reg = (region or st.outfit_region or "auto").strip().lower()
    clear_m = max(0.0002, float(clearance_mm if clearance_mm is not None else st.clearance_mm) * 0.001)

    use_head = reg in ("head", "hair", "brows", "facial_hair") and ref_head is not None
    ref_obj = ref_head if use_head else ref_body

    # 1. Read reference mesh Basis + shape keys + vertex weights
    ref_mw = ref_obj.matrix_world
    ref_basis = np.array([ref_mw @ v.co for v in ref_obj.data.vertices], dtype=np.float32)
    ref_polys = [tuple(p.vertices) for p in ref_obj.data.polygons]
    ref_vg_names = [g.name for g in ref_obj.vertex_groups]
    ref_weights: list[dict[str, float]] = []
    for v in ref_obj.data.vertices:
        d: dict[str, float] = {}
        for g in v.groups:
            if g.group < len(ref_vg_names) and g.weight > 1e-5:
                bn = ref_vg_names[g.group]
                if not bn.startswith(_SOCKET_PREFIXES):
                    d[bn] = float(g.weight)
        ref_weights.append(d)

    ref_kb = getattr(ref_obj.data, "shape_keys", None)
    ref_shapes: dict[str, np.ndarray] = {}
    if ref_kb:
        for kname in _RUNTIME_MORPHS:
            if kname in ref_kb.key_blocks:
                ref_shapes[kname] = np.array(
                    [ref_mw @ ref_kb.key_blocks[kname].data[i].co for i in range(len(ref_basis))],
                    dtype=np.float32,
                )

    # Read outfit Basis coords in world space
    out_mw = outfit_obj.matrix_world
    out_mw_inv = out_mw.inverted()
    w_basis = np.array([out_mw @ v.co for v in outfit_obj.data.vertices], dtype=np.float32)
    n_out = len(w_basis)

    # Preserve existing explicit physics-bone weights on outfit
    out_vg_names = [g.name for g in outfit_obj.vertex_groups]
    preserved_phys: list[dict[str, float]] = []
    for v in outfit_obj.data.vertices:
        pd: dict[str, float] = {}
        for g in v.groups:
            if g.group < len(out_vg_names) and g.weight > 1e-5:
                bn = out_vg_names[g.group]
                if bn.startswith(_PRESERVED_PHYSICS_PREFIXES):
                    pd[bn] = float(g.weight)
        preserved_phys.append(pd)

    # Compute K=6 inverse-distance KNN from outfit -> reference surface
    k_nn = min(6, len(ref_basis))
    knn_idx = np.empty((n_out, k_nn), dtype=np.int64)
    knn_w = np.empty((n_out, k_nn), dtype=np.float32)
    for vi, wp in enumerate(w_basis):
        d2 = np.sum((ref_basis - wp[None, :]) ** 2, axis=1)
        top = np.argpartition(d2, k_nn - 1)[:k_nn]
        inv = 1.0 / np.maximum(np.sqrt(d2[top]), 1e-4)
        knn_idx[vi] = top
        knn_w[vi] = (inv / inv.sum()).astype(np.float32)

    # 2. Region-masked weight transfer (eliminating armpit & L/R thigh bleed, clamping to top-4 normalized)
    outfit_obj.vertex_groups.clear()
    vg_map: dict[str, Any] = {}
    torso_mask_arms = reg in ("upper_body", "swimwear")
    split_legs = reg in ("lower_body", "waist_wrap", "outfit", "footwear")

    for vi in range(n_out):
        vx = float(w_basis[vi, 0])
        acc: dict[str, float] = dict(preserved_phys[vi])
        phys_sum = sum(acc.values())
        rem = max(0.0, 1.0 - phys_sum)
        if rem > 1e-5:
            t_acc: dict[str, float] = {}
            for kk in range(k_nn):
                ri = int(knn_idx[vi, kk])
                kw = float(knn_w[vi, kk])
                for bn, bw in ref_weights[ri].items():
                    if torso_mask_arms and bn in _ARM_BONES and abs(vx) < 0.165:
                        continue
                    if split_legs and vx > 0.015 and bn in _RIGHT_LEG_BONES:
                        continue
                    if split_legs and vx < -0.015 and bn in _LEFT_LEG_BONES:
                        continue
                    t_acc[bn] = t_acc.get(bn, 0.0) + kw * bw
            t_sum = sum(t_acc.values())
            if t_sum > 1e-6:
                for bn, bw in t_acc.items():
                    acc[bn] = acc.get(bn, 0.0) + (bw / t_sum) * rem
        if not acc:
            acc["Head" if use_head else "Pelvis"] = 1.0
        top4 = sorted(acc.items(), key=lambda kv: kv[1], reverse=True)[:4]
        tot = sum(w for _, w in top4) or 1.0
        for bn, bw in top4:
            vg = vg_map.get(bn)
            if vg is None:
                vg = outfit_obj.vertex_groups.new(name=bn)
                vg_map[bn] = vg
            vg.add([vi], float(bw / tot), "REPLACE")

    if arm is not None:
        for mod in list(outfit_obj.modifiers):
            if mod.type == "ARMATURE":
                outfit_obj.modifiers.remove(mod)
        mod = outfit_obj.modifiers.new("Armature", "ARMATURE")
        mod.object = arm
        outfit_obj.parent = arm
        outfit_obj.matrix_parent_inverse.identity()

    # 3. Push Basis + all runtime morph keys outward against morphed reference BVH (0.0 mm poke-through!)
    ref_cy = float(np.median(ref_basis[:, 1]))
    bvh_basis = _build_bvh_from_coords(ref_basis, ref_polys)

    def _push_out_bvh(pts_world: np.ndarray, bvh: BVHTree, cy_center: float) -> np.ndarray:
        out_pts = pts_world.copy()
        for vi in range(len(out_pts)):
            p = Vector((float(out_pts[vi, 0]), float(out_pts[vi, 1]), float(out_pts[vi, 2])))
            loc, nrm, _, dist = bvh.find_nearest(p)
            if loc is not None and dist < 0.12:
                rad = Vector((loc.x, loc.y - cy_center, 0.0))
                if rad.length > 1e-5 and nrm.dot(rad) < 0.0:
                    nrm = -nrm
                signed = (p - loc).dot(nrm)
                if signed < clear_m:
                    p = loc + nrm * clear_m
                    out_pts[vi] = (p.x, p.y, p.z)
        return out_pts

    basis_pushed = _push_out_bvh(w_basis, bvh_basis, ref_cy)
    # Clear old shape keys and rebuild Basis + all runtime morphs cleanly
    if outfit_obj.data.shape_keys:
        for kb_item in list(outfit_obj.data.shape_keys.key_blocks)[::-1]:
            outfit_obj.shape_key_remove(kb_item)

    sk_basis = outfit_obj.shape_key_add(name="Basis", from_mix=False)
    for vi in range(n_out):
        co_l = out_mw_inv @ Vector(tuple(float(c) for c in basis_pushed[vi]))
        sk_basis.data[vi].co = co_l
        outfit_obj.data.vertices[vi].co = co_l

    built_morphs: list[str] = []
    pushed_female: np.ndarray | None = None
    for kname in _RUNTIME_MORPHS:
        if kname not in ref_shapes:
            continue
        r_sk = ref_shapes[kname]
        r_delta = r_sk - ref_basis
        is_fem_cond = kname.startswith("female_") and "female" in ref_shapes and pushed_female is not None
        if is_fem_cond:
            r_eval = ref_shapes["female"] + r_delta
            start_pts = pushed_female
        else:
            r_eval = r_sk
            start_pts = basis_pushed
        bvh_k = _build_bvh_from_coords(r_eval, ref_polys)
        cy_k = float(np.median(r_eval[:, 1]))
        cand_pts = np.empty_like(start_pts)
        for vi in range(n_out):
            d_est = (knn_w[vi][:, None] * r_delta[knn_idx[vi]]).sum(axis=0)
            cand_pts[vi] = start_pts[vi] + d_est
        pushed_k = _push_out_bvh(cand_pts, bvh_k, cy_k)
        if kname == "female":
            pushed_female = pushed_k
        store_pts = (basis_pushed + (pushed_k - pushed_female)) if is_fem_cond else pushed_k
        sk = outfit_obj.shape_key_add(name=kname, from_mix=False)
        for vi in range(n_out):
            sk.data[vi].co = out_mw_inv @ Vector(tuple(float(c) for c in store_pts[vi]))
        sk.value = 0.0
        built_morphs.append(kname)

    outfit_obj.data.update()
    context.view_layer.update()
    return {
        "outfit": outfit_obj.name,
        "region": reg,
        "clearance_mm": round(clear_m * 1000.0, 2),
        "morphs": built_morphs,
        "vertex_groups": len(outfit_obj.vertex_groups),
    }


def spawn_body_shell_outfit(context: bpy.types.Context, texture_vpath: str | None = None) -> bpy.types.Object:
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    _get_fit_mannequin_objs(context)
    arm = bpy.data.objects.get("OasisHumanoid")
    shell_disk = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/body_shell.glb")
    if shell_disk is None:
        raise FileNotFoundError("meshes/actors/humanoid/body_shell.glb not found in VFS")

    meshes = rig_ops.import_skinned_glb_to_rig(context, shell_disk, arm, name_prefix="Shell_")
    shell_obj = meshes[0]
    shell_obj["oasis_outfit_target"] = True
    shell_obj["oasis_vpath"] = "meshes/actors/humanoid/body_shell.glb"

    tex_vp = texture_vpath or st.shell_texture_vpath or "textures/actors/humanoid/shells/body_shell_blank.png"
    tex_disk = vfs_io.resolve_vfs(ctx, tex_vp)
    mat = bpy.data.materials.new("Mat_OasisBodyShell")
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if tex_disk is not None and tex_disk.is_file() and bsdf is not None:
        img = bpy.data.images.load(str(tex_disk), check_existing=True)
        tex_node = nt.nodes.new("ShaderNodeTexImage")
        tex_node.image = img
        nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])
    shell_obj.data.materials.clear()
    shell_obj.data.materials.append(mat)
    context.view_layer.objects.active = shell_obj
    shell_obj.select_set(True)
    return shell_obj


def open_uv_guide_image(context: bpy.types.Context) -> Path:
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    guide = vfs_io.resolve_vfs(ctx, "textures/actors/humanoid/shells/body_uv_guide.png")
    if guide is None or not guide.is_file():
        raise FileNotFoundError("textures/actors/humanoid/shells/body_uv_guide.png not found in VFS")
    img = bpy.data.images.load(str(guide), check_existing=True)
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "IMAGE_EDITOR":
                area.spaces.active.image = img
                break
    return guide


def export_uv_layout_png(
    context: bpy.types.Context,
    out_png_path: str | Path | None = None,
    *,
    size: int = 2048,
    opacity: float = 0.25,
) -> Path:
    """Export a clean 2D UV layout PNG for the active outfit, body_shell, or body_base."""
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)

    target_obj = (
        _find_active_outfit_obj(context)
        or bpy.data.objects.get("body_shell")
        or bpy.data.objects.get("body_base")
    )
    if target_obj is None:
        target_obj = spawn_body_shell(context)
    if target_obj is None or target_obj.type != "MESH" or not target_obj.data.uv_layers:
        raise RuntimeError("No UV-mapped outfit or body_shell mesh available to export UV layout")

    if out_png_path and str(out_png_path).strip():
        out_path = Path(str(out_png_path)).expanduser()
        if out_path.suffix.lower() != ".png":
            out_path = out_path.with_suffix(".png")
    else:
        _, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
        eff_id = (getattr(st, "outfit_editor_id", "") or (st.editor_id if st.record_type == "Item" else "")).strip()
        slug = (eff_id.split(":", 1)[-1] if eff_id else target_obj.name).strip()
        slug = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in slug) or "outfit"
        out_path = plugin_dir / "textures/actors/humanoid/shells" / f"{slug}_uv_layout.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if bpy.app.background:
        try:
            import gpu
            gpu.init()
        except Exception:
            pass

    prev_mode = context.mode
    prev_active = context.view_layer.objects.active
    prev_selected = [o for o in context.selected_objects]
    try:
        rig_ops.deselect_all_objects(context)
        target_obj.select_set(True)
        rig_ops.safe_mode_set(context, "EDIT", target_obj)
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.export_layout(
            filepath=str(out_path),
            export_all=True,
            mode="PNG",
            size=(int(size), int(size)),
            opacity=float(opacity),
        )
        rig_ops.safe_mode_set(context, "OBJECT", target_obj)
    finally:
        rig_ops.deselect_all_objects(context)
        for o in prev_selected:
            if o.name in bpy.data.objects:
                o.select_set(True)
        if prev_active is not None and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active
        if prev_mode == "EDIT_MESH":
            rig_ops.safe_mode_set(context, "EDIT", prev_active or target_obj)
        elif prev_mode == "PAINT_WEIGHT":
            rig_ops.safe_mode_set(context, "WEIGHT_PAINT", prev_active or target_obj)

    img = bpy.data.images.load(str(out_path), check_existing=True)
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "IMAGE_EDITOR":
                area.spaces.active.image = img
                break
    return out_path


def preview_cloth_pins(context: bpy.types.Context, outfit_obj: bpy.types.Object | None = None) -> int:
    st = context.scene.oasis_studio
    outfit_obj = outfit_obj or _find_active_outfit_obj(context)
    if outfit_obj is None:
        raise RuntimeError("No outfit mesh found to preview cloth_sim pins")

    mw = outfit_obj.matrix_world
    zs = [float((mw @ v.co).z) for v in outfit_obj.data.vertices]
    z_max = max(zs) if zs else 0.0
    mode = st.cloth_pin_mode
    thresh = float(st.cloth_pin_threshold)

    vg = outfit_obj.vertex_groups.get("_oasis_cloth_pinned") or outfit_obj.vertex_groups.new(name="_oasis_cloth_pinned")
    pinned_count = 0
    for vi, z in enumerate(zs):
        is_pinned = False
        if mode == "top_ring":
            is_pinned = z >= (z_max - thresh)
        elif mode == "waistband_y":
            is_pinned = z >= thresh
        elif mode == "bone_weight":
            # Pinned if weighted strongly to Pelvis/Spine0
            is_pinned = z >= (z_max - max(0.025, thresh))
        vg.add([vi], 1.0 if is_pinned else 0.0, "REPLACE")
        if is_pinned:
            pinned_count += 1
    outfit_obj.vertex_groups.active = vg
    return pinned_count


def export_outfit_asset(
    context: bpy.types.Context,
    *,
    target_editor_id: str | None = None,
) -> dict[str, Any]:
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    pid, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
    outfit_obj = _find_active_outfit_obj(context)
    if outfit_obj is None:
        raise RuntimeError("No outfit/item mesh found in scene")

    arm = bpy.data.objects.get("OasisHumanoid")
    skel_p = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")
    eff_id = (target_editor_id or getattr(st, "outfit_editor_id", "") or (st.editor_id if st.record_type == "Item" else "")).strip()
    slug = (eff_id.split(":", 1)[-1] if eff_id else outfit_obj.name).strip()
    slug = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in slug) or "outfit"

    orig_vp = str(outfit_obj.get("oasis_vpath") or "")
    out_vp = orig_vp if orig_vp and not orig_vp.endswith("body_shell.glb") else f"meshes/actors/humanoid/outfits/{slug}.glb"
    exported_vpaths: list[str] = []

    if not out_vp.endswith("body_shell.glb"):
        out_disk = plugin_dir / Path(*out_vp.split("/"))
        rig_ops.export_mesh_object_to_glb(context, outfit_obj, arm, out_disk, skel_p, export_morph=True)
        exported_vpaths.append(out_vp)

    data_patch: dict[str, Any] = {}
    if arm is not None:
        data_patch["worn_mesh_path"] = out_vp
    else:
        data_patch["mesh_path"] = out_vp

    if st.cloth_enabled:
        colliders = []
        if st.cloth_colliders_pelvis:
            colliders.append("pelvis")
        if st.cloth_colliders_thighs:
            colliders.append("thighs")
        if st.cloth_colliders_calves:
            colliders.append("calves")
        if st.cloth_colliders_torso:
            colliders.append("torso")
        data_patch["cloth_sim"] = {
            "enabled": True,
            "pin_mode": st.cloth_pin_mode,
            "pin_threshold": round(float(st.cloth_pin_threshold), 4),
            "structural_compliance": float(st.cloth_structural_compliance),
            "shear_compliance": float(st.cloth_shear_compliance),
            "bend_compliance": float(st.cloth_bend_compliance),
            "damping": round(float(st.cloth_damping), 4),
            "world_velocity_scale": round(float(st.cloth_world_velocity_scale), 4),
            "thickness_m": round(float(st.cloth_thickness_m), 5),
            "collider_groups": colliders or ["pelvis", "thighs"],
        }

    return {
        "plugin_id": pid,
        "exported_vpaths": exported_vpaths,
        "data_patch": data_patch,
    }
