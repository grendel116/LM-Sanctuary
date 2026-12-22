"""Headless Blender multi-view + wireframe inspection renderer and bmesh topology audit."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from oasis import anim_io, forge3d
from shell.paths import PACKAGES_DIR, ROOT_DIR, SCRATCH_DIR

VALID_VIEWS: tuple[str, ...] = ("three_quarter", "closeup", "wireframe")
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_SKIN_SLOTS = frozenset({"body", "head", "ears", "pelvis", "pelvis_attachment", "genital"})

_BLENDER_RUNNER_PY = r'''import json
import math
import struct
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Quaternion, Vector

argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
if len(argv) < 1:
    raise RuntimeError("Missing job JSON path argument")

job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
blender_pkg_dir = job["blender_pkg_dir"]
if blender_pkg_dir not in sys.path:
    sys.path.insert(0, blender_pkg_dir)

try:
    from oasis_studio import rig_ops
except ImportError:
    rig_ops = None

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene


def _oa_to_bl_pos(p):
    return Vector((float(p[0]), -float(p[2]), float(p[1])))


def _oa_euler_deg_to_bl_quat(deg):
    hx = math.radians(float(deg[0])) * 0.5
    hy = math.radians(float(deg[1])) * 0.5
    hz = math.radians(float(deg[2])) * 0.5
    qx = Quaternion((math.cos(hx), math.sin(hx), 0.0, 0.0))
    qy = Quaternion((math.cos(hy), 0.0, math.sin(hy), 0.0))
    qz = Quaternion((math.cos(hz), 0.0, 0.0, math.sin(hz)))
    q = (qz @ qy @ qx).normalized()
    return Quaternion((q.w, q.x, -q.z, q.y)).normalized()


_IMG_CACHE = {}
_MAT_CACHE = {}


def _load_img(path_str):
    if not path_str:
        return None
    cached = _IMG_CACHE.get(path_str)
    if cached is not None:
        return cached
    img = bpy.data.images.load(path_str, check_existing=True)
    _IMG_CACHE[path_str] = img
    return img


def _make_pbr_mat(name, spec):
    cache_key = (name, json.dumps(spec, sort_keys=True))
    if cache_key in _MAT_CACHE:
        return _MAT_CACHE[cache_key]
    mat = bpy.data.materials.new(name=name)
    _MAT_CACHE[cache_key] = mat
    if hasattr(mat, "use_nodes") and not mat.use_nodes:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    rgb = spec.get("pigment_rgb") or [0.78, 0.80, 0.84]
    alpha = float(spec.get("alpha", 1.0))
    rough = float(spec.get("roughness", 0.45))
    bsdf.inputs["Base Color"].default_value = (float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0)
    bsdf.inputs["Roughness"].default_value = max(0.02, min(1.0, rough))
    if rough >= 0.80 and "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.22
    bsdf.inputs["Alpha"].default_value = alpha
    if alpha < 0.999 and hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"
    elif not spec.get("double_sided"):
        # Replicate wgpu::Face::Back culling on opaque meshes so inverted triangles show as holes!
        geom = nt.nodes.new("ShaderNodeNewGeometry")
        transp = nt.nodes.new("ShaderNodeBsdfTransparent")
        mix_bf = nt.nodes.new("ShaderNodeMixShader")
        nt.links.new(geom.outputs["Backfacing"], mix_bf.inputs["Fac"])
        nt.links.new(bsdf.outputs["BSDF"], mix_bf.inputs[1])
        nt.links.new(transp.outputs["BSDF"], mix_bf.inputs[2])
        nt.links.new(mix_bf.outputs["Shader"], out.inputs["Surface"])
        if hasattr(mat, "use_backface_culling"):
            mat.use_backface_culling = True

    trans = float(spec.get("transmission", 0.0))
    if trans > 0.0 and "Transmission Weight" in bsdf.inputs:
        bsdf.inputs["Transmission Weight"].default_value = trans

    if "IOR" in bsdf.inputs and spec.get("ior") is not None:
        bsdf.inputs["IOR"].default_value = float(spec["ior"])

    diff_img = _load_img(spec.get("diffuse_path"))
    if diff_img is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = diff_img
        if spec.get("tint_diffuse") and any(abs(float(c) - 1.0) > 1e-3 for c in rgb[:3]):
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.blend_type = "MULTIPLY"
            mix.inputs[0].default_value = 1.0
            mix.inputs[7].default_value = (float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0)
            nt.links.new(tex.outputs["Color"], mix.inputs[6])
            nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
        else:
            nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
        if hasattr(mat, "surface_render_method"):
            mat.surface_render_method = "BLENDED"

    norm_img = _load_img(spec.get("normal_path"))
    if norm_img is not None and "Normal" in bsdf.inputs:
        try:
            norm_img.colorspace_settings.name = "Non-Color"
        except Exception:
            pass
        ntex = nt.nodes.new("ShaderNodeTexImage")
        ntex.image = norm_img
        nmap = nt.nodes.new("ShaderNodeNormalMap")
        nmap.inputs["Strength"].default_value = float(spec.get("normal_strength", 1.0))
        nt.links.new(ntex.outputs["Color"], nmap.inputs["Color"])
        nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    em_img = _load_img(spec.get("emissive_path"))
    if em_img is not None and "Emission Color" in bsdf.inputs:
        etex = nt.nodes.new("ShaderNodeTexImage")
        etex.image = em_img
        nt.links.new(etex.outputs["Color"], bsdf.inputs["Emission Color"])
        bsdf.inputs["Emission Strength"].default_value = float(spec.get("emission_strength", 1.2))
    elif spec.get("emission_rgb") and "Emission Color" in bsdf.inputs:
        er = spec["emission_rgb"]
        bsdf.inputs["Emission Color"].default_value = (float(er[0]), float(er[1]), float(er[2]), 1.0)
        bsdf.inputs["Emission Strength"].default_value = float(spec.get("emission_strength", 1.0))

    return mat


def _has_textured_mat(obj):
    for m in obj.data.materials:
        if m is None or not getattr(m, "node_tree", None):
            continue
        for n in m.node_tree.nodes:
            if n.type == "TEX_IMAGE" and getattr(n, "image", None) is not None:
                return True
    return False


def _read_glb_part_ranges(glb_path):
    try:
        raw = Path(glb_path).read_bytes()
        if len(raw) < 20 or raw[:4] != b"glTF":
            return []
        jlen = struct.unpack_from("<I", raw, 12)[0]
        doc = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
        pname = ((doc.get("meshes") or [{}])[0].get("primitives") or [{}])[0].get("name")
        if isinstance(pname, str) and pname.strip().startswith("["):
            parsed = json.loads(pname)
            if isinstance(parsed, list):
                return parsed
    except Exception:
        pass
    return []


RAW_MATERIAL_NAMES = set()


def _record_imported_materials(meshes):
    for o in meshes:
        for m in o.data.materials:
            if m is not None and m.name:
                RAW_MATERIAL_NAMES.add(m.name)


def _apply_parts_materials(meshes, glb_path, parts_list):
    if not parts_list:
        return
    parts_by_name = {p["name"]: p for p in parts_list}
    ranges = _read_glb_part_ranges(glb_path) if len(parts_list) > 1 else []
    for o in meshes:
        has_tex = _has_textured_mat(o)
        any_override_tex = any(p.get("diffuse_path") for p in parts_list)
        if has_tex and not any_override_tex:
            continue
        if ranges and len(o.data.polygons) > 0:
            o.data.materials.clear()
            slot_for_part = {}
            for r in ranges:
                pname = str(r.get("name") or "")
                pspec = parts_by_name.get(pname) or parts_list[0]
                if pname not in slot_for_part:
                    slot_for_part[pname] = len(o.data.materials)
                    o.data.materials.append(_make_pbr_mat(f"Oasis_{pname}", pspec))
                sidx = slot_for_part[pname]
                tri_start = int(r.get("index_offset", 0)) // 3
                tri_end = tri_start + int(r.get("index_count", 0)) // 3
                for pi in range(max(0, tri_start), min(len(o.data.polygons), tri_end)):
                    o.data.polygons[pi].material_index = sidx
        elif len(o.data.materials) > 1:
            for si, existing in enumerate(list(o.data.materials)):
                mname = (existing.name if existing else "").lower()
                matched = next((p for p in parts_list if p["name"].lower() in mname), parts_list[si % len(parts_list)])
                o.data.materials[si] = _make_pbr_mat(f"Oasis_{matched['name']}", matched)
        else:
            oname = o.name.lower()
            matched = next((p for p in parts_list if p["name"].lower() in oname), parts_list[0])
            o.data.materials.clear()
            o.data.materials.append(_make_pbr_mat(f"Oasis_{matched['name']}", matched))


def _apply_morphs(meshes, morphs):
    morph_map = morphs if isinstance(morphs, dict) else {}
    for o in meshes:
        sk = getattr(o.data, "shape_keys", None)
        if sk is None or not sk.key_blocks:
            continue
        for kb in sk.key_blocks[1:]:
            kb.value = 0.0
        for kname, kval in morph_map.items():
            kb = sk.key_blocks.get(kname)
            if kb is not None:
                fv = float(kval)
                kb.slider_min = min(float(kb.slider_min), fv, 0.0)
                kb.slider_max = max(float(kb.slider_max), fv, 1.0)
                kb.value = fv


def _import_static_prop(prop_spec, parent_empty=None):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=prop_spec["glb_path"])
    added = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in added if o.type == "MESH"]
    _record_imported_materials(meshes)
    _apply_parts_materials(meshes, prop_spec["glb_path"], prop_spec.get("parts") or [])
    if parent_empty is not None:
        for o in added:
            if o.parent is None:
                mw = o.matrix_world.copy()
                o.parent = parent_empty
                o.matrix_parent_inverse = Matrix.Identity(4)
                o.matrix_basis = mw
    return meshes


def _build_actor(actor_spec, parent_empty=None):
    bones = actor_spec["bones"]
    arm_data = bpy.data.armatures.new("OasisHumanoid")
    arm_obj = bpy.data.objects.new("OasisHumanoid", arm_data)
    scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone_heads = {}
    edit_bones = {}
    for bone in bones:
        pname = bone.get("parent")
        loc = _oa_to_bl_pos(bone.get("rest_pos", [0.0, 0.0, 0.0]))
        head = (bone_heads[pname] + loc) if pname else loc
        bone_heads[bone["name"]] = head
        eb = arm_data.edit_bones.new(bone["name"])
        eb.head = head
        eb.tail = head + Vector((0.0, 0.0, 0.08))
        if pname:
            eb.parent = edit_bones[pname]
        edit_bones[bone["name"]] = eb
    if rig_ops is None:
        raise RuntimeError("Actor rig inspection unavailable: oasis_studio extension is not installed")
    rig_ops.apply_edit_bones_ik_layout(arm_data.edit_bones)
    bpy.ops.object.mode_set(mode="OBJECT")

    bone_names = [b["name"] for b in bones]
    actor_meshes = []
    for slot_entry in actor_spec["slots"]:
        imported = rig_ops.import_skinned_glb_to_rig(
            bpy.context,
            Path(slot_entry["glb_path"]),
            arm_obj,
            bone_names,
            name_prefix=f"{slot_entry['slot']}_",
            is_reference_body=False,
        )
        _record_imported_materials(imported)
        for m in imported:
            m["oasis_actor_slot"] = slot_entry["slot"]
        _apply_parts_materials(imported, slot_entry["glb_path"], slot_entry.get("parts") or [])
        actor_meshes.extend(imported)

    _apply_morphs(actor_meshes, actor_spec.get("body_morphs") or {})

    pose_kf = actor_spec.get("pose_frame0") or {}
    if pose_kf:
        bpy.context.view_layer.objects.active = arm_obj
        bpy.ops.object.mode_set(mode="POSE")
        for bname, kf in pose_kf.items():
            pb = arm_obj.pose.bones.get(bname)
            if pb is None:
                continue
            pb.rotation_mode = "QUATERNION"
            q_bl, loc_bl = rig_ops.oasis_local_to_pose_basis(
                arm_obj,
                bname,
                tuple(kf["rot_quat"]),
                kf.get("pos_offset") or [0.0, 0.0, 0.0],
            )
            pb.rotation_quaternion = q_bl
            if not arm_obj.data.bones[bname].use_connect:
                pb.location = loc_bl
        bpy.ops.object.mode_set(mode="OBJECT")

    if parent_empty is not None:
        arm_obj.parent = parent_empty
        arm_obj.matrix_parent_inverse = Matrix.Identity(4)

    return arm_obj, actor_meshes


def _make_ref_root(name, pos, rot_deg, scale_val):
    emp = bpy.data.objects.new(name, None)
    scene.collection.objects.link(emp)
    emp.location = _oa_to_bl_pos(pos)
    emp.rotation_mode = "QUATERNION"
    emp.rotation_quaternion = _oa_euler_deg_to_bl_quat(rot_deg)
    if isinstance(scale_val, (list, tuple)) and len(scale_val) >= 3:
        emp.scale = (float(scale_val[0]), float(scale_val[2]), float(scale_val[1]))
    else:
        s = float(scale_val if scale_val is not None else 1.0)
        emp.scale = (s, s, s)
    return emp


kind = job["kind"]
primary_rig = None

if kind == "glb":
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=job["glb_path"])
    imported = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    _record_imported_materials(imported)
elif kind == "prop":
    _import_static_prop(job["prop"])
elif kind == "actor":
    primary_rig, _ = _build_actor(job["actor"])
elif kind == "cell":
    cell = job["cell"]
    for ref in cell.get("placed_props", []):
        root = _make_ref_root(f"Ref_{ref['ref_id']}", ref["position"], ref["rotation_deg"], ref["scale"])
        _import_static_prop(ref["prop"], parent_empty=root)
    for ref in cell.get("placed_actors", []):
        root = _make_ref_root(f"Ref_{ref['ref_id']}", ref["position"], ref["rotation_deg"], ref["scale"])
        _build_actor(ref["actor"], parent_empty=root)
    for lspec in cell.get("placed_lights", []):
        ld = bpy.data.lights.new(name=f"Light_{lspec['ref_id']}", type="POINT")
        ld.color = tuple(float(c) for c in lspec["color_rgb"])
        ld.energy = float(lspec["energy_w"]) * 3.2
        ld.shadow_soft_size = float(lspec["radius_m"])
        lo = bpy.data.objects.new(name=f"Light_{lspec['ref_id']}", object_data=ld)
        lo.location = _oa_to_bl_pos(lspec["position"])
        scene.collection.objects.link(lo)
    wp = cell.get("water_pool")
    if wp:
        cx, cy, cz = [float(v) for v in wp["center"]]
        sx, sy, sz = [float(v) for v in wp["size"]]
        fill = float(wp.get("initial_fill", 1.0))
        surf_y = (cy - 0.5 * sy) + sy * fill - 0.03
        wm = bpy.data.meshes.new("OasisWaterPoolMesh")
        hx, hy = 0.5 * sx, 0.5 * sz
        wm.from_pydata([(-hx, -hy, 0.0), (hx, -hy, 0.0), (hx, hy, 0.0), (-hx, hy, 0.0)], [], [(0, 1, 2, 3)])
        wm.update()
        wo = bpy.data.objects.new("OasisWaterPool", wm)
        wo.location = _oa_to_bl_pos([cx, surf_y, cz])
        wo["oasis_synthetic_helper"] = True
        wmat = _make_pbr_mat(
            "OasisWaterTurquoise",
            {
                "pigment_rgb": [0.10, 0.72, 0.78],
                "roughness": 0.14,
                "alpha": 0.55,
                "transmission": 0.45,
                "ior": 1.333,
                "emission_rgb": [0.06, 0.42, 0.52],
                "emission_strength": 0.38,
            },
        )
        wnt = wmat.node_tree
        wbsdf = next((n for n in wnt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if wbsdf is not None and "Normal" in wbsdf.inputs:
            wnoise = wnt.nodes.new("ShaderNodeTexNoise")
            wnoise.inputs["Scale"].default_value = 6.5
            wnoise.inputs["Detail"].default_value = 4.0
            wnoise.inputs["Roughness"].default_value = 0.55
            wbump = wnt.nodes.new("ShaderNodeBump")
            wbump.inputs["Strength"].default_value = 0.12
            wbump.inputs["Distance"].default_value = 0.025
            wnt.links.new(wnoise.outputs["Fac"], wbump.inputs["Height"])
            wnt.links.new(wbump.outputs["Normal"], wbsdf.inputs["Normal"])
        wo.data.materials.append(wmat)
        scene.collection.objects.link(wo)
        for fl in wp.get("flora_props", []):
            froot = _make_ref_root(f"Flora_{fl['idx']}", fl["position"], fl["rotation_deg"], fl["scale"])
            _import_static_prop(fl["prop"], parent_empty=froot)
else:
    raise RuntimeError(f"Unsupported inspection kind: {kind}")

bpy.context.view_layer.update()
depsgraph = bpy.context.evaluated_depsgraph_get()

real_meshes = [o for o in scene.objects if o.type == "MESH" and not o.get("oasis_synthetic_helper")]
if not real_meshes and kind != "cell":
    raise RuntimeError("No inspectable mesh objects found in scene")

# Exact bmesh topology audit on evaluated world-space meshes
total_verts = 0
total_tris = 0
open_boundary = 0
non_manifold = 0
islands = 0
degen_faces = 0
has_uvs = False

oa_min = [float("inf"), float("inf"), float("inf")]
oa_max = [float("-inf"), float("-inf"), float("-inf")]
bl_min = [float("inf"), float("inf"), float("inf")]
bl_max = [float("-inf"), float("-inf"), float("-inf")]
core_bl_min = [float("inf"), float("inf"), float("inf")]
core_bl_max = [float("-inf"), float("-inf"), float("-inf")]

for obj in real_meshes:
    if len(obj.data.uv_layers) > 0:
        has_uvs = True
    bm = bmesh.new()
    bm.from_object(obj, depsgraph)
    bm.transform(obj.matrix_world)

    total_verts += len(bm.verts)
    total_tris += len(bm.calc_loop_triangles())
    degen_faces += sum(1 for f in bm.faces if f.calc_area() < 1e-9)

    is_wing = obj.get("oasis_actor_slot") == "wings"
    for v in bm.verts:
        bx, by, bz = float(v.co.x), float(v.co.y), float(v.co.z)
        ox, oy, oz = bx, bz, -by
        if ox < oa_min[0]: oa_min[0] = ox
        if oy < oa_min[1]: oa_min[1] = oy
        if oz < oa_min[2]: oa_min[2] = oz
        if ox > oa_max[0]: oa_max[0] = ox
        if oy > oa_max[1]: oa_max[1] = oy
        if oz > oa_max[2]: oa_max[2] = oz
        if bx < bl_min[0]: bl_min[0] = bx
        if by < bl_min[1]: bl_min[1] = by
        if bz < bl_min[2]: bl_min[2] = bz
        if bx > bl_max[0]: bl_max[0] = bx
        if by > bl_max[1]: bl_max[1] = by
        if bz > bl_max[2]: bl_max[2] = bz
        if not is_wing:
            if bx < core_bl_min[0]: core_bl_min[0] = bx
            if by < core_bl_min[1]: core_bl_min[1] = by
            if bz < core_bl_min[2]: core_bl_min[2] = bz
            if bx > core_bl_max[0]: core_bl_max[0] = bx
            if by > core_bl_max[1]: core_bl_max[1] = by
            if bz > core_bl_max[2]: core_bl_max[2] = bz

    # Weld glTF UV/hard-normal split coincident vertices (0.01mm) for true geometric manifold/island audit
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    open_boundary += sum(1 for e in bm.edges if len(e.link_faces) == 1)
    non_manifold += sum(1 for e in bm.edges if not e.is_manifold)

    bm.verts.ensure_lookup_table()
    visited = bytearray(len(bm.verts))
    for v in bm.verts:
        vi = v.index
        if visited[vi]:
            continue
        islands += 1
        visited[vi] = 1
        stack = [v]
        while stack:
            cur = stack.pop()
            for e in cur.link_edges:
                nb = e.other_vert(cur)
                ni = nb.index
                if not visited[ni]:
                    visited[ni] = 1
                    stack.append(nb)
    bm.free()

if total_verts == 0:
    oa_min = [0.0, 0.0, 0.0]
    oa_max = [0.0, 0.0, 0.0]
    bl_min = [-1.0, -1.0, 0.0]
    bl_max = [1.0, 1.0, 1.0]

mat_names = sorted(RAW_MATERIAL_NAMES) if kind == "glb" else sorted(
    RAW_MATERIAL_NAMES | {m.name for o in real_meshes for m in o.data.materials if m is not None and m.name}
)

# Compute Skyrim-style cross-slot welded open boundary edges (body + head welded at 1e-4 m)
unmatched_open = int(open_boundary)
body_head_objs = [o for o in real_meshes if str(o.get("oasis_actor_slot", "")) in ("body", "head")]
if len(body_head_objs) >= 2:
    bm_seam = bmesh.new()
    deps_s = bpy.context.evaluated_depsgraph_get()
    for o in body_head_objs:
        ev = o.evaluated_get(deps_s)
        tmp = ev.to_mesh()
        tmp.transform(o.matrix_world)
        bm_seam.from_mesh(tmp)
        ev.to_mesh_clear()
    bmesh.ops.remove_doubles(bm_seam, verts=bm_seam.verts[:], dist=1e-4)
    unmatched_open = sum(1 for e in bm_seam.edges if e.is_boundary)
    bm_seam.free()

audit = {
    "vertex_count": int(total_verts),
    "triangle_count": int(total_tris),
    "mesh_count": int(len(real_meshes)),
    "open_boundary_edges": int(open_boundary),
    "unmatched_open_boundary_edges": int(unmatched_open),
    "non_manifold_edges": int(non_manifold),
    "disconnected_islands": int(islands),
    "degenerate_faces": int(degen_faces),
    "aabb_min": [round(v, 4) for v in oa_min],
    "aabb_max": [round(v, 4) for v in oa_max],
    "dimensions_m": [round(oa_max[i] - oa_min[i], 4) for i in range(3)],
    "has_uvs": bool(has_uvs),
    "material_names": mat_names,
}

Path(job["audit_out_path"]).write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")

views = job.get("views") or []
if not views:
    sys.exit(0)

# Ensure untextured/unassigned standalone GLB meshes have a clean neutral studio surface for rendering
default_mat = None
for o in real_meshes:
    if len(o.data.materials) == 0 or all(m is None for m in o.data.materials):
        if default_mat is None:
            default_mat = _make_pbr_mat("OasisStudioNeutral", {"pigment_rgb": [0.76, 0.78, 0.83], "roughness": 0.42})
        o.data.materials.clear()
        o.data.materials.append(default_mat)

# Dark indigo studio world (0.07, 0.09, 0.16)
world = bpy.data.worlds.new("OasisInspectionWorld")
if hasattr(world, "use_nodes") and not world.use_nodes:
    world.use_nodes = True
bg = world.node_tree.nodes.get("Background") or world.node_tree.nodes.new("ShaderNodeBackground")
wout = world.node_tree.nodes.get("World Output") or world.node_tree.nodes.new("ShaderNodeOutputWorld")
world.node_tree.links.new(bg.outputs["Background"], wout.inputs["Surface"])
bg.inputs["Color"].default_value = (0.07, 0.09, 0.16, 1.0)
bg.inputs["Strength"].default_value = 1.0
scene.world = world

# Renderer setup: fast headless Cycles (24 samples + OIDN when available, CPU/GPU auto)
scene.render.engine = "CYCLES"
scene.cycles.samples = 24
scene.cycles.use_adaptive_sampling = True
try:
    scene.cycles.use_denoising = True
    if hasattr(scene.cycles, "denoiser"):
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
except Exception:
    scene.cycles.use_denoising = False
scene.cycles.max_bounces = 3
scene.cycles.diffuse_bounces = 1
scene.cycles.glossy_bounces = 1
scene.cycles.transmission_bounces = 2
scene.cycles.transparent_max_bounces = 4
try:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    scene.cycles.device = "CPU"
    for dt in ("OPTIX", "CUDA", "HIP"):
        try:
            prefs.compute_device_type = dt
            prefs.get_devices()
            gdevs = [d for d in prefs.devices if d.type == dt]
            if gdevs:
                for d in prefs.devices:
                    d.use = d.type == dt
                scene.cycles.device = "GPU"
                break
        except Exception:
            continue
except Exception:
    scene.cycles.device = "CPU"

res = int(job["resolution"])
scene.render.resolution_x = res
scene.render.resolution_y = res
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.image_settings.color_mode = "RGBA"


def _add_sun(name, color, energy, target_dir):
    ld = bpy.data.lights.new(name=name, type="SUN")
    ld.color = color
    ld.energy = energy
    ld.angle = math.radians(8.0)
    lo = bpy.data.objects.new(name=name, object_data=ld)
    lo.rotation_mode = "QUATERNION"
    lo.rotation_quaternion = Vector(target_dir).normalized().to_track_quat("-Z", "Y")
    scene.collection.objects.link(lo)


def _add_area(name, color, energy, loc, target_pt, size_m):
    ld = bpy.data.lights.new(name=name, type="AREA")
    ld.color = color
    ld.energy = energy
    ld.size = size_m
    lo = bpy.data.objects.new(name=name, object_data=ld)
    lo.location = Vector(loc)
    lo.rotation_mode = "QUATERNION"
    lo.rotation_quaternion = (Vector(target_pt) - Vector(loc)).normalized().to_track_quat("-Z", "Y")
    if hasattr(lo, "visible_glossy"):
        lo.visible_glossy = False
    if hasattr(lo, "visible_transmission"):
        lo.visible_transmission = False
    scene.collection.objects.link(lo)


# Warm golden key/rim + cool cyan fill lighting
is_interior_cell = kind == "cell" and bool((job.get("cell") or {}).get("interior", True))
if is_interior_cell:
    bg.inputs["Color"].default_value = (0.11, 0.11, 0.16, 1.0)
    bg.inputs["Strength"].default_value = 1.15
    bm_oa = (job["cell"].get("bounds_m") or [14.0, 6.0, 14.0])
    bx, by, bz = float(bm_oa[0]), float(bm_oa[1]), float(bm_oa[2])
    _add_area("OasisKeyGolden", (1.0, 0.90, 0.74), max(120.0, bx * bz * 1.4), (0.30 * bx, -0.25 * bz, 0.78 * by), (0.0, 0.15 * bz, 0.6), 2.5)
    _add_area("OasisFillCyan", (0.56, 0.85, 1.0), max(85.0, bx * bz * 1.0), (-0.32 * bx, -0.15 * bz, 0.72 * by), (0.0, 0.10 * bz, 0.5), 2.8)
    _add_area("OasisRimGolden", (1.0, 0.82, 0.56), max(70.0, bx * bz * 0.7), (0.0, 0.36 * bz, 0.74 * by), (0.0, 0.0, 0.5), 2.2)
    _add_area("OasisWarmBounce", (1.0, 0.78, 0.54), max(55.0, bx * bz * 0.45), (0.0, 0.0, 0.35 * by), (0.0, 0.0, 0.95 * by), 5.0)
else:
    _add_sun("OasisKeyGolden", (1.0, 0.90, 0.74), 3.4, (-0.55, 0.65, -0.52))
    _add_sun("OasisFillCyan", (0.56, 0.85, 1.0), 1.45, (0.68, 0.58, -0.35))
    _add_sun("OasisRimGolden", (1.0, 0.82, 0.56), 2.2, (0.35, -0.82, -0.45))

cam_data = bpy.data.cameras.new("OasisInspectCam")
cam_obj = bpy.data.objects.new("OasisInspectCam", cam_data)
cam_obj.rotation_mode = "QUATERNION"
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj


def _aim_cam(eye, target, lens_mm=50.0):
    eye_v = Vector(eye)
    tgt_v = Vector(target)
    cam_data.lens = float(lens_mm)
    cam_data.sensor_width = 36.0
    cam_obj.location = eye_v
    d = tgt_v - eye_v
    dist = max(0.05, d.length)
    cam_obj.rotation_quaternion = d.normalized().to_track_quat("-Z", "Y")
    cam_data.clip_start = max(0.005, min(0.05, dist * 0.02))
    cam_data.clip_end = max(250.0, dist * 12.0)


def _frame_box(tmin, tmax, view_offset_dir, lens_mm=50.0, fill_factor=0.80):
    b0 = Vector(tmin)
    b1 = Vector(tmax)
    target = 0.5 * (b0 + b1)
    u = Vector(view_offset_dir).normalized()
    world_up = Vector((0.0, 0.0, 1.0))
    r_axis = world_up.cross(u)
    if r_axis.length < 1e-5:
        r_axis = Vector((1.0, 0.0, 0.0))
    else:
        r_axis.normalize()
    u_axis = u.cross(r_axis).normalized()
    tan_half = 18.0 / float(lens_mm)
    eff_tan = max(0.05, tan_half * float(fill_factor))
    req_d = 0.22
    for ix in (b0.x, b1.x):
        for iy in (b0.y, b1.y):
            for iz in (b0.z, b1.z):
                delta = Vector((ix, iy, iz)) - target
                dz = delta.dot(u)
                span = max(abs(delta.dot(r_axis)), abs(delta.dot(u_axis)))
                req_d = max(req_d, dz + span / eff_tan)
    _aim_cam(target + u * req_d, target, lens_mm=lens_mm)


def _set_three_quarter_cam():
    if is_interior_cell:
        bm_oa = job["cell"].get("bounds_m") or [14.0, 6.0, 14.0]
        bx, by, bz = float(bm_oa[0]), float(bm_oa[1]), float(bm_oa[2])
        tgt = Vector((-0.03 * bx, 0.08 * bz, 0.12 * by))
        candidates = [
            Vector((0.26 * bx, -0.38 * bz, 0.62 * by)),
            Vector((-0.26 * bx, -0.38 * bz, 0.62 * by)),
            Vector((0.34 * bx, -0.24 * bz, 0.60 * by)),
            Vector((0.0, -0.40 * bz, 0.64 * by)),
        ]
        chosen = candidates[0]
        for cand in candidates:
            ray = tgt - cand
            dist = ray.length
            hit, loc, *_ = scene.ray_cast(depsgraph, cand, ray.normalized(), distance=dist * 0.45)
            if not hit:
                chosen = cand
                break
        _aim_cam(chosen, tgt, lens_mm=21.0)
    elif kind == "cell":
        _frame_box(bl_min, bl_max, (0.62, -0.72, 0.58), lens_mm=35.0, fill_factor=0.82)
    else:
        _frame_box(bl_min, bl_max, (0.58, -0.80, 0.30), lens_mm=50.0, fill_factor=0.80)


def _set_closeup_cam():
    if kind == "cell":
        wp = (job.get("cell") or {}).get("water_pool")
        if wp:
            cx, cy, cz = [float(v) for v in wp["center"]]
            sx, sy, sz = [float(v) for v in wp["size"]]
            surf_y = cy + 0.5 * sy
            eye = _oa_to_bl_pos([cx + 0.22 * sx, surf_y + 1.80, cz + 0.25 * sz])
            tgt = _oa_to_bl_pos([cx - 0.10, surf_y + 0.80, cz - 0.5 * sz - 0.65])
            _aim_cam(eye, tgt, lens_mm=30.0)
        else:
            bm_oa = (job.get("cell") or {}).get("bounds_m") or [14.0, 6.0, 14.0]
            bx, by, bz = float(bm_oa[0]), float(bm_oa[1]), float(bm_oa[2])
            _aim_cam((0.14 * bx, -0.05 * bz, 0.32 * by), (0.0, 0.34 * bz, 0.16 * by), lens_mm=32.0)
    elif kind == "actor":
        cmin = core_bl_min if core_bl_min[0] < core_bl_max[0] else bl_min
        cmax = core_bl_max if core_bl_min[0] < core_bl_max[0] else bl_max
        h = max(0.2, cmax[2] - cmin[2])
        sub_min = [cmin[0], cmin[1], cmax[2] - 0.38 * h]
        sub_max = [cmax[0], cmax[1], cmax[2] + 0.02 * h]
        if primary_rig is not None:
            pts = []
            for bn in ("Head", "Neck", "Chest", "Shoulder.L", "Shoulder.R"):
                pb = primary_rig.pose.bones.get(bn)
                if pb is not None:
                    pts.append(primary_rig.matrix_world @ pb.head)
                    if bn in ("Head", "Neck"):
                        pts.append(primary_rig.matrix_world @ pb.tail)
            if len(pts) >= 4:
                pad_xy = max(0.12, 0.11 * h)
                sub_min = [
                    min(p.x for p in pts) - pad_xy,
                    min(p.y for p in pts) - pad_xy,
                    min(p.z for p in pts) - 0.04 * h,
                ]
                sub_max = [
                    max(p.x for p in pts) + pad_xy,
                    max(p.y for p in pts) + pad_xy,
                    max(cmax[2], max(p.z for p in pts) + 0.08 * h),
                ]
        _frame_box(sub_min, sub_max, (0.38, -0.90, 0.15), lens_mm=58.0, fill_factor=0.80)
    else:
        b0, b1 = Vector(bl_min), Vector(bl_max)
        ext = b1 - b0
        ctr = 0.5 * (b0 + b1) + Vector((0.0, 0.0, 0.06 * ext.z))
        half = 0.26 * Vector((max(0.02, ext.x), max(0.02, ext.y), max(0.02, ext.z)))
        _frame_box(ctr - half, ctr + half, (0.48, -0.84, 0.24), lens_mm=55.0, fill_factor=0.82)


render_paths = job["render_paths"]

if "three_quarter" in views:
    _set_three_quarter_cam()
    scene.render.filepath = render_paths["three_quarter"]
    bpy.ops.render.render(write_still=True)

if "closeup" in views:
    _set_closeup_cam()
    scene.render.filepath = render_paths["closeup"]
    bpy.ops.render.render(write_still=True)

if "wireframe" in views:
    _set_three_quarter_cam()
    for o in scene.objects:
        if o.get("oasis_synthetic_helper"):
            o.hide_render = True

    clay_mat = _make_pbr_mat("OasisInspectClay", {"pigment_rgb": [0.87, 0.86, 0.83], "roughness": 0.72})
    wire_mat = bpy.data.materials.new(name="OasisInspectWire")
    if hasattr(wire_mat, "use_nodes") and not wire_mat.use_nodes:
        wire_mat.use_nodes = True
    wnt = wire_mat.node_tree
    wnt.nodes.clear()
    wout_n = wnt.nodes.new("ShaderNodeOutputMaterial")
    wem_n = wnt.nodes.new("ShaderNodeEmission")
    wem_n.inputs["Color"].default_value = (0.04, 0.05, 0.09, 1.0)
    wem_n.inputs["Strength"].default_value = 1.0
    wnt.links.new(wem_n.outputs["Emission"], wout_n.inputs["Surface"])

    for o in real_meshes:
        nslots = max(1, len(o.data.materials))
        o.data.materials.clear()
        for _ in range(nslots):
            o.data.materials.append(clay_mat)
        o.data.materials.append(wire_mat)
        wmod = o.modifiers.new(name="OasisInspectWireframe", type="WIREFRAME")
        wmod.use_replace = False
        wmod.thickness = max(0.002, min(0.012, max(0.1, float(o.dimensions.length)) * 0.0012)) if kind == "cell" else 0.003
        wmod.use_even_offset = False
        wmod.use_boundary = True
        wmod.material_offset = nslots

    scene.render.filepath = render_paths["wireframe"]
    bpy.ops.render.render(write_still=True)
'''


def _slugify(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("_") or "target"


def _normalize_views(views: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for raw in views:
        v = str(raw or "").strip().lower().replace("-", "_")
        if not v:
            continue
        if v not in VALID_VIEWS:
            raise ValueError(f"Unsupported inspection view '{raw}'; expected subset of {VALID_VIEWS}")
        if v not in out:
            out.append(v)
    return tuple(out)


def _validate_resolution(resolution: int) -> int:
    res = int(resolution)
    if res < 64 or res > 4096:
        raise ValueError(f"resolution must be between 64 and 4096, got {resolution}")
    return res


def _resolve_blender_exe() -> Path:
    snap_cand = Path("/snap/bin/blender")
    dcc = forge3d.detect_dcc_executable()
    if dcc is not None and dcc.is_file():
        return dcc
    if snap_cand.is_file():
        return snap_cand
    raise FileNotFoundError("Blender executable not found (/snap/bin/blender or PATH)")


def _stage_for_snap(src: Path, stage_dir: Path) -> str:
    resolved = src.resolve()
    try:
        if resolved.is_relative_to(ROOT_DIR) or resolved.is_relative_to(Path.home()):
            return str(resolved)
    except ValueError:
        pass
    stage_dir.mkdir(parents=True, exist_ok=True)
    dst = stage_dir / f"{uuid.uuid4().hex[:8]}_{resolved.name}"
    shutil.copy2(resolved, dst)
    return str(dst)


def _validate_glb_file(glb_path: Path | str) -> Path:
    p = Path(glb_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"GLB file not found: {p}")
    if p.suffix.lower() != ".glb":
        raise ValueError(f"Expected a .glb file, got: {p}")
    head = p.read_bytes()[:12]
    if len(head) < 12 or head[:4] != b"glTF":
        raise ValueError(f"Invalid glTF binary header in: {p}")
    return p


def _f(val: Any, default: float) -> float:
    return float(val) if val is not None else float(default)


def _extract_parts_specs(parts_map: Any, resolve_vfs_fn, stage_dir: Path) -> list[dict[str, Any]]:
    if not isinstance(parts_map, dict) or not parts_map:
        return []
    specs: list[dict[str, Any]] = []
    for pname, pcfg in parts_map.items():
        if not isinstance(pcfg, dict):
            continue
        diff_vp = pcfg.get("diffuse_map")
        diff_disk = resolve_vfs_fn(diff_vp) if isinstance(diff_vp, str) and diff_vp else None
        norm_vp = pcfg.get("normal_map")
        norm_disk = resolve_vfs_fn(norm_vp) if isinstance(norm_vp, str) and norm_vp else None
        em_vp = pcfg.get("emissive_map")
        em_disk = resolve_vfs_fn(em_vp) if isinstance(em_vp, str) and em_vp else None
        rgb = pcfg.get("pigment_rgb")
        specs.append({
            "name": str(pname),
            "pigment_rgb": [float(c) for c in rgb[:3]] if isinstance(rgb, list) and len(rgb) >= 3 else [0.76, 0.78, 0.82],
            "roughness": _f(pcfg.get("finish_roughness"), 0.48),
            "diffuse_path": _stage_for_snap(diff_disk, stage_dir) if diff_disk and diff_disk.is_file() else None,
            "normal_path": _stage_for_snap(norm_disk, stage_dir) if norm_disk and norm_disk.is_file() else None,
            "emissive_path": _stage_for_snap(em_disk, stage_dir) if em_disk and em_disk.is_file() else None,
            "tint_diffuse": True,
        })
    return specs


def _resolve_pose_frame0(
    pose: str | None,
    skel_def: dict[str, Any],
    oasis_routes: Any,
    records_by_id: dict[str, dict[str, Any]],
    *,
    strict: bool,
) -> dict[str, dict[str, Any]]:
    if not pose or not str(pose).strip():
        return {}
    raw = str(pose).strip()
    if not strict and raw in ("standing", "idle", "default"):
        raw = "idle_breathe"

    candidates = [raw]
    if raw == "sitting_poolside":
        candidates.append("sit_poolside")
    elif raw == "sit_poolside":
        candidates.append("sitting_poolside")

    anim_disk: Path | None = None
    inline_tracks: dict[str, list[dict[str, Any]]] | None = None

    for cand in candidates:
        vpaths = []
        if cand.endswith(".glb"):
            vpaths.append(cand.lstrip("/") if "/" in cand else f"animations/{cand}")
        else:
            vpaths.append(f"animations/{cand}.glb")
        for vp in vpaths:
            try:
                dp = oasis_routes._resolve_vfs_file(vp)
            except ValueError:
                dp = None
            if dp is not None and dp.is_file():
                anim_disk = dp
                break
        if anim_disk is not None:
            break

        for rec in records_by_id.values():
            if rec.get("record_type") != "Animation" or rec.get("deleted"):
                continue
            eid = str(rec.get("editor_id") or "")
            rdata = rec.get("data") or {}
            cname = str(rdata.get("clip_name") or "")
            if cand in (eid, cname) or eid.endswith(f":{cand}") or eid.endswith(f":anim_{cand}"):
                cpath = str(rdata.get("clip_path") or f"animations/{cname or cand}.glb")
                try:
                    dp = oasis_routes._resolve_vfs_file(cpath)
                except ValueError:
                    dp = None
                if dp is not None and dp.is_file():
                    anim_disk = dp
                    break
                if isinstance(rdata.get("tracks"), dict) and rdata["tracks"]:
                    inline_tracks = anim_io.normalize_tracks_payload(rdata["tracks"], skel_def)
                    break
        if anim_disk is not None or inline_tracks is not None:
            break

    if anim_disk is not None:
        _dur, _loop, tracks = anim_io.parse_animation_glb_bytes(anim_disk.read_bytes(), skel_def)
    elif inline_tracks is not None:
        tracks = inline_tracks
    else:
        if strict:
            raise FileNotFoundError(f"Animation pose '{pose}' not found in VFS or Animation records")
        return {}

    frame0: dict[str, dict[str, Any]] = {}
    for bname, kfs in tracks.items():
        if not kfs:
            continue
        kf = kfs[0]
        rq = kf.get("rot_quat")
        if not (isinstance(rq, list) and len(rq) == 4):
            rq = anim_io.quat_from_euler_xyz_deg(kf.get("rot_deg") or [0.0, 0.0, 0.0])
        frame0[bname] = {
            "rot_quat": [float(c) for c in rq],
            "pos_offset": [float(c) for c in (kf.get("pos_offset") or [0.0, 0.0, 0.0])[:3]],
        }
    return frame0


def _collect_outfit_ids(raw_outfit: Any, extra_apparel: Sequence[str]) -> list[str]:
    ids: list[str] = []
    if isinstance(raw_outfit, str) and raw_outfit.strip():
        ids.append(raw_outfit.strip())
    elif isinstance(raw_outfit, (list, tuple)):
        for it in raw_outfit:
            if isinstance(it, str) and it.strip():
                ids.append(it.strip())
            elif isinstance(it, dict) and isinstance(it.get("item") or it.get("base"), str):
                ids.append(str(it.get("item") or it.get("base")).strip())
    elif isinstance(raw_outfit, dict):
        for val in raw_outfit.values():
            if isinstance(val, str) and val.strip():
                ids.append(val.strip())
    for app in extra_apparel:
        s = str(app or "").strip()
        if s and s not in ids:
            ids.append(s)
    return ids


def _resolve_apparel_worn_vpath(item_rec: dict[str, Any], resolve_vfs_fn) -> str:
    eid = str(item_rec.get("editor_id") or "")
    idata = item_rec.get("data") or {}
    worn_vp = idata.get("worn_mesh_path")
    if isinstance(worn_vp, str) and worn_vp.strip():
        return worn_vp.strip()
    mesh_vp = str(idata.get("mesh_path") or "").strip()
    if mesh_vp.endswith("_folded.glb"):
        unfolded = mesh_vp[: -len("_folded.glb")] + ".glb"
        if resolve_vfs_fn(unfolded) is not None:
            return unfolded
    if not mesh_vp:
        raise ValueError(f"Apparel Item '{eid}' has neither worn_mesh_path nor mesh_path")
    return mesh_vp


def _build_actor_spec(
    actor_rec: dict[str, Any],
    oasis_routes: Any,
    records_by_id: dict[str, dict[str, Any]],
    stage_dir: Path,
    *,
    pose: str | None,
    pose_strict: bool,
    extra_apparel: Sequence[str] = (),
    morphs_override: dict[str, float] | None = None,
) -> dict[str, Any]:
    adata = actor_rec.get("data") or {}
    eid = str(actor_rec.get("editor_id") or "actor")
    skel_vp = str(adata.get("skeleton_path") or "meshes/actors/humanoid/skeleton.glb")
    skel_def = anim_io.load_skeleton_def(oasis_routes._resolve_vfs_file, skel_vp)
    bones = skel_def.get("bones") or []
    if not bones:
        raise ValueError(f"Actor '{eid}' skeleton '{skel_vp}' contains no bones")

    body_meshes = adata.get("body_meshes") or {}
    if not isinstance(body_meshes, dict) or not body_meshes:
        raise ValueError(f"Actor '{eid}' has no data.body_meshes")

    body_parts = adata.get("body_parts") if isinstance(adata.get("body_parts"), dict) else {}
    body_default = body_parts.get("body") if isinstance(body_parts.get("body"), dict) else {}
    skin_vp = adata.get("skin_albedo_path")
    skin_disk = oasis_routes._resolve_vfs_file(skin_vp) if isinstance(skin_vp, str) and skin_vp else None
    staged_skin = _stage_for_snap(skin_disk, stage_dir) if skin_disk and skin_disk.is_file() else None
    skin_norm_vp = adata.get("skin_normal_path")
    skin_norm_disk = oasis_routes._resolve_vfs_file(skin_norm_vp) if isinstance(skin_norm_vp, str) and skin_norm_vp else None
    staged_skin_norm = _stage_for_snap(skin_norm_disk, stage_dir) if skin_norm_disk and skin_norm_disk.is_file() else None

    slots: list[dict[str, Any]] = []
    for slot_name, mesh_vp in sorted(body_meshes.items()):
        if not isinstance(mesh_vp, str) or not mesh_vp.strip():
            continue
        mesh_disk = oasis_routes._resolve_vfs_file(mesh_vp)
        if mesh_disk is None or not mesh_disk.is_file():
            raise FileNotFoundError(f"Actor '{eid}' slot '{slot_name}' VFS mesh missing: {mesh_vp}")

        pcfg = body_parts.get(slot_name) if isinstance(body_parts.get(slot_name), dict) else {}
        diff_vp = pcfg.get("diffuse_map")
        diff_disk = oasis_routes._resolve_vfs_file(diff_vp) if isinstance(diff_vp, str) and diff_vp else None
        norm_vp = pcfg.get("normal_map")
        norm_disk = oasis_routes._resolve_vfs_file(norm_vp) if isinstance(norm_vp, str) and norm_vp else None
        em_vp = pcfg.get("emissive_map")
        em_disk = oasis_routes._resolve_vfs_file(em_vp) if isinstance(em_vp, str) and em_vp else None
        is_wing_part = (
            slot_name == "wings"
            or (
                slot_name == "back"
                and (
                    "Ex" in (pcfg.get("material_mg") or {})
                    or "Ex" in (pcfg.get("surface_coat_mg") or {})
                    or "wing" in mesh_vp.lower()
                )
            )
        )
        if is_wing_part:
            raw_rgb = pcfg.get("pigment_rgb") or [1.0, 0.86, 0.96]
            part_spec = {
                "name": slot_name,
                "pigment_rgb": [float(c) for c in raw_rgb[:3]],
                "roughness": _f(pcfg.get("finish_roughness"), 0.28),
                "alpha": 0.42,
                "transmission": 0.35,
                "double_sided": True,
                "diffuse_path": _stage_for_snap(diff_disk, stage_dir) if diff_disk and diff_disk.is_file() else None,
                "normal_path": _stage_for_snap(norm_disk, stage_dir) if norm_disk and norm_disk.is_file() else None,
                "emissive_path": _stage_for_snap(em_disk, stage_dir) if em_disk and em_disk.is_file() else None,
                "emission_rgb": [1.0, 0.55, 0.86],
                "emission_strength": 1.15,
                "tint_diffuse": True,
            }
        else:
            use_skin = diff_disk is None and (slot_name in _SKIN_SLOTS or slot_name not in body_parts)
            raw_rgb = pcfg.get("pigment_rgb") or (body_default.get("pigment_rgb") if use_skin else None) or [0.88, 0.84, 0.82]
            rough = _f(pcfg.get("finish_roughness"), _f(body_default.get("finish_roughness"), 0.42))
            part_spec = {
                "name": slot_name,
                "pigment_rgb": [float(c) for c in raw_rgb[:3]],
                "roughness": rough,
                "diffuse_path": (
                    _stage_for_snap(diff_disk, stage_dir)
                    if diff_disk and diff_disk.is_file()
                    else (staged_skin if use_skin else None)
                ),
                "normal_path": (
                    _stage_for_snap(norm_disk, stage_dir)
                    if norm_disk and norm_disk.is_file()
                    else (staged_skin_norm if use_skin else None)
                ),
                "emissive_path": _stage_for_snap(em_disk, stage_dir) if em_disk and em_disk.is_file() else None,
                "tint_diffuse": True,
            }
        slots.append({
            "slot": slot_name,
            "glb_path": _stage_for_snap(mesh_disk, stage_dir),
            "parts": [part_spec],
        })

    for app_id in _collect_outfit_ids(adata.get("starting_outfit"), extra_apparel):
        item_rec = records_by_id.get(app_id) or oasis_routes.inspect_form_detailed(app_id)
        worn_vp = _resolve_apparel_worn_vpath(item_rec, oasis_routes._resolve_vfs_file)
        worn_disk = oasis_routes._resolve_vfs_file(worn_vp)
        if worn_disk is None or not worn_disk.is_file():
            raise FileNotFoundError(f"Apparel '{app_id}' VFS mesh missing: {worn_vp}")
        idata = item_rec.get("data") or {}
        app_parts = _extract_parts_specs(idata.get("parts"), oasis_routes._resolve_vfs_file, stage_dir)
        slots.append({
            "slot": f"apparel_{_slugify(app_id)}",
            "glb_path": _stage_for_snap(worn_disk, stage_dir),
            "parts": app_parts,
        })

    base_morphs = adata.get("body_morphs") if isinstance(adata.get("body_morphs"), dict) else {}
    raw_morphs = {**base_morphs, **morphs_override} if isinstance(morphs_override, dict) else base_morphs
    morphs = {str(k): float(v) for k, v in raw_morphs.items()} if isinstance(raw_morphs, dict) else {}
    pose_frame0 = _resolve_pose_frame0(pose, skel_def, oasis_routes, records_by_id, strict=pose_strict)

    return {
        "bones": bones,
        "slots": slots,
        "body_morphs": morphs,
        "pose_frame0": pose_frame0,
    }


def _build_prop_spec(rec: dict[str, Any], oasis_routes: Any, stage_dir: Path) -> dict[str, Any]:
    eid = str(rec.get("editor_id") or "prop")
    rdata = rec.get("data") or {}
    mesh_vp = str(rdata.get("mesh_path") or "").strip()
    if not mesh_vp:
        raise ValueError(f"Record '{eid}' ({rec.get('record_type')}) has no data.mesh_path")
    mesh_disk = oasis_routes._resolve_vfs_file(mesh_vp)
    if mesh_disk is None or not mesh_disk.is_file():
        raise FileNotFoundError(f"Record '{eid}' VFS mesh not found: {mesh_vp}")
    return {
        "glb_path": _stage_for_snap(mesh_disk, stage_dir),
        "parts": _extract_parts_specs(rdata.get("parts"), oasis_routes._resolve_vfs_file, stage_dir),
    }


def _build_cell_spec(cell_rec: dict[str, Any], oasis_routes: Any, records_by_id: dict[str, dict[str, Any]], stage_dir: Path) -> dict[str, Any]:
    cdata = cell_rec.get("data") or {}
    placed_props: list[dict[str, Any]] = []
    placed_actors: list[dict[str, Any]] = []
    placed_lights: list[dict[str, Any]] = []

    for pr in cdata.get("placed_refs") or []:
        if not isinstance(pr, dict) or pr.get("disabled"):
            continue
        base_id = str(pr.get("base") or "").strip()
        if not base_id:
            continue
        base_rec = records_by_id.get(base_id)
        if base_rec is None or base_rec.get("deleted"):
            continue
        rtype = str(base_rec.get("record_type") or "")
        ref_id = str(pr.get("ref_id") or base_id)
        pos = [float(x) for x in (pr.get("position") or [0.0, 0.0, 0.0])[:3]]
        rot = [float(x) for x in (pr.get("rotation_deg") or [0.0, 0.0, 0.0])[:3]]
        scl = pr.get("scale", 1.0)

        if rtype in ("Object", "Item", "Prefab", "Monster"):
            bdata = base_rec.get("data") or {}
            if not bdata.get("mesh_path"):
                continue
            placed_props.append({
                "ref_id": ref_id,
                "position": pos,
                "rotation_deg": rot,
                "scale": scl,
                "prop": _build_prop_spec(base_rec, oasis_routes, stage_dir),
            })
        elif rtype == "Actor":
            ref_morphs = pr.get("body_morphs") if isinstance(pr.get("body_morphs"), dict) else None
            ref_posture = str(pr.get("posture") or (base_rec.get("data") or {}).get("mind", {}).get("default_posture") or "")
            placed_actors.append({
                "ref_id": ref_id,
                "position": pos,
                "rotation_deg": rot,
                "scale": scl,
                "actor": _build_actor_spec(
                    base_rec,
                    oasis_routes,
                    records_by_id,
                    stage_dir,
                    pose=ref_posture or None,
                    pose_strict=False,
                    morphs_override=ref_morphs,
                ),
            })
        elif rtype == "Light":
            ldata = base_rec.get("data") or {}
            raw_c = [float(x) for x in (ldata.get("color_rgb") or [255.0, 240.0, 220.0])[:3]]
            max_c = max(raw_c) if raw_c else 1.0
            norm_c = [c / 255.0 for c in raw_c] if max_c > 1.05 else raw_c
            eoff = [float(x) for x in (ldata.get("emit_offset") or [0.0, 0.0, 0.0])[:3]]
            lumen = _f(ldata.get("lumen_fade"), 12.0)
            placed_lights.append({
                "ref_id": ref_id,
                "position": [pos[i] + eoff[i] for i in range(3)],
                "color_rgb": norm_c,
                "energy_w": max(15.0, min(400.0, lumen * 8.0)),
                "radius_m": _f(ldata.get("source_radius_m"), 0.25),
            })

    wp_spec: dict[str, Any] | None = None
    wp = cdata.get("water_pool")
    if isinstance(wp, dict) and wp.get("center") and wp.get("size"):
        cx, cy, cz = [float(v) for v in wp["center"][:3]]
        sx, sy, sz = [float(v) for v in wp["size"][:3]]
        fill = _f(wp.get("initial_fill"), 1.0)
        surf_y = (cy - 0.5 * sy) + sy * fill - 0.02
        flora_props: list[dict[str, Any]] = []
        raw_flora = wp.get("floating_flora")
        flora_items = list(raw_flora.values()) if isinstance(raw_flora, dict) and not raw_flora.get("mesh_path") else (
            [raw_flora] if isinstance(raw_flora, dict) else (list(raw_flora) if isinstance(raw_flora, list) else [])
        )
        for idx, entry in enumerate(flora_items):
            f_prop: dict[str, Any] | None = None
            f_pos = [cx, surf_y, cz]
            f_rot = [0.0, float((idx * 67) % 360), 0.0]
            f_scl: Any = 1.0
            if isinstance(entry, str) and entry.strip():
                s = entry.strip()
                if s.endswith(".glb"):
                    fd = oasis_routes._resolve_vfs_file(s)
                    if fd and fd.is_file():
                        f_prop = {"glb_path": _stage_for_snap(fd, stage_dir), "parts": []}
                elif s in records_by_id:
                    f_prop = _build_prop_spec(records_by_id[s], oasis_routes, stage_dir)
            elif isinstance(entry, dict):
                mvp = entry.get("mesh_path")
                bid = entry.get("base") or entry.get("form") or entry.get("editor_id")
                if isinstance(mvp, str) and mvp.strip():
                    fd = oasis_routes._resolve_vfs_file(mvp.strip())
                    if fd and fd.is_file():
                        f_prop = {
                            "glb_path": _stage_for_snap(fd, stage_dir),
                            "parts": _extract_parts_specs(entry.get("parts"), oasis_routes._resolve_vfs_file, stage_dir),
                        }
                elif isinstance(bid, str) and bid.strip() in records_by_id:
                    f_prop = _build_prop_spec(records_by_id[bid.strip()], oasis_routes, stage_dir)
                raw_p = entry.get("position") or entry.get("offset")
                if isinstance(raw_p, list) and len(raw_p) == 2:
                    f_pos = [cx + float(raw_p[0]), surf_y, cz + float(raw_p[1])]
                elif isinstance(raw_p, list) and len(raw_p) >= 3:
                    f_pos = [float(raw_p[0]), float(raw_p[1]), float(raw_p[2])]
                if isinstance(entry.get("rotation_deg"), list) and len(entry["rotation_deg"]) >= 3:
                    f_rot = [float(x) for x in entry["rotation_deg"][:3]]
                elif entry.get("yaw_deg") is not None:
                    f_rot = [0.0, float(entry["yaw_deg"]), 0.0]
                if entry.get("scale") is not None:
                    f_scl = entry["scale"]
            if f_prop is not None:
                flora_props.append({"idx": idx, "position": f_pos, "rotation_deg": f_rot, "scale": f_scl, "prop": f_prop})

        wp_spec = {
            "center": [cx, cy, cz],
            "size": [sx, sy, sz],
            "initial_fill": fill,
            "flora_props": flora_props,
        }

    return {
        "interior": bool(cdata.get("interior", True)),
        "bounds_m": [float(x) for x in (cdata.get("bounds_m") or [14.0, 6.0, 14.0])[:3]],
        "placed_props": placed_props,
        "placed_actors": placed_actors,
        "placed_lights": placed_lights,
        "water_pool": wp_spec,
    }


def _execute_blender_inspection(
    *,
    target_label: str,
    job_payload: dict[str, Any],
    views: tuple[str, ...],
    out_dir: Path,
    resolution: int,
    run_dir: Path,
    write_audit_json: bool = True,
) -> dict[str, Any]:
    blender_exe = _resolve_blender_exe()
    out_dir_resolved = out_dir.expanduser().resolve()
    out_dir_resolved.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)

    try:
        snap_accessible_out = out_dir_resolved.is_relative_to(ROOT_DIR) or out_dir_resolved.is_relative_to(Path.home())
    except ValueError:
        snap_accessible_out = False

    work_out = out_dir_resolved if snap_accessible_out else (run_dir / "out")
    work_out.mkdir(parents=True, exist_ok=True)

    audit_work_path = work_out / "audit.json"
    render_work_paths = {v: str(work_out / f"{v}.png") for v in views}

    full_job = {
        **job_payload,
        "blender_pkg_dir": str((PACKAGES_DIR / "oasis" / "blender").resolve()),
        "views": list(views),
        "resolution": resolution,
        "audit_out_path": str(audit_work_path),
        "render_paths": render_work_paths,
    }

    script_path = run_dir / "inspect_runner.py"
    job_path = run_dir / "inspect_job.json"
    script_path.write_text(_BLENDER_RUNNER_PY, encoding="utf-8")
    job_path.write_text(json.dumps(full_job), encoding="utf-8")

    try:
        proc = subprocess.run(
            [
                str(blender_exe),
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python",
                str(script_path),
                "--",
                str(job_path),
            ],
            cwd=str(ROOT_DIR),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=240,
        )
        if proc.returncode != 0 or not audit_work_path.is_file():
            tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-3000:]
            raise RuntimeError(f"Blender inspection failed (exit {proc.returncode}) for '{target_label}': {tail}")

        audit_data: dict[str, Any] = json.loads(audit_work_path.read_text(encoding="utf-8"))
        final_renders: dict[str, str] = {}

        if not snap_accessible_out:
            if write_audit_json:
                shutil.copy2(audit_work_path, out_dir_resolved / "audit.json")
            for v in views:
                src_png = Path(render_work_paths[v])
                dst_png = out_dir_resolved / f"{v}.png"
                if not src_png.is_file():
                    raise RuntimeError(f"Blender did not produce expected view '{v}.png'")
                shutil.copy2(src_png, dst_png)
                final_renders[v] = str(dst_png)
        else:
            if not write_audit_json:
                audit_work_path.unlink(missing_ok=True)
            for v in views:
                dst_png = out_dir_resolved / f"{v}.png"
                final_renders[v] = str(dst_png)

        for v, p_str in final_renders.items():
            fp = Path(p_str)
            if not fp.is_file() or fp.stat().st_size <= len(_PNG_SIG) or fp.read_bytes()[:8] != _PNG_SIG:
                raise RuntimeError(f"Rendered PNG for view '{v}' is missing or invalid: {fp}")

        return {
            "ok": True,
            "target": target_label,
            "out_dir": str(out_dir_resolved),
            "renders": final_renders,
            "audit": audit_data,
        }
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def audit_glb_geometry(glb_path: Path | str) -> dict[str, Any]:
    """Run headless Blender bmesh topology audit on a standalone .glb without rendering views."""
    src = _validate_glb_file(glb_path)
    run_dir = SCRATCH_DIR / "inspection" / f"_run_{uuid.uuid4().hex[:10]}"
    staged_glb = _stage_for_snap(src, run_dir / "stage")
    res = _execute_blender_inspection(
        target_label=str(src),
        job_payload={"kind": "glb", "glb_path": staged_glb},
        views=(),
        out_dir=run_dir / "audit_tmp",
        resolution=256,
        run_dir=run_dir,
        write_audit_json=False,
    )
    return res["audit"]


def render_glb_inspection(
    glb_path: Path | str,
    views: Sequence[str] = VALID_VIEWS,
    out_dir: Path | None = None,
    resolution: int = 1024,
) -> dict[str, Any]:
    """Audit bmesh topology and render multi-view + clay/wireframe PNGs for a standalone .glb."""
    src = _validate_glb_file(glb_path)
    norm_views = _normalize_views(views)
    res_px = _validate_resolution(resolution)
    target_out = Path(out_dir) if out_dir is not None else (SCRATCH_DIR / "inspection" / _slugify(src.stem))
    run_dir = SCRATCH_DIR / "inspection" / f"_run_{uuid.uuid4().hex[:10]}"
    staged_glb = _stage_for_snap(src, run_dir / "stage")
    return _execute_blender_inspection(
        target_label=str(src),
        job_payload={"kind": "glb", "glb_path": staged_glb},
        views=norm_views,
        out_dir=target_out,
        resolution=res_px,
        run_dir=run_dir,
    )


def render_form_inspection(
    form_id: str,
    views: Sequence[str] = VALID_VIEWS,
    out_dir: Path | None = None,
    pose: str | None = None,
    resolution: int = 1024,
    extra_apparel: Sequence[str] = (),
) -> dict[str, Any]:
    """Assemble an Oasis Form (Actor, Object/Item/Prefab/Monster, or Cell), audit bmesh topology, and render views."""
    from oasis.routes import oasis as oasis_routes

    fid = str(form_id or "").strip()
    if not fid:
        raise ValueError("form_id must be non-empty")
    norm_views = _normalize_views(views)
    res_px = _validate_resolution(resolution)

    rec = oasis_routes.inspect_form_detailed(fid)
    eid = str(rec.get("editor_id") or fid)
    rtype = str(rec.get("record_type") or "")
    target_out = Path(out_dir) if out_dir is not None else (SCRATCH_DIR / "inspection" / _slugify(eid))
    run_dir = SCRATCH_DIR / "inspection" / f"_run_{uuid.uuid4().hex[:10]}"
    stage_dir = run_dir / "stage"

    payload = oasis_routes._read_opak_payload()
    records_by_id = {
        str(r.get("editor_id")): r
        for r in (payload.get("records") or [])
        if isinstance(r, dict) and r.get("editor_id") and not r.get("deleted")
    }
    records_by_id[eid] = rec

    if rtype == "Actor":
        job_payload: dict[str, Any] = {
            "kind": "actor",
            "actor": _build_actor_spec(
                rec,
                oasis_routes,
                records_by_id,
                stage_dir,
                pose=pose,
                pose_strict=bool(pose and str(pose).strip()),
                extra_apparel=extra_apparel,
            ),
        }
    elif rtype in ("Object", "Item", "Prefab", "Monster"):
        job_payload = {
            "kind": "prop",
            "prop": _build_prop_spec(rec, oasis_routes, stage_dir),
        }
    elif rtype == "Cell":
        job_payload = {
            "kind": "cell",
            "cell": _build_cell_spec(rec, oasis_routes, records_by_id, stage_dir),
        }
    else:
        raise ValueError(f"Record '{eid}' ({rtype}) has no inspectable 3D mesh geometry")

    return _execute_blender_inspection(
        target_label=eid,
        job_payload=job_payload,
        views=norm_views,
        out_dir=target_out,
        resolution=res_px,
        run_dir=run_dir,
    )


def render_scratch_actor_inspection(
    actor_rec: dict[str, Any],
    vfs_overrides: dict[str, Path | str],
    *,
    pose: str | None = None,
    morphs_override: dict[str, float] | None = None,
    extra_apparel_recs: Sequence[dict[str, Any]] = (),
    views: Sequence[str] = VALID_VIEWS,
    out_dir: Path | None = None,
    resolution: int = 768,
) -> dict[str, Any]:
    """Render an in-memory Actor record using scratch VFS overrides without mutating plugins."""
    from oasis.routes import oasis as oasis_routes

    norm_views = _normalize_views(views)
    res_px = _validate_resolution(resolution)
    eid = str(actor_rec.get("editor_id") or "scratch_actor")
    target_out = Path(out_dir) if out_dir is not None else (SCRATCH_DIR / "inspection" / _slugify(eid))
    run_dir = SCRATCH_DIR / "inspection" / f"_run_{uuid.uuid4().hex[:10]}"
    stage_dir = run_dir / "stage"

    norm_overrides: dict[str, Path] = {
        str(k).replace("\\", "/").lstrip("/"): Path(v)
        for k, v in (vfs_overrides or {}).items()
    }

    class _OverrideRoutes:
        def _resolve_vfs_file(self, vpath: str | None) -> Path | None:
            if not vpath:
                return None
            key = str(vpath).replace("\\", "/").lstrip("/")
            if key in norm_overrides:
                return norm_overrides[key]
            return oasis_routes._resolve_vfs_file(vpath)

        def __getattr__(self, name: str) -> Any:
            return getattr(oasis_routes, name)

    payload = oasis_routes._read_opak_payload()
    records_by_id = {
        str(r.get("editor_id")): r
        for r in (payload.get("records") or [])
        if isinstance(r, dict) and r.get("editor_id") and not r.get("deleted")
    }
    records_by_id[eid] = actor_rec

    extra_apparel_ids: list[str] = []
    for app_rec in extra_apparel_recs or ():
        if isinstance(app_rec, dict) and app_rec.get("editor_id"):
            aeid = str(app_rec["editor_id"])
            records_by_id[aeid] = app_rec
            extra_apparel_ids.append(aeid)
        elif isinstance(app_rec, str) and app_rec.strip():
            extra_apparel_ids.append(app_rec.strip())

    job_payload: dict[str, Any] = {
        "kind": "actor",
        "actor": _build_actor_spec(
            actor_rec,
            _OverrideRoutes(),
            records_by_id,
            stage_dir,
            pose=pose,
            pose_strict=bool(pose and str(pose).strip()),
            extra_apparel=extra_apparel_ids,
            morphs_override=morphs_override,
        ),
    }
    return _execute_blender_inspection(
        target_label=eid,
        job_payload=job_payload,
        views=norm_views,
        out_dir=target_out,
        resolution=res_px,
        run_dir=run_dir,
    )
