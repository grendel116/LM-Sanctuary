"""Sanitize raw Meshy GLBs in headless Blender for Oasis 0/0/0 topology audits.

Usage (run from data/tmp/scratch/ so Snap Blender can access paths):
    blender --background --python packages/oasis/blender/sanitize_meshy.py -- \
        --in data/tmp/scratch/raw/prop_raw.glb \
        --out data/tmp/scratch/prop_clean.glb \
        [--height 1.2 | --dimensions 0.8,0.8,1.2] \
        [--merge-dist 0.0005] [--skip-ground] [--audit-json out.json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def _parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description="Sanitize a raw Meshy GLB for Oasis.")
    p.add_argument("--in", dest="in_path", required=True, help="Input raw GLB path.")
    p.add_argument("--out", dest="out_path", required=True, help="Output sanitized GLB path.")
    p.add_argument("--height", type=float, default=None, help="Uniformly scale mesh to target Z height (m).")
    p.add_argument(
        "--dimensions",
        type=str,
        default=None,
        help="Target X,Y,Z bounding dimensions in meters (e.g. '0.8,0.8,1.2').",
    )
    p.add_argument("--merge-dist", type=float, default=0.0005, help="Vertex weld distance in meters.")
    p.add_argument("--skip-ground", action="store_true", help="Do not recenter X/Y or ground min Z to 0.")
    p.add_argument("--audit-json", type=str, default=None, help="Optional JSON path to write audit metrics.")
    return p.parse_args(argv)


def _world_bbox(mesh_objs: list[bpy.types.Object]) -> tuple[Vector, Vector]:
    mins = Vector((float("inf"), float("inf"), float("inf")))
    maxs = Vector((float("-inf"), float("-inf"), float("-inf")))
    for obj in mesh_objs:
        for corner in obj.bound_box:
            w = obj.matrix_world @ Vector(corner)
            mins.x, mins.y, mins.z = min(mins.x, w.x), min(mins.y, w.y), min(mins.z, w.z)
            maxs.x, maxs.y, maxs.z = max(maxs.x, w.x), max(maxs.y, w.y), max(maxs.z, w.z)
    return mins, maxs


def _drop_tiny_islands(bm: bmesh.types.BMesh, min_faces: int = 24) -> None:
    visited = set()
    kill = []
    for f in bm.faces:
        if f in visited:
            continue
        comp = []
        stack = [f]
        visited.add(f)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                for nf in e.link_faces:
                    if nf not in visited:
                        visited.add(nf)
                        stack.append(nf)
        if len(comp) < min_faces:
            kill.extend(comp)
    if kill:
        bmesh.ops.delete(bm, geom=kill, context="FACES")


def _shell_signed_volume(faces: list[bmesh.types.BMFace]) -> float:
    vol = 0.0
    for f in faces:
        vs = f.verts
        if len(vs) < 3:
            continue
        v0 = vs[0].co
        for i in range(1, len(vs) - 1):
            vol += v0.dot(vs[i].co.cross(vs[i + 1].co))
    return vol / 6.0


def _fix_visible_backfaces(bm: bmesh.types.BMesh, num_dirs: int = 64) -> int:
    """Cast exterior Fibonacci-sphere rays onto a BVHTree to catch and fix inward-facing outer sheets
    (e.g. hollow double-walled Meshy hair canopies) that pass whole-shell signed_volume checks
    but get culled into holes by wgpu::Face::Back.
    """
    bm.normal_update()
    bm.faces.ensure_lookup_table()
    if not bm.faces:
        return 0

    bvh = BVHTree.FromBMesh(bm)
    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    center = Vector(((min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5, (min(zs) + max(zs)) * 0.5))
    radius = max(0.05, max((v.co - center).length for v in bm.verts)) * 2.5

    # Generate evenly distributed exterior ray directions
    golden = math.pi * (3.0 - math.sqrt(5.0))
    dirs = []
    for i in range(num_dirs):
        y = 1.0 - (i / float(max(1, num_dirs - 1))) * 2.0
        r = math.sqrt(max(0.0, 1.0 - y * y))
        theta = golden * i
        dirs.append(Vector((math.cos(theta) * r, y, math.sin(theta) * r)).normalized())

    # Vote outward/inward visibility per face using both sphere rays & face-centroid exterior checks
    out_votes = [0] * len(bm.faces)
    in_votes = [0] * len(bm.faces)
    for d in dirs:
        origin = center + d * radius
        ray_dir = -d
        loc, norm, fi, _ = bvh.ray_cast(origin, ray_dir)
        if fi is not None and 0 <= fi < len(bm.faces):
            if norm.dot(-ray_dir) >= 0.0:
                out_votes[fi] += 1
            else:
                in_votes[fi] += 1

    # Direct per-face exterior line-of-sight test from every face centroid along +normal & -normal
    bad_faces = []
    for i, f in enumerate(bm.faces):
        fc = f.calc_center_median()
        fn = f.normal
        if fn.length < 1e-6:
            continue
        eps = 5e-4
        hit_pos = bvh.ray_cast(fc + fn * eps, fn, radius * 2.0)[2] is not None
        hit_neg = bvh.ray_cast(fc - fn * eps, -fn, radius * 2.0)[2] is not None
        # If the negative side sees empty sky while the positive side hits geometry inside the mesh -> inverted!
        if (hit_pos and not hit_neg) or (in_votes[i] > out_votes[i]):
            bad_faces.append(f)

    if not bad_faces:
        return 0

    # Flip disconnected islands that are predominantly inverted; duplicate-and-flip thin double-sided sheets
    visited = set()
    flipped_count = 0
    bad_set = set(bad_faces)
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
        bad_in_comp = [cf for cf in comp if cf in bad_set]
        if len(bad_in_comp) > len(comp) * 0.55:
            bmesh.ops.reverse_faces(bm, faces=comp)
            flipped_count += len(comp)
        elif bad_in_comp:
            # Isolated inward patch on a mostly-outward shell: flip it outward so CullMode::Back keeps it solid
            bmesh.ops.reverse_faces(bm, faces=bad_in_comp)
            flipped_count += len(bad_in_comp)

    bm.normal_update()
    return flipped_count


def _ensure_outward_winding(bm: bmesh.types.BMesh) -> int:
    visited = set()
    flipped_shells = 0
    for f in bm.faces:
        if f in visited:
            continue
        comp = []
        stack = [f]
        visited.add(f)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                for nf in e.link_faces:
                    if nf not in visited:
                        visited.add(nf)
                        stack.append(nf)
        if _shell_signed_volume(comp) < 0.0:
            bmesh.ops.reverse_faces(bm, faces=comp)
            flipped_shells += 1
    return flipped_shells


def _clean_mesh(obj: bpy.types.Object, merge_dist: float) -> None:
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=merge_dist)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges[:])
    _drop_tiny_islands(bm, min_faces=24)

    for _ in range(6):
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        # Remove interior fins / opposing-winding faces causing non-manifold edges
        nm_edges = [e for e in bm.edges if not e.is_manifold and not e.is_boundary]
        if nm_edges:
            kill_faces = set()
            for e in nm_edges:
                faces_sorted = sorted(e.link_faces, key=lambda f: f.calc_area())
                if len(faces_sorted) > 2:
                    for f in faces_sorted[:-2]:
                        kill_faces.add(f)
                elif faces_sorted:
                    kill_faces.add(faces_sorted[0])
            if kill_faces:
                bmesh.ops.delete(bm, geom=list(kill_faces), context="FACES")

        boundary = [e for e in bm.edges if e.is_boundary]
        if boundary:
            bmesh.ops.holes_fill(bm, edges=boundary, sides=0)
            bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges[:])
            ngons = [f for f in bm.faces if len(f.verts) > 4]
            if ngons:
                bmesh.ops.triangulate(bm, faces=ngons)

        # If a pinched boundary still resists holes_fill, prune its adjacent sliver faces so the next pass fills cleanly.
        stuck_boundary = [e for e in bm.edges if e.is_boundary]
        if stuck_boundary:
            prune = {f for e in stuck_boundary for f in e.link_faces}
            if prune and len(prune) < len(bm.faces) * 0.05:
                bmesh.ops.delete(bm, geom=list(prune), context="FACES")
                b2 = [e for e in bm.edges if e.is_boundary]
                if b2:
                    bmesh.ops.holes_fill(bm, edges=b2, sides=0)

        bad_faces = [f for f in bm.faces if f.calc_area() < 1e-9]
        if bad_faces:
            bmesh.ops.delete(bm, geom=bad_faces, context="FACES")

        _drop_tiny_islands(bm, min_faces=24)
        loose_edges = [e for e in bm.edges if not e.link_faces]
        if loose_edges:
            bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
        loose_verts = [v for v in bm.verts if not v.link_faces]
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")

        if not any(not e.is_manifold for e in bm.edges):
            break

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    _ensure_outward_winding(bm)
    _fix_visible_backfaces(bm, num_dirs=64)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def _audit_meshes(mesh_objs: list[bpy.types.Object]) -> dict:
    open_edges = 0
    non_manifold = 0
    degenerate = 0
    verts = 0
    tris = 0
    signed_vol = 0.0

    for obj in mesh_objs:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        verts += len(bm.verts)
        signed_vol += _shell_signed_volume(bm.faces[:])
        for f in bm.faces:
            tris += max(0, len(f.verts) - 2)
            if f.calc_area() < 1e-10:
                degenerate += 1
        for e in bm.edges:
            n_faces = len(e.link_faces)
            if n_faces == 1:
                open_edges += 1
            elif n_faces != 2:
                non_manifold += 1
        bm.free()

    mins, maxs = _world_bbox(mesh_objs)
    dims = maxs - mins
    return {
        "open_boundary_edges": open_edges,
        "non_manifold_edges": non_manifold,
        "degenerate_faces": degenerate,
        "vertices": verts,
        "triangles": tris,
        "signed_volume": round(signed_vol, 6),
        "dimensions_m": [round(dims.x, 4), round(dims.y, 4), round(dims.z, 4)],
        "min_z": round(mins.z, 4),
    }


def main() -> int:
    args = _parse_args()
    in_path = Path(args.in_path).resolve()
    out_path = Path(args.out_path).resolve()
    if not in_path.exists():
        raise FileNotFoundError(f"Input GLB not found: {in_path}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(in_path))

    mesh_objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not mesh_objs:
        raise RuntimeError(f"No mesh objects found in {in_path}")

    bpy.ops.object.select_all(action="DESELECT")
    for obj in mesh_objs:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

    mins, maxs = _world_bbox(mesh_objs)
    size = maxs - mins
    scale_vec = Vector((1.0, 1.0, 1.0))
    if args.dimensions:
        parts = [float(x.strip()) for x in args.dimensions.split(",")]
        if len(parts) != 3 or any(v <= 0 for v in parts):
            raise ValueError("--dimensions must be three positive numbers: x,y,z")
        scale_vec = Vector((
            parts[0] / max(size.x, 1e-6),
            parts[1] / max(size.y, 1e-6),
            parts[2] / max(size.z, 1e-6),
        ))
    elif args.height is not None:
        if args.height <= 0:
            raise ValueError("--height must be positive")
        s = args.height / max(size.z, 1e-6)
        scale_vec = Vector((s, s, s))

    if scale_vec != Vector((1.0, 1.0, 1.0)):
        for obj in mesh_objs:
            obj.scale.x *= scale_vec.x
            obj.scale.y *= scale_vec.y
            obj.scale.z *= scale_vec.z
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    for obj in mesh_objs:
        _clean_mesh(obj, args.merge_dist)

    if not args.skip_ground:
        mins, maxs = _world_bbox(mesh_objs)
        offset = Vector((-(mins.x + maxs.x) * 0.5, -(mins.y + maxs.y) * 0.5, -mins.z))
        for obj in mesh_objs:
            obj.location += offset
        bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

    audit = _audit_meshes(mesh_objs)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(out_path),
        export_format="GLB",
        export_apply=True,
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
    )

    result = {"ok": True, "in": str(in_path), "out": str(out_path), "audit": audit}
    if args.audit_json:
        Path(args.audit_json).resolve().write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
