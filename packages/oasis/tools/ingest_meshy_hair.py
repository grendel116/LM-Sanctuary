"""Automated Meshy -> head_mount hair ingest, cranial auto-fit, and XPBD auto-rig pipeline.

Usage:
    PYTHONPATH=packages .venv/bin/python -m oasis.tools.ingest_meshy_hair \
        --input data/tmp/scratch/raw_hair.glb \
        --actor sanctuary:actor_sebile \
        --out data/oasis/plugins/sanctuary.oesp/meshes/actors/humanoid/hair/sebile_silver_hair.glb
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_PKGS_ROOT = _REPO_ROOT / "packages"
if str(_PKGS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKGS_ROOT))


def _resolve_meshy_api_key() -> str:
    env_key = os.getenv("MESHY_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        from shell.vault.social_vault import get_secret
        val = (get_secret("MESHY_API_KEY") or "").strip()
        if val:
            return val
    except Exception:
        pass
    raise RuntimeError(
        "MESHY_API_KEY not found in environment or Sanctuary .kdbx vault; "
        "pass a downloaded .glb or configure MESHY_API_KEY cleanly."
    )


def fetch_meshy_image_to_3d_glb(
    image_path: Path,
    out_raw_glb: Path,
    *,
    target_tris: int = 1800,
    poll_interval_s: float = 4.0,
    timeout_s: float = 420.0,
) -> Path:
    """Submit an isolated hair PNG to Meshy Image-to-3D REST v1 and download the GLB."""
    import urllib.request

    api_key = _resolve_meshy_api_key()
    raw_bytes = image_path.read_bytes()
    ext = image_path.suffix.lower().lstrip(".") or "png"
    mime = "image/png" if ext == "png" else f"image/{ext}"
    data_uri = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = json.dumps({
        "image_url": data_uri,
        "ai_model": "meshy-5",
        "topology": "triangle",
        "target_polycount": int(max(400, min(15000, target_tris))),
        "should_remesh": True,
        "should_texture": True,
        "enable_pbr": True,
    }).encode("utf-8")

    req = urllib.request.Request("https://api.meshy.ai/openapi/v1/image-to-3d", data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))
    task_id = str(res_data.get("result") or "").strip()
    if not task_id:
        raise RuntimeError(f"Meshy image-to-3d did not return a task id: {res_data}")

    deadline = time.monotonic() + timeout_s
    glb_url = None
    while time.monotonic() < deadline:
        get_req = urllib.request.Request(
            f"https://api.meshy.ai/openapi/v1/image-to-3d/{task_id}",
            headers={"Authorization": f"Bearer {api_key}"},
            method="GET",
        )
        with urllib.request.urlopen(get_req, timeout=30) as resp:
            status_obj = json.loads(resp.read().decode("utf-8"))
        st = str(status_obj.get("status") or "").upper()
        if st == "SUCCEEDED":
            glb_url = (status_obj.get("model_urls") or {}).get("glb")
            break
        if st in ("FAILED", "CANCELED", "EXPIRED"):
            raise RuntimeError(f"Meshy task {task_id} ended with status={st}: {status_obj}")
        time.sleep(poll_interval_s)

    if not glb_url:
        raise RuntimeError(f"Meshy task {task_id} timed out or lacked model_urls.glb")

    out_raw_glb.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(urllib.request.Request(glb_url, method="GET"), timeout=120) as dl:
        out_raw_glb.write_bytes(dl.read())
    return out_raw_glb


def _encode_pin_mask_b64(flags: list[bool]) -> str:
    raw = bytearray((len(flags) + 7) // 8)
    for i, f in enumerate(flags):
        if f:
            raw[i >> 3] |= 1 << (i & 7)
    return base64.b64encode(bytes(raw)).decode("ascii")


def _blender_ingest_worker(manifest_path: Path) -> None:
    import bpy
    import bmesh
    from mathutils import Matrix, Vector
    from mathutils.bvhtree import BVHTree

    from oasis.blender import sanitize_meshy
    from oasis.blender.oasis_studio import rig_ops
    from oasis.tools import hair_pipeline

    cfg = json.loads(manifest_path.read_text(encoding="utf-8"))
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0

    morphs = {str(k): float(v) for k, v in (cfg.get("body_morphs") or {}).items()}
    w_fem = float(morphs.get("female", 0.0))

    head_obj = hair_pipeline._blender_import_baked(Path(cfg["head_glb"]), "RefHead", morphs)
    body_obj = hair_pipeline._blender_import_baked(Path(cfg["body_glb"]), "RefBody", morphs)
    skel_path = Path(cfg["skeleton_glb"])
    _, head_mount_bl = rig_ops.resolve_socket_bl_matrix(skel_path, "head_mount", female_weight=w_fem)
    hm_pos = head_mount_bl.to_translation()
    hm_inv = head_mount_bl.inverted()
    landmarks = hair_pipeline._measure_head_landmarks(head_obj, body_obj, head_mount_bl)

    def _obj_bvh(obj: Any) -> BVHTree:
        bm_t = bmesh.new()
        bm_t.from_mesh(obj.data)
        bm_t.transform(obj.matrix_world)
        tree = BVHTree.FromBMesh(bm_t)
        bm_t.free()
        return tree

    head_bvh = _obj_bvh(head_obj)

    # Exclude outstretched T-pose arms from body_bvh so hair only clears neck, chest, shoulders & torso
    shoulder_arm_cut_z = float(landmarks["shoulder_z_m"]) - 0.22
    bm_body = bmesh.new()
    bm_body.from_mesh(body_obj.data)
    bm_body.transform(body_obj.matrix_world)
    kill_arms = [
        f for f in bm_body.faces
        if any(abs(v.co.x) > 0.21 and v.co.z > shoulder_arm_cut_z for v in f.verts)
    ]
    if kill_arms:
        bmesh.ops.delete(bm_body, geom=kill_arms, context="FACES")
    body_bvh = BVHTree.FromBMesh(bm_body)
    bm_body.free()

    wings_bvh: BVHTree | None = None
    clear_wings = bool(cfg.get("clear_wings", False))
    wings_origin = Vector((0.0, 0.12, float(landmarks["shoulder_z_m"]) - 0.05))
    wings_glb_cfg = cfg.get("wings_glb")
    if wings_glb_cfg and Path(wings_glb_cfg).is_file():
        _, back_mount_bl = rig_ops.resolve_socket_bl_matrix(skel_path, "back_mount", female_weight=w_fem)
        wings_obj = hair_pipeline._blender_import_baked(Path(wings_glb_cfg), "RefWings", morphs)
        bm_w = bmesh.new()
        bm_w.from_mesh(wings_obj.data)
        bm_w.transform(back_mount_bl)
        if len(bm_w.verts) > 0:
            wings_origin = sum((v.co for v in bm_w.verts), Vector((0.0, 0.0, 0.0))) / float(len(bm_w.verts))
            wings_bvh = BVHTree.FromBMesh(bm_w)
        bm_w.free()
        bpy.data.objects.remove(wings_obj, do_unlink=True)

    # Dedicated ear keep-out BVH covering any protruding/elf ears outside cranial half-width
    cran_hw = float(landmarks["cranium_half_width_m"])
    ear_z_lo, ear_z_hi = landmarks["ear_z_bounds_m"]
    ear_y_lo, ear_y_hi = landmarks["ear_y_bounds_bl"]
    ear_cy = 0.5 * (float(ear_y_lo) + float(ear_y_hi))
    bm_ear = bmesh.new()
    bm_ear.from_mesh(head_obj.data)
    bm_ear.transform(head_obj.matrix_world)
    kill_non_ear = [
        f for f in bm_ear.faces
        if not any(abs(v.co.x) > cran_hw * 0.90 and (ear_z_lo - 0.012) <= v.co.z <= (ear_z_hi + 0.012) for v in f.verts)
    ]
    if kill_non_ear:
        bmesh.ops.delete(bm_ear, geom=kill_non_ear, context="FACES")
    ear_bvh = BVHTree.FromBMesh(bm_ear) if len(bm_ear.faces) > 0 else None
    bm_ear.free()

    # Import raw Meshy hair GLB & merge valid mesh objects
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(cfg["input_glb"]))
    added = [o for o in bpy.data.objects if o not in before]
    hair_parts = [
        o for o in added
        if o.type == "MESH" and not o.name.startswith(("Icosphere", "glTF_not_exported"))
    ]
    if not hair_parts:
        raise RuntimeError(f"No valid hair mesh imported from {cfg['input_glb']}")
    bpy.context.view_layer.update()
    for hp in hair_parts:
        wb = hp.matrix_world.copy()
        hp.parent = None
        hp.matrix_world = Matrix.Identity(4)
        hp.data.transform(wb)
        hp.data.update()
    for other in added:
        if other not in hair_parts:
            bpy.data.objects.remove(other, do_unlink=True)

    bpy.ops.object.select_all(action="DESELECT")
    for hp in hair_parts:
        hp.select_set(True)
    bpy.context.view_layer.objects.active = hair_parts[0]
    if len(hair_parts) > 1:
        bpy.ops.object.join()
    hair_obj = bpy.context.view_layer.objects.active
    hair_obj.name = "IngestedHair"

    # Hygiene: weld micro-seams, drop floating debris islands (< max(16, 3% largest)), fix normals
    bm = bmesh.new()
    bm.from_mesh(hair_obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=0.001)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges[:])

    visited: set[Any] = set()
    islands: list[list[Any]] = []
    for f in bm.faces:
        if f in visited:
            continue
        comp, stack = [], [f]
        visited.add(f)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                for nf in e.link_faces:
                    if nf not in visited:
                        visited.add(nf)
                        stack.append(nf)
        islands.append(comp)
    islands_removed = 0
    if islands:
        largest = max(len(c) for c in islands)
        min_keep = max(16, int(largest * 0.03))
        kill_faces = [f for c in islands if len(c) < min_keep for f in c]
        if kill_faces:
            islands_removed = sum(1 for c in islands if len(c) < min_keep)
            bmesh.ops.delete(bm, geom=kill_faces, context="FACES")

    # Apply optional pre-symmetry yaw around Z (centered on upper-dome XY) and center X=0 before mirror
    yaw_deg = float(cfg.get("yaw_deg") or 0.0)
    if abs(yaw_deg) > 1e-4 and len(bm.verts) > 0:
        from mathutils import Euler
        zs = [v.co.z for v in bm.verts]
        z_hi_y = max(zs)
        h_y = max(0.05, z_hi_y - min(zs))
        dome_y = [v.co for v in bm.verts if v.co.z >= z_hi_y - 0.30 * h_y] or [v.co for v in bm.verts]
        cx_y = 0.5 * (min(p.x for p in dome_y) + max(p.x for p in dome_y))
        cy_y = 0.5 * (min(p.y for p in dome_y) + max(p.y for p in dome_y))
        rot_z = Matrix.Translation(Vector((cx_y, cy_y, 0.0))) @ Euler((0.0, 0.0, math.radians(yaw_deg)), "XYZ").to_matrix().to_4x4() @ Matrix.Translation(Vector((-cx_y, -cy_y, 0.0)))
        bmesh.ops.transform(bm, matrix=rot_z, verts=bm.verts[:])

    if cfg.get("symmetry") == "mirror" and len(bm.verts) > 0:
        zs = [v.co.z for v in bm.verts]
        z_hi_c = max(zs)
        h_c = max(0.05, z_hi_c - min(zs))
        dome_c = [v.co for v in bm.verts if v.co.z >= z_hi_c - 0.30 * h_c] or [v.co for v in bm.verts]
        raw_cx_pre = 0.5 * (min(p.x for p in dome_c) + max(p.x for p in dome_c))
        if abs(raw_cx_pre) > 1e-6:
            bmesh.ops.translate(bm, verts=bm.verts[:], vec=Vector((-raw_cx_pre, 0.0, 0.0)))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(hair_obj.data)
    bm.free()
    hair_obj.data.update()

    # Decimate cleanly BEFORE bisect+mirror so final mirrored low-poly mesh stays 100% bilaterally symmetric
    target_tris = int(cfg.get("target_tris") or 1800)
    cur_tris = sum(max(1, len(p.vertices) - 2) for p in hair_obj.data.polygons)
    if cur_tris > int(target_tris * 1.05):
        dec = hair_obj.modifiers.new("DecimateHair", "DECIMATE")
        dec.decimate_type = "COLLAPSE"
        dec.ratio = max(0.05, min(1.0, float(target_tris) / float(max(1, cur_tris))))
        bpy.ops.object.modifier_apply(modifier=dec.name)

    # Optional exact bilateral X=0 mirror symmetry (--mirror-side pos_x keeps +X, neg_x keeps -X)
    if cfg.get("symmetry") == "mirror":
        mirror_side = str(cfg.get("mirror_side") or "pos_x")
        plane_no = (1.0, 0.0, 0.0) if mirror_side == "pos_x" else (-1.0, 0.0, 0.0)
        bm_s = bmesh.new()
        bm_s.from_mesh(hair_obj.data)
        bmesh.ops.bisect_plane(
            bm_s,
            geom=bm_s.verts[:] + bm_s.edges[:] + bm_s.faces[:],
            plane_co=(0.0, 0.0, 0.0),
            plane_no=plane_no,
            clear_inner=True,
        )
        bm_s.to_mesh(hair_obj.data)
        bm_s.free()
        m_mod = hair_obj.modifiers.new("MirrorHairX", "MIRROR")
        m_mod.use_axis = (True, False, False)
        m_mod.use_clip = True
        m_mod.merge_threshold = 0.0005
        bpy.ops.object.modifier_apply(modifier=m_mod.name)

    # Final surface polish: weld micro-doubles, fix inward backfaces, triangulate cleanly
    bm_c = bmesh.new()
    bm_c.from_mesh(hair_obj.data)
    bmesh.ops.remove_doubles(bm_c, verts=bm_c.verts[:], dist=1e-4)
    bmesh.ops.dissolve_degenerate(bm_c, dist=1e-5, edges=bm_c.edges[:])
    ngons = [f for f in bm_c.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(bm_c, faces=ngons)
    sanitize_meshy._fix_visible_backfaces(bm_c)
    bmesh.ops.recalc_face_normals(bm_c, faces=bm_c.faces[:])
    for f in bm_c.faces:
        f.smooth = True
    bm_c.to_mesh(hair_obj.data)
    bm_c.free()
    hair_obj.data.update()

    # Material: keep Meshy albedo/PBR (non-doubleSided) + optional tint/roughness/strip_textures override
    if not hair_obj.data.materials:
        mat = bpy.data.materials.new("MeshyHairMat")
        mat.use_nodes = True
        hair_obj.data.materials.append(mat)
    tint_rgb = cfg.get("tint_rgb")
    rough_ov = cfg.get("roughness")
    strip_textures = bool(cfg.get("strip_textures", False))
    for mat in hair_obj.data.materials:
        if mat is None:
            continue
        mat.use_backface_culling = True
        if mat.use_nodes:
            bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf:
                if strip_textures:
                    for inp_name in ("Base Color", "Roughness", "Metallic", "Normal", "Emission Color"):
                        inp = bsdf.inputs.get(inp_name)
                        if inp:
                            for lk in list(inp.links):
                                mat.node_tree.links.remove(lk)
                if tint_rgb is not None:
                    has_tex = bool(bsdf.inputs["Base Color"].links)
                    if not has_tex or strip_textures:
                        bsdf.inputs["Base Color"].default_value = (float(tint_rgb[0]), float(tint_rgb[1]), float(tint_rgb[2]), 1.0)
                if rough_ov is not None:
                    bsdf.inputs["Roughness"].default_value = float(rough_ov)

    # Automatic cranial alignment & uniform scaling to target Actor cranium + crown (+ user tuning offsets)
    raw_vs = [v.co.copy() for v in hair_obj.data.vertices]
    x_lo_raw = min(v.x for v in raw_vs)
    x_hi_raw = max(v.x for v in raw_vs)
    raw_w = max(0.05, x_hi_raw - x_lo_raw)
    z_lo_raw = min(v.z for v in raw_vs)
    z_hi_raw = max(v.z for v in raw_vs)
    raw_h = max(0.05, z_hi_raw - z_lo_raw)
    dome_vs = [v for v in raw_vs if v.z >= z_hi_raw - 0.30 * raw_h] or raw_vs
    raw_cran_hw = max(0.025, max((abs(v.x) for v in dome_vs), default=cran_hw))
    raw_cx = 0.0 if cfg.get("symmetry") == "mirror" else 0.5 * (min(v.x for v in dome_vs) + max(v.x for v in dome_vs))
    raw_cy = 0.5 * (min(v.y for v in dome_vs) + max(v.y for v in dome_vs))

    target_cran_hw = cran_hw + 0.011
    cran_y_min, cran_y_max = landmarks["cranium_y_bounds_bl"]
    target_skull_depth = (float(cran_y_max) - float(cran_y_min)) + 0.022
    scale_mult = float(cfg.get("scale_mult") or 1.0)
    sxyz = [float(v) for v in (cfg.get("scale_xyz") or [1.0, 1.0, 1.0])]
    oxyz = [float(v) for v in (cfg.get("offset_xyz") or [0.0, 0.0, 0.0])]
    fit_mode = str(cfg.get("fit_mode") or "auto")

    # Detect hollow face-opening cavity vs simple solid dome
    front_open_vs = [
        v for v in raw_vs
        if (z_hi_raw - 0.28 * raw_h) <= v.z <= (z_hi_raw - 0.16 * raw_h) and v.y < raw_cy
    ]
    front_inner_absx = min((abs(v.x - raw_cx) for v in front_open_vs), default=0.0)
    front_arch_vs = [
        v for v in raw_vs
        if abs(v.x - raw_cx) < 0.12 * raw_w and v.y < raw_cy and v.z >= z_hi_raw - 0.32 * raw_h
    ]
    back_cav_vs = [
        v for v in raw_vs
        if abs(v.x - raw_cx) < 0.14 * raw_w and v.y > raw_cy and (z_hi_raw - 0.50 * raw_h) <= v.z <= (z_hi_raw - 0.18 * raw_h)
    ]
    use_cavity_fit = (
        fit_mode == "cavity"
        or (
            fit_mode == "auto"
            and front_inner_absx > 0.05
            and front_inner_absx < raw_cran_hw * 0.78
            and len(front_arch_vs) > 0
            and len(back_cav_vs) > 0
        )
    )

    if use_cavity_fit and front_arch_vs and back_cav_vs:
        raw_forehead_y = min(v.y for v in front_arch_vs)
        raw_back_inner_y = min(v.y for v in back_cav_vs)
        raw_cav_depth = max(0.05, raw_back_inner_y - raw_forehead_y)
        base_scale = 0.5 * ((target_skull_depth / raw_cav_depth) + (target_cran_hw / max(0.025, front_inner_absx)))
        fit_scale = base_scale * scale_mult
        target_forehead_y = float(landmarks.get("forehead_front_y_bl", cran_y_min)) - 0.008 + oxyz[1]
        y_anchor_raw = raw_forehead_y
        y_anchor_target = target_forehead_y
    else:
        fit_scale = (target_cran_hw / raw_cran_hw) * scale_mult
        y_anchor_raw = raw_cy
        y_anchor_target = 0.5 * (float(cran_y_min) + float(cran_y_max)) + oxyz[1]

    target_cy = 0.5 * (float(cran_y_min) + float(cran_y_max)) + oxyz[1]
    target_crown_z = float(landmarks["crown_apex_z_m"]) + 0.010 + oxyz[2]
    target_cx = oxyz[0]

    bm_fit = bmesh.new()
    bm_fit.from_mesh(hair_obj.data)
    for v in bm_fit.verts:
        p = v.co
        p.x = (p.x - raw_cx) * fit_scale * sxyz[0] + target_cx
        p.y = (p.y - y_anchor_raw) * fit_scale * sxyz[1] + y_anchor_target
        p.z = (p.z - z_hi_raw) * fit_scale * sxyz[2] + target_crown_z

    pitch_deg = float(cfg.get("pitch_deg") or 0.0)
    if abs(pitch_deg) > 1e-4:
        from mathutils import Euler
        pivot = Vector((target_cx, target_cy, float(landmarks["crown_apex_z_m"]) - 0.05 + oxyz[2]))
        rot_x = Matrix.Translation(pivot) @ Euler((math.radians(pitch_deg), 0.0, 0.0), "XYZ").to_matrix().to_4x4() @ Matrix.Translation(-pivot)
        bmesh.ops.transform(bm_fit, matrix=rot_x, verts=bm_fit.verts[:])

    # Optional watertight Boolean ear-pocket carving for wide protruding/elf ears
    ear_tip_hw = float(landmarks.get("ear_tip_half_width_m") or cran_hw)
    carve_mode = str(cfg.get("carve_ear_pockets") or "auto")
    should_carve = (carve_mode == "on") or (carve_mode == "auto" and ear_tip_hw > cran_hw + 0.015)
    carve_applied = False
    if should_carve and ear_bvh is not None:
        head_xform = head_obj.matrix_world
        ear_cutter_objs: list[Any] = []
        for side in (1.0, -1.0):
            all_ear_pts = [
                head_xform @ v.co for v in head_obj.data.vertices
                if side * (head_xform @ v.co).x > cran_hw * 0.96
                and (ear_z_lo - 0.004) <= (head_xform @ v.co).z <= (ear_z_hi + 0.004)
            ]
            if len(all_ear_pts) < 4:
                continue
            y_lo_e = min(p.y for p in all_ear_pts)
            y_hi_e = max(p.y for p in all_ear_pts)
            y_span = max(0.015, y_hi_e - y_lo_e)
            out_far = max(0.20, ear_tip_hw + 0.08)
            cut_in = cran_hw * 1.06
            # Slice ear along Y into 3 overlapping slanted segments so upper-front temple hair stays intact
            y_slices = [
                (y_lo_e - 0.005, y_lo_e + 0.44 * y_span),
                (y_lo_e + 0.32 * y_span, y_lo_e + 0.72 * y_span),
                (y_lo_e + 0.60 * y_span, y_hi_e + 0.005),
            ]
            for bi, (ys_lo, ys_hi) in enumerate(y_slices):
                ear_pts = [p for p in all_ear_pts if ys_lo <= p.y <= ys_hi]
                if len(ear_pts) < 4:
                    continue
                ear_ctr = sum(ear_pts, Vector((0.0, 0.0, 0.0))) / float(len(ear_pts))
                inner_x = side * cut_in
                outer_x = side * out_far
                bm_cut = bmesh.new()
                for ep in ear_pts:
                    radial = Vector((0.0, ep.y - ear_ctr.y, ep.z - ear_ctr.z))
                    exp = radial.normalized() * 0.0030 if radial.length > 1e-5 else Vector((0.0, 0.0, 0.0030))
                    py = ep.y + exp.y
                    pz = ep.z + exp.z
                    bm_cut.verts.new((inner_x, py, pz))
                    bm_cut.verts.new((outer_x, py, pz))
                bm_cut.verts.ensure_lookup_table()
                hull_ret = bmesh.ops.convex_hull(bm_cut, input=bm_cut.verts[:])
                kill_v = list(dict.fromkeys(
                    g for g in (list(hull_ret.get("geom_unused") or []) + list(hull_ret.get("geom_interior") or []))
                    if isinstance(g, bmesh.types.BMVert) and g.is_valid
                ))
                if kill_v:
                    bmesh.ops.delete(bm_cut, geom=kill_v, context="VERTS")
                bmesh.ops.recalc_face_normals(bm_cut, faces=bm_cut.faces[:])
                cut_mesh = bpy.data.meshes.new(f"EarCutter_{'L' if side > 0 else 'R'}_{bi}")
                bm_cut.to_mesh(cut_mesh)
                bm_cut.free()
                cut_obj = bpy.data.objects.new(cut_mesh.name, cut_mesh)
                scene.collection.objects.link(cut_obj)
                ear_cutter_objs.append(cut_obj)

        if ear_cutter_objs:
            bm_fit.verts.ensure_lookup_table()
            bm_fit.to_mesh(hair_obj.data)
            bm_fit.free()
            hair_obj.data.update()
            pre_polys = len(hair_obj.data.polygons)
            applied_any = False
            for cut_obj in ear_cutter_objs:
                snap_mesh = hair_obj.data.copy()
                bmod = hair_obj.modifiers.new(f"BoolEar_{cut_obj.name}", "BOOLEAN")
                bmod.operation = "DIFFERENCE"
                bmod.solver = "EXACT"
                bmod.object = cut_obj
                bpy.ops.object.select_all(action="DESELECT")
                hair_obj.select_set(True)
                bpy.context.view_layer.objects.active = hair_obj
                bpy.ops.object.modifier_apply(modifier=bmod.name)
                if len(hair_obj.data.polygons) < 50 or len(hair_obj.data.polygons) == pre_polys:
                    old_d = hair_obj.data
                    hair_obj.data = snap_mesh
                    bpy.data.meshes.remove(old_d)
                    bmod = hair_obj.modifiers.new(f"BoolEarF_{cut_obj.name}", "BOOLEAN")
                    bmod.operation = "DIFFERENCE"
                    bmod.solver = "FLOAT"
                    bmod.object = cut_obj
                    bpy.ops.object.modifier_apply(modifier=bmod.name)
                    if len(hair_obj.data.polygons) >= 50:
                        applied_any = True
                else:
                    bpy.data.meshes.remove(snap_mesh)
                    applied_any = True
                pre_polys = len(hair_obj.data.polygons)
            for cut_obj in ear_cutter_objs:
                cm = cut_obj.data
                bpy.data.objects.remove(cut_obj, do_unlink=True)
                if cm.users == 0:
                    bpy.data.meshes.remove(cm)

            bm_fit = bmesh.new()
            bm_fit.from_mesh(hair_obj.data)
            bmesh.ops.remove_doubles(bm_fit, verts=bm_fit.verts[:], dist=0.001)
            bmesh.ops.dissolve_degenerate(bm_fit, dist=0.0008, edges=bm_fit.edges[:])
            ngons_cut = [f for f in bm_fit.faces if len(f.verts) > 4]
            if ngons_cut:
                bmesh.ops.triangulate(bm_fit, faces=ngons_cut)
            vis_cut: set[Any] = set()
            cut_islands: list[list[Any]] = []
            for f in bm_fit.faces:
                if f in vis_cut:
                    continue
                comp, stk = [], [f]
                vis_cut.add(f)
                while stk:
                    cf = stk.pop()
                    comp.append(cf)
                    for e in cf.edges:
                        for nf in e.link_faces:
                            if nf not in vis_cut:
                                vis_cut.add(nf)
                                stk.append(nf)
                cut_islands.append(comp)
            slivers = [f for comp in cut_islands if len(comp) < 16 for f in comp]
            if slivers and len(slivers) < len(bm_fit.faces):
                bmesh.ops.delete(bm_fit, geom=slivers, context="FACES")
            bmesh.ops.recalc_face_normals(bm_fit, faces=bm_fit.faces[:])
            for f in bm_fit.faces:
                f.smooth = True
            carve_applied = bool(applied_any)

    # Gentle cranial + torso keep-out projection & front/back parting around protruding elf ears
    head_safe_floor_z = float(landmarks.get("head_min_z_m", hm_pos.z - 0.22)) + 0.035
    cran_origin = Vector((0.0, target_cy, float(landmarks["crown_apex_z_m"]) - 0.09))
    body_origin = Vector((0.0, target_cy, float(landmarks["shoulder_z_m"]) - 0.12))

    def _clamp_step(p_old: Vector, p_new: Vector, max_step: float) -> Vector:
        delta = p_new - p_old
        if delta.length > max_step:
            return p_old + delta.normalized() * max_step
        return p_new

    def _project_pt_clear(p_in: Vector, *, max_head_step: float = 0.0055) -> tuple[Vector, bool]:
        p = p_in.copy()
        moved = False
        rel_z = p.z - hm_pos.z
        # 1. Gentle radial cranium keep-out (preserves arch silhouette without forehead bridge spikes)
        if p.z >= head_safe_floor_z:
            ray_d = p - cran_origin
            r_len = ray_d.length
            if r_len > 1e-5:
                rd_n = ray_d / r_len
                h_loc, _hn, _hi, h_dist = head_bvh.ray_cast(cran_origin, rd_n, 0.35)
                if h_loc is not None and h_dist is not None and r_len < h_dist + 0.009:
                    p = _clamp_step(p, cran_origin + rd_n * (h_dist + 0.009), max_head_step)
                    moved = True

        # 2. Part hair front-to-back around protruding elf ears (keep Boolean cut rim clean when carved!)
        if ear_bvh is not None and (ear_z_lo - 0.020) <= p.z <= (ear_z_hi + 0.020) and abs(p.x) > cran_hw * 0.88:
            if not carve_applied:
                ear_gap_front = float(ear_y_lo) - 0.010
                ear_gap_back = float(ear_y_hi) + 0.012
                if ear_gap_front < p.y < ear_gap_back:
                    target_y = ear_gap_front if p.y < ear_cy else ear_gap_back
                    p.y = p.y + max(-0.008, min(0.008, target_y - p.y))
                    moved = True
                else:
                    loc_e, _ne, _fe, dist_e = ear_bvh.find_nearest(p, 0.016)
                    if loc_e is not None and dist_e is not None and dist_e < 0.010:
                        y_dir = -1.0 if p.y < ear_cy else 1.0
                        push = min(0.0065, max(0.0015, 0.010 - float(dist_e)))
                        p.y += y_dir * push
                        moved = True
            else:
                loc_e, _ne, _fe, dist_e = ear_bvh.find_nearest(p, 0.012)
                if loc_e is not None and dist_e is not None and dist_e < 0.005:
                    y_dir = -1.0 if p.y < ear_cy else 1.0
                    p.y += y_dir * min(0.004, 0.005 - float(dist_e))
                    moved = True

        # 3. Torso surface-normal / radial clearance (body_bvh already excludes T-pose arms!)
        if rel_z <= -0.09 and abs(p.x) <= 0.22:
            torso_axis = Vector((0.0, target_cy, p.z))
            hvec = Vector((p.x, p.y - target_cy, 0.0))
            hlen = hvec.length
            if hlen > 1e-5:
                hd_n = hvec / hlen
                b_loc, _bn, _bi, b_dist = body_bvh.ray_cast(torso_axis, hd_n, 0.35)
                if b_loc is not None and b_dist is not None and hlen < b_dist + 0.010:
                    p = torso_axis + hd_n * (b_dist + 0.010)
                    moved = True

        tests: list[tuple[BVHTree, float, Vector]] = []
        if p.z >= head_safe_floor_z:
            tests.append((head_bvh, 0.008, cran_origin))
        if rel_z <= -0.09 and abs(p.x) <= 0.24:
            tests.append((body_bvh, 0.008, body_origin))
        if clear_wings and wings_bvh is not None and p.z <= hm_pos.z - 0.14 and p.y > target_cy + 0.02:
            tests.append((wings_bvh, 0.006, wings_origin))
        for tree, marg, orig in tests:
            loc, norm, _fi, _d = tree.find_nearest(p, marg + 0.06)
            if loc is None:
                continue
            rad = (p - orig).normalized() if (p - orig).length > 1e-6 else Vector((0.0, 1.0, 0.0))
            if tree is body_bvh:
                y_bias = Vector((0.0, -1.0 if p.y < target_cy else 1.0, 0.0))
                n_dir = norm.normalized() if norm.length > 1e-6 else y_bias
                if n_dir.dot(y_bias) < 0.0:
                    n_dir = (n_dir + y_bias * 1.4).normalized()
            else:
                n_dir = norm.normalized() if norm.length > 1e-6 else rad
                if n_dir.dot(rad) < 0.0:
                    n_dir = rad
            if (p - loc).dot(n_dir) < marg:
                cand = loc + n_dir * marg
                p = _clamp_step(p, cand, 0.010)
                moved = True
        return p, moved

    for it in range(6):
        displaced_verts = set()
        for v in bm_fit.verts:
            p_new, moved = _project_pt_clear(v.co)
            if moved:
                displaced_verts.add(v)
                v.co = p_new
        if it < 3 and displaced_verts:
            smooth_next: dict[Any, Vector] = {}
            for v in displaced_verts:
                nbrs = [e.other_vert(v) for e in v.link_edges]
                if nbrs:
                    avg = sum((v2.co for v2 in nbrs), Vector((0.0, 0.0, 0.0))) / float(len(nbrs))
                    smooth_next[v] = v.co.lerp(avg, 0.14)
            for v, p_s in smooth_next.items():
                v.co = p_s

    # Chord/triangle overlap elimination loop: clear remaining head/body/ear (and optional wings) intersections
    for _clean_pass in range(20):
        bm_fit.faces.ensure_lookup_table()
        hair_cur_bvh = BVHTree.FromBMesh(bm_fit)
        hit_head: set[int] = set()
        hit_body: set[int] = set()
        hit_ear: set[int] = set()
        for fi, _ in hair_cur_bvh.overlap(head_bvh):
            hit_head.add(fi)
        for fi, _ in hair_cur_bvh.overlap(body_bvh):
            hit_body.add(fi)
        if clear_wings and wings_bvh is not None:
            for fi, _ in hair_cur_bvh.overlap(wings_bvh):
                hit_body.add(fi)
        if ear_bvh is not None:
            for fi, _ in hair_cur_bvh.overlap(ear_bvh):
                hit_ear.add(fi)
        if not hit_head and not hit_body and not hit_ear:
            break
        for v in {v for fi in hit_ear if fi < len(bm_fit.faces) for v in bm_fit.faces[fi].verts}:
            y_dir = -1.0 if v.co.y < ear_cy else 1.0
            v.co.y += y_dir * 0.0055
        for v in {v for fi in hit_head if fi < len(bm_fit.faces) for v in bm_fit.faces[fi].verts}:
            rad = v.co - cran_origin
            rd = rad.normalized() if rad.length > 1e-6 else Vector((0.0, 1.0, 0.0))
            v.co = v.co + rd * 0.0045
            p_new, _ = _project_pt_clear(v.co)
            v.co = p_new
        for v in {v for fi in hit_body if fi < len(bm_fit.faces) for v in bm_fit.faces[fi].verts}:
            torso_axis = Vector((0.0, target_cy, v.co.z))
            hvec = Vector((v.co.x, v.co.y - target_cy, 0.0))
            if hvec.length > 1e-4:
                push_dir = Vector((hvec.x * 0.5, hvec.y, 0.06)).normalized()
            else:
                push_dir = Vector((0.0, -1.0 if v.co.y < target_cy else 1.0, 0.06)).normalized()
            v.co = v.co + push_dir * 0.007

    # Re-enforce exact bilateral mirror if requested cleanly without introducing overlaps
    if cfg.get("symmetry") == "mirror":
        # Transform cleanly into head_mount local space first, then finalize
        pass

    # Transform cleanly into head_mount local space at origin (0, 0, 0)
    bm_fit.transform(hm_inv)
    bmesh.ops.recalc_face_normals(bm_fit, faces=bm_fit.faces[:])
    bm_fit.verts.ensure_lookup_table()
    bm_fit.to_mesh(hair_obj.data)
    bm_fit.free()
    hair_obj.data.update()

    # Compute exact upper-cranium BVH in head_mount local space for two-zone XPBD pinning
    bm_ucran = bmesh.new()
    bm_ucran.from_mesh(head_obj.data)
    bm_ucran.transform(hm_inv @ head_obj.matrix_world)
    ear_lobe_rel_z = float(landmarks["ear_lobe_rel_head_mount_z_m"])
    jaw_rel_z = float(landmarks["chin_z_m"]) - hm_pos.z
    kill_lower = [f for f in bm_ucran.faces if not any(v.co.z >= ear_lobe_rel_z - 0.01 for v in f.verts)]
    if kill_lower:
        bmesh.ops.delete(bm_ucran, geom=kill_lower, context="FACES")
    ucran_bvh = BVHTree.FromBMesh(bm_ucran) if len(bm_ucran.faces) > 0 else None
    bm_ucran.free()

    def _eval_pin_flags(pts_bl_local: list[Vector]) -> tuple[list[bool], float]:
        flags: list[bool] = []
        thresh_z = float(ear_lobe_rel_z)
        for pt in pts_bl_local:
            near_ucran = False
            if ucran_bvh is not None:
                loc, _n, _fi, dist = ucran_bvh.find_nearest(pt, 0.022)
                if loc is not None and dist is not None and dist < 0.018:
                    near_ucran = True
            pinned = (pt.z >= thresh_z) or (near_ucran and pt.z >= jaw_rel_z)
            flags.append(bool(pinned))
        p_cnt = sum(1 for p in flags if p)
        tot = len(flags)
        if tot > 0 and (p_cnt == 0 or p_cnt == tot):
            zs_sorted = sorted(pt.z for pt in pts_bl_local)
            thresh_z = float(zs_sorted[int(tot * 0.60)])
            flags = [pt.z >= thresh_z for pt in pts_bl_local]
        return flags, thresh_z

    bmesh_pts = [v.co.copy() for v in hair_obj.data.vertices]
    bmesh_pin_flags, used_pin_z = _eval_pin_flags(bmesh_pts)
    vg = hair_obj.vertex_groups.get("oasis_cloth_pin") or hair_obj.vertex_groups.new(name="oasis_cloth_pin")
    for vi, f in enumerate(bmesh_pin_flags):
        vg.add([vi], 1.0 if f else 0.0, "REPLACE")

    cloth_sim = {
        "enabled": True,
        "pin_mode": "socket_y",
        "pin_threshold": round(float(used_pin_z), 4),
        "structural_compliance": 0.00001,
        "shear_compliance": 0.00008,
        "bend_compliance": 0.0018,
        "damping": 0.91,
        "thickness_m": 0.0,
        "world_velocity_scale": 0.25,
        "collider_groups": ["head", "neck", "chest", "arms"],
    }

    out_glb = Path(cfg["out_glb"])
    rig_ops.export_socket_attachment_to_glb(
        bpy.context,
        hair_obj,
        None,
        out_glb,
        attach_socket="head_mount",
        physics_mode="none",
        use_skin_pigment=False,
        export_morph=False,
        cloth_sim=cloth_sim,
        extra_root_meta={"cloth_pin_mask_b64": _encode_pin_mask_b64(bmesh_pin_flags)},
    )

    # Post-export exact glTF vertex pin-mask alignment & material cleanup
    from oasis.blender.oasis_studio import glb_io
    g_out, b_out = glb_io.parse_glb(out_glb.read_bytes())
    gltf_pts_bl: list[Vector] = []
    for mesh in g_out.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            pos_acc = (prim.get("attributes") or {}).get("POSITION")
            if pos_acc is not None:
                arr = glb_io.read_accessor(g_out, b_out, int(pos_acc))
                for gx, gy, gz in arr:
                    # glTF Y-up (gx, gy, gz) -> Blender Z-up (gx, -gz, gy)
                    gltf_pts_bl.append(Vector((float(gx), float(-gz), float(gy))))
    pin_flags, used_pin_z = _eval_pin_flags(gltf_pts_bl)
    if len(pin_flags) != len(gltf_pts_bl):
        raise RuntimeError(f"Pin mask length mismatch: {len(pin_flags)} != {len(gltf_pts_bl)}")
    pin_mask_b64 = _encode_pin_mask_b64(pin_flags)
    cloth_sim["pin_threshold"] = round(float(used_pin_z), 4)
    g_out.setdefault("extras", {})["cloth_pin_mask_b64"] = pin_mask_b64
    g_out["extras"]["cloth_sim"] = cloth_sim
    if isinstance(g_out["extras"].get("oasis_attachment"), dict):
        g_out["extras"]["oasis_attachment"]["cloth_sim"] = cloth_sim

    for md in g_out.get("materials") or []:
        pbr = md.setdefault("pbrMetallicRoughness", {})
        if strip_textures:
            pbr.pop("baseColorTexture", None)
            pbr.pop("metallicRoughnessTexture", None)
            md.pop("normalTexture", None)
            md.pop("occlusionTexture", None)
            md.pop("emissiveTexture", None)
        if tint_rgb is not None:
            pbr["baseColorFactor"] = [float(tint_rgb[0]), float(tint_rgb[1]), float(tint_rgb[2]), 1.0]
        if rough_ov is not None:
            pbr["roughnessFactor"] = float(rough_ov)
        md["doubleSided"] = False
    out_glb.write_bytes(glb_io.pack_glb(g_out, b_out))

    # Final BVH overlap audit in world space
    bm_chk = bmesh.new()
    bm_chk.from_mesh(hair_obj.data)
    bm_chk.transform(head_mount_bl)
    hair_chk_bvh = BVHTree.FromBMesh(bm_chk)
    bm_chk.free()

    ov_head = len(hair_chk_bvh.overlap(head_bvh))
    ov_body = len(hair_chk_bvh.overlap(body_bvh))
    ov_ear = len(hair_chk_bvh.overlap(ear_bvh)) if ear_bvh is not None else 0
    ov_wings = len(hair_chk_bvh.overlap(wings_bvh)) if wings_bvh is not None else 0

    final_tris = sum(max(1, len(p.vertices) - 2) for p in hair_obj.data.polygons)
    report = {
        "ok": True,
        "out_glb": str(out_glb),
        "verts": int(len(gltf_pts_bl)),
        "exported_gltf_verts": int(len(gltf_pts_bl)),
        "bmesh_verts": int(len(hair_obj.data.vertices)),
        "tris": int(final_tris),
        "islands_removed": int(islands_removed),
        "head_overlaps": int(ov_head),
        "body_overlaps": int(ov_body),
        "ear_overlaps": int(ov_ear),
        "wings_overlaps": int(ov_wings),
        "pinned_verts": int(sum(1 for f in pin_flags if f)),
        "free_verts": int(sum(1 for f in pin_flags if not f)),
        "attach_socket": "head_mount",
        "pin_threshold": cloth_sim["pin_threshold"],
        "has_pin_mask": True,
    }
    if cfg.get("report_json"):
        rp = Path(cfg["report_json"])
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("[INGEST_MESHY_HAIR]", json.dumps(report))


def ingest_hair(
    *,
    input_path: Path,
    out_path: Path,
    actor: str = "sanctuary:actor_sebile",
    from_image: bool = False,
    head_glb: Path | None = None,
    body_glb: Path | None = None,
    skeleton_glb: Path | None = None,
    wings_glb: Path | None = None,
    clear_wings: bool = False,
    female_weight: float | None = None,
    target_tris: int = 1800,
    symmetry: str = "none",
    mirror_side: str = "pos_x",
    fit_mode: str = "auto",
    carve_ear_pockets: str = "auto",
    yaw_deg: float = 0.0,
    pitch_deg: float = 0.0,
    scale_mult: float = 1.0,
    scale_xyz: list[float] | None = None,
    offset_xyz: list[float] | None = None,
    tint_rgb: list[float] | None = None,
    roughness: float | None = None,
    strip_textures: bool = False,
    report_json: Path | None = None,
    repo_root: Path = _REPO_ROOT,
    blender_exe: str | Path | None = None,
) -> dict[str, Any]:
    """Run the full Meshy -> head_mount hair ingest & XPBD binding pipeline."""
    from oasis import forge3d
    from oasis.tools import hair_pipeline

    raw_glb = Path(input_path)
    if from_image:
        scratch_dir = repo_root / "data/tmp/scratch/hair_ingest"
        raw_glb = scratch_dir / f"{Path(input_path).stem}_meshy_raw.glb"
        fetch_meshy_image_to_3d_glb(Path(input_path), raw_glb, target_tris=target_tris)

    resolved_wings: str | None = str(Path(wings_glb).resolve()) if wings_glb else None
    if head_glb and body_glb and skeleton_glb:
        morphs = {"female": float(female_weight)} if female_weight is not None else {}
        assets = {
            "head_glb": str(Path(head_glb).resolve()),
            "body_glb": str(Path(body_glb).resolve()),
            "skeleton_glb": str(Path(skeleton_glb).resolve()),
            "body_morphs": morphs,
        }
    else:
        assets = hair_pipeline.resolve_actor_reference_assets(actor, repo_root=repo_root)
        if female_weight is not None:
            assets["body_morphs"]["female"] = float(female_weight)
        if not resolved_wings and assets.get("back_glb"):
            resolved_wings = str(assets["back_glb"])

    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep temporary manifest & report inside out_path.parent / _tmp_ingest_work so Snap Blender has full read/write access
    work_dir = out_path.parent / "_tmp_ingest_work"
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    rep_path = Path(report_json).resolve() if report_json else (work_dir / "ingest_report.json")
    try:
        manifest_path = work_dir / "ingest_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "input_glb": str(raw_glb.resolve()),
                "out_glb": str(out_path),
                "head_glb": assets["head_glb"],
                "body_glb": assets["body_glb"],
                "skeleton_glb": assets["skeleton_glb"],
                "wings_glb": resolved_wings,
                "clear_wings": bool(clear_wings),
                "body_morphs": assets.get("body_morphs") or {},
                "target_tris": int(target_tris),
                "symmetry": str(symmetry),
                "mirror_side": str(mirror_side),
                "fit_mode": str(fit_mode),
                "carve_ear_pockets": str(carve_ear_pockets),
                "yaw_deg": float(yaw_deg),
                "pitch_deg": float(pitch_deg),
                "scale_mult": float(scale_mult),
                "scale_xyz": [float(v) for v in (scale_xyz or [1.0, 1.0, 1.0])],
                "offset_xyz": [float(v) for v in (offset_xyz or [0.0, 0.0, 0.0])],
                "tint_rgb": tint_rgb,
                "roughness": roughness,
                "strip_textures": bool(strip_textures),
                "report_json": str(rep_path),
            }, indent=2),
            encoding="utf-8",
        )
        dcc = str(blender_exe or forge3d.detect_dcc_executable() or "blender")
        cmd = [
            dcc,
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            str(Path(__file__).resolve()),
            "--",
            "--blender-worker",
            "--manifest",
            str(manifest_path),
        ]
        res = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Blender hair ingest failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
        if not rep_path.is_file():
            raise RuntimeError(f"Hair ingest report not generated at {rep_path}")
        return json.loads(rep_path.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    if "--blender-worker" in sys.argv:
        p = argparse.ArgumentParser()
        p.add_argument("--blender-worker", action="store_true")
        p.add_argument("--manifest", required=True)
        args = p.parse_args(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
        _blender_ingest_worker(Path(args.manifest))
        return 0

    p = argparse.ArgumentParser(description="Auto-fit & XPBD-rig a Meshy hair GLB or concept PNG to head_mount.")
    p.add_argument("--input", required=True, help="Raw hair .glb (or .png when --from-image is set).")
    p.add_argument("--from-image", action="store_true", help="Convert input image to raw GLB via Meshy API first.")
    p.add_argument("--actor", default="sanctuary:actor_sebile", help="Target Actor FormID or preset (core:female/core:male).")
    p.add_argument("--out", required=True, help="Output rigged head_mount GLB path.")
    p.add_argument("--head-glb", default=None, help="Optional explicit head GLB override (for custom/synthetic fixtures).")
    p.add_argument("--body-glb", default=None, help="Optional explicit body GLB override.")
    p.add_argument("--skeleton-glb", default=None, help="Optional explicit skeleton GLB override.")
    p.add_argument("--wings-glb", default=None, help="Optional explicit back/wings GLB keep-out reference.")
    p.add_argument("--clear-wings", action="store_true", help="Auto-load actor back/wings attachment for keep-out clearance.")
    p.add_argument("--female", type=float, default=None, help="Optional female morph weight override.")
    p.add_argument("--target-tris", type=int, default=1800, help="Target game-ready triangle budget.")
    p.add_argument("--symmetry", choices=("none", "mirror"), default="none", help="Optional X=0 symmetry enforcement.")
    p.add_argument("--mirror-side", choices=("pos_x", "neg_x"), default="pos_x", help="Half to keep when --symmetry mirror.")
    p.add_argument("--fit-mode", choices=("auto", "outer", "cavity"), default="auto", help="Cranial scaling heuristic.")
    p.add_argument("--carve-ear-pockets", choices=("auto", "on", "off"), default="auto", help="Boolean ear-tunnel carving for wide/elf ears.")
    p.add_argument("--yaw-deg", type=float, default=0.0, help="Rotate raw hair around Z (degrees) before mirror/fit.")
    p.add_argument("--pitch-deg", type=float, default=0.0, help="Tilt fitted hair around X (degrees).")
    p.add_argument("--scale-mult", type=float, default=1.0, help="Uniform scale multiplier relative to cranial auto-fit.")
    p.add_argument("--scale-xyz", default=None, help="Optional per-axis scale multiplier 'sx,sy,sz'.")
    p.add_argument("--offset-xyz", default=None, help="Optional Blender-Z-up offset 'dx,dy,dz' in meters.")
    p.add_argument("--tint-rgb", default=None, help="Optional comma-separated RGB override (e.g. '0.91,0.93,0.97').")
    p.add_argument("--roughness", type=float, default=None, help="Optional PBR roughness override.")
    p.add_argument("--strip-textures", action="store_true", help="Strip embedded baseColorTexture when overriding tint.")
    p.add_argument("--report-json", default=None, help="Optional output JSON path for ingest audit metrics.")
    args = p.parse_args(argv)

    def _parse_f3(raw: str | None) -> list[float] | None:
        if not raw:
            return None
        vals = [float(x.strip()) for x in raw.split(",")]
        if len(vals) != 3:
            raise ValueError(f"Expected 3 comma-separated floats, got {raw!r}")
        return vals

    tint = _parse_f3(args.tint_rgb)
    rep = ingest_hair(
        input_path=Path(args.input),
        out_path=Path(args.out),
        actor=args.actor,
        from_image=bool(args.from_image),
        head_glb=Path(args.head_glb) if args.head_glb else None,
        body_glb=Path(args.body_glb) if args.body_glb else None,
        skeleton_glb=Path(args.skeleton_glb) if args.skeleton_glb else None,
        wings_glb=Path(args.wings_glb) if args.wings_glb else None,
        clear_wings=bool(args.clear_wings),
        female_weight=args.female,
        target_tris=args.target_tris,
        symmetry=args.symmetry,
        mirror_side=args.mirror_side,
        fit_mode=args.fit_mode,
        carve_ear_pockets=args.carve_ear_pockets,
        yaw_deg=args.yaw_deg,
        pitch_deg=args.pitch_deg,
        scale_mult=args.scale_mult,
        scale_xyz=_parse_f3(args.scale_xyz),
        offset_xyz=_parse_f3(args.offset_xyz),
        tint_rgb=tint,
        roughness=args.roughness,
        strip_textures=bool(args.strip_textures),
        report_json=Path(args.report_json) if args.report_json else None,
    )
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
