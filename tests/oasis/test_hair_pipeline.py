"""Synthetic unit tests for Paper-Doll hair template resolver & Meshy hair auto-fit + XPBD pipeline."""

from __future__ import annotations

import base64
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PKGS_DIR = REPO_ROOT / "packages"
if str(PKGS_DIR) not in sys.path:
    sys.path.insert(0, str(PKGS_DIR))

from oasis import forge3d  # noqa: E402
from oasis.blender.oasis_studio import glb_io  # noqa: E402
from oasis.tools import ingest_meshy_hair  # noqa: E402


def _decode_pin_mask_b64(b64: str, vert_count: int) -> list[bool]:
    raw = base64.b64decode(b64)
    return [bool((raw[i >> 3] >> (i & 7)) & 1) for i in range(vert_count)]


def _build_synthetic_test_fixtures(out_dir: Path) -> tuple[Path, Path, Path, Path]:
    """Generate synthetic 53-bone skeleton, elf-eared head, torso body, and raw wig GLBs in headless Blender."""
    dcc = forge3d.detect_dcc_executable()
    if dcc is None:
        pytest.skip("Blender executable not available")

    script_path = out_dir / "make_synth_hair_fixtures.py"
    skel_glb = out_dir / "synth_skeleton.glb"
    head_glb = out_dir / "synth_head.glb"
    body_glb = out_dir / "synth_body.glb"
    raw_wig_glb = out_dir / "synth_raw_wig.glb"

    script_path.write_text(
        f"""
import math
from pathlib import Path
import bmesh
import bpy
from mathutils import Vector

def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 1.0

def export_single_glb(obj, path: Path):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(path),
        export_format="GLB",
        use_selection=True,
        export_apply=True,
        export_animations=False,
        export_skins=False,
        export_morph=False,
        export_materials="EXPORT",
    )

# 1. Synthetic head (sphere cranium at Z=1.70 + flared synthetic elf ears)
reset()
bm = bmesh.new()
bmesh.ops.create_uvsphere(bm, u_segments=20, v_segments=12, radius=0.088)
for v in bm.verts:
    v.co.y *= 1.12
    v.co.z = v.co.z * 1.15 + 1.70
# Add left & right protruding ear cones at |X|=0.08..0.118, Z~1.68
for side in (1.0, -1.0):
    ret = bmesh.ops.create_cone(
        bm, cap_ends=True, cap_tris=False, segments=8,
        radius1=0.018, radius2=0.002, depth=0.048,
    )
    for v in ret["verts"]:
        # Rotate cone outward along +/-X
        x_new = side * (v.co.z + 0.095)
        y_new = v.co.y + 0.005
        z_new = v.co.x + 1.68
        v.co = Vector((x_new, y_new, z_new))
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
m_head = bpy.data.meshes.new("SynthHead")
bm.to_mesh(m_head)
bm.free()
o_head = bpy.data.objects.new("SynthHead", m_head)
bpy.context.scene.collection.objects.link(o_head)
export_single_glb(o_head, Path({str(head_glb)!r}))

# 2. Synthetic torso body (neck + chest cylinder/capsule from Z=1.15 to Z=1.60)
reset()
bm = bmesh.new()
bmesh.ops.create_uvsphere(bm, u_segments=20, v_segments=12, radius=0.14)
for v in bm.verts:
    v.co.y *= 0.72
    v.co.z = v.co.z * 1.65 + 1.37
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
m_body = bpy.data.meshes.new("SynthBody")
bm.to_mesh(m_body)
bm.free()
o_body = bpy.data.objects.new("SynthBody", m_body)
bpy.context.scene.collection.objects.link(o_body)
export_single_glb(o_body, Path({str(body_glb)!r}))

# 3. Synthetic raw wig GLB (mis-scaled 1.35x, offset crown, deliberate forehead/ear/shoulder clip verts, AND 2 tiny debris islands!)
reset()
bm = bmesh.new()
bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=16, radius=0.13)
# Open bottom hem + front face opening while keeping crown dome + hanging front locks & back curtain
kill_f = []
for f in bm.faces:
    fc = f.calc_center_median()
    if (fc.y < -0.02 and -0.075 < fc.x < 0.075 and fc.z < 0.03) or fc.z < -0.105:
        kill_f.append(f)
if kill_f:
    bmesh.ops.delete(bm, geom=kill_f, context="FACES")
for v in bm.verts:
    # Stretch lower half into long front/back drapery + push some top crown verts deep inward to simulate skull poke-through
    if v.co.z < 0.0:
        v.co.z = v.co.z * 2.8 - 0.05
    if v.co.z > 0.07 and abs(v.co.x) < 0.05:
        v.co.z -= 0.055  # deliberate crown/forehead dip!
    v.co = (v.co * 1.35) + Vector((0.04, -0.03, 0.90))
# Add 2 disconnected floating debris specks (< 12 faces each!)
for dx in (0.45, -0.52):
    r_d = bmesh.ops.create_cube(bm, size=0.015)
    for dv in r_d["verts"]:
        dv.co += Vector((dx, 0.25, 1.30))
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
m_wig = bpy.data.meshes.new("SynthRawWig")
bm.to_mesh(m_wig)
bm.free()
o_wig = bpy.data.objects.new("SynthRawWig", m_wig)
mat = bpy.data.materials.new("WigMat")
mat.use_nodes = True
o_wig.data.materials.append(mat)
bpy.context.scene.collection.objects.link(o_wig)
export_single_glb(o_wig, Path({str(raw_wig_glb)!r}))
""",
        encoding="utf-8",
    )

    # Use core.oesm canonical 53-bone skeleton (or copy into tmp_path) for clean synthetic socket resolution
    core_skel = REPO_ROOT / "packages/oasis/plugins/core.oesm/meshes/actors/humanoid/skeleton.glb"
    skel_glb.write_bytes(core_skel.read_bytes())

    res = subprocess.run(
        [str(dcc), "--background", "--python-exit-code", "1", "--python", str(script_path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Fixture gen failed: {res.stdout}\n{res.stderr}"
    return skel_glb, head_glb, body_glb, raw_wig_glb


def test_ingest_meshy_hair_synthetic_auto_fit_and_xpbd_mask() -> None:
    scratch_base = REPO_ROOT / "data/tmp/scratch/test_hair_pipeline_synth"
    if scratch_base.exists():
        import shutil
        shutil.rmtree(scratch_base, ignore_errors=True)
    scratch_base.mkdir(parents=True, exist_ok=True)
    try:
        skel_glb, head_glb, body_glb, raw_wig_glb = _build_synthetic_test_fixtures(scratch_base)
        out_glb = scratch_base / "synth_fitted_hair.glb"
        rep_json = scratch_base / "report.json"

        rep = ingest_meshy_hair.ingest_hair(
            input_path=raw_wig_glb,
            out_path=out_glb,
            head_glb=head_glb,
            body_glb=body_glb,
            skeleton_glb=skel_glb,
            female_weight=0.0,
            target_tris=1400,
            symmetry="none",
            tint_rgb=[0.85, 0.88, 0.94],
            roughness=0.40,
            report_json=rep_json,
        )

        assert rep["ok"] is True
        assert rep["islands_removed"] >= 2, f"Expected floating debris removed, got {rep}"
        assert rep["head_overlaps"] == 0, f"Expected 0 head overlaps, got {rep}"
        assert rep["body_overlaps"] == 0, f"Expected 0 body overlaps, got {rep}"
        assert rep["ear_overlaps"] == 0, f"Expected 0 ear overlaps, got {rep}"
        assert rep["pinned_verts"] > 0 and rep["free_verts"] > 0, rep

        gltf, bb = glb_io.parse_glb(out_glb.read_bytes())
        assert not (gltf.get("skins") or []), "Hair GLB must contain 0 skins/bones"
        exported_gltf_verts = sum(
            int(gltf["accessors"][prim["attributes"]["POSITION"]]["count"])
            for mesh in (gltf.get("meshes") or [])
            for prim in (mesh.get("primitives") or [])
            if "POSITION" in (prim.get("attributes") or {})
        )
        assert rep["exported_gltf_verts"] == exported_gltf_verts
        assert rep["verts"] == exported_gltf_verts

        extras = gltf.get("extras") or {}
        assert extras.get("attach_socket") == "head_mount", extras
        assert extras.get("use_skin_pigment") is False, extras
        assert (extras.get("oasis_attachment") or {}).get("attach_socket") == "head_mount"

        cs = extras.get("cloth_sim") or {}
        assert cs.get("enabled") is True, cs
        assert cs.get("pin_mode") == "socket_y", cs
        assert cs.get("collider_groups") == ["head", "neck", "chest", "arms"], cs

        pin_b64 = extras.get("cloth_pin_mask_b64")
        assert isinstance(pin_b64, str) and len(pin_b64) > 0
        assert len(base64.b64decode(pin_b64)) == (exported_gltf_verts + 7) // 8
        mask = _decode_pin_mask_b64(pin_b64, exported_gltf_verts)
        assert len(mask) == exported_gltf_verts
        assert sum(mask) == rep["pinned_verts"]
        assert any(mask) and not all(mask)

        mat_pbr = ((gltf.get("materials") or [{}])[0]).get("pbrMetallicRoughness") or {}
        assert mat_pbr.get("baseColorFactor") == pytest.approx([0.85, 0.88, 0.94, 1.0], abs=1e-4)
        assert mat_pbr.get("roughnessFactor") == pytest.approx(0.40, abs=1e-4)
    finally:
        import shutil
        shutil.rmtree(scratch_base, ignore_errors=True)
