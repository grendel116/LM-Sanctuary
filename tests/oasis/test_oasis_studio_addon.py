"""End-to-end headless Blender 5.x & Flask sync integration tests for Oasis Studio add-on.

Strictly self-contained synthetic fixtures (synth_base.oesm / synth_mod.oesp) per AGENTS.md.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages"))

import importlib.util

def _load_pure_module(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

from oasis import forge3d
glb_io = _load_pure_module("oasis_studio_glb_io", "packages/oasis/blender/oasis_studio/glb_io.py")
mini_yaml = _load_pure_module("oasis_studio_mini_yaml", "packages/oasis/blender/oasis_studio/mini_yaml.py")


def _pack_simple_glb(
    verts: np.ndarray,
    faces: np.ndarray,
    *,
    joints: np.ndarray | None = None,
    weights: np.ndarray | None = None,
    skel_bones: list[dict] | None = None,
    morph_deltas: dict[str, np.ndarray] | None = None,
) -> bytes:
    """Build a minimal valid skinned/morphed glTF 2.0 binary (.glb)."""
    verts = np.asarray(verts, dtype=np.float32)
    faces = np.asarray(faces, dtype=np.uint16)
    n_v = len(verts)
    normals = np.zeros_like(verts)
    for tri in faces:
        e1 = verts[tri[1]] - verts[tri[0]]
        e2 = verts[tri[2]] - verts[tri[0]]
        fn = np.cross(e1, e2)
        normals[tri[0]] += fn
        normals[tri[1]] += fn
        normals[tri[2]] += fn
    nl = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.where(nl > 1e-8, normals / np.maximum(nl, 1e-8), np.array([0.0, 1.0, 0.0], dtype=np.float32))
    uvs = np.zeros((n_v, 2), dtype=np.float32)

    bb = bytearray()
    bvs: list[dict] = []
    accs: list[dict] = []

    def _add(arr: np.ndarray, comp: int, acc_type: str, target: int | None = None, minmax: bool = False) -> int:
        while len(bb) % 4 != 0:
            bb.append(0)
        off = len(bb)
        raw = arr.tobytes()
        bb.extend(raw)
        bv = {"buffer": 0, "byteOffset": off, "byteLength": len(raw)}
        if target is not None:
            bv["target"] = target
        bvs.append(bv)
        acc = {
            "bufferView": len(bvs) - 1,
            "byteOffset": 0,
            "componentType": comp,
            "count": int(arr.shape[0]),
            "type": acc_type,
        }
        if minmax:
            acc["min"] = [float(x) for x in arr.min(axis=0)]
            acc["max"] = [float(x) for x in arr.max(axis=0)]
        accs.append(acc)
        return len(accs) - 1

    p_acc = _add(verts, 5126, "VEC3", 34962, minmax=True)
    n_acc = _add(normals, 5126, "VEC3", 34962)
    u_acc = _add(uvs, 5126, "VEC2", 34962)
    i_acc = _add(faces.ravel(), 5123, "SCALAR", 34963)
    attrs: dict[str, int] = {"POSITION": p_acc, "NORMAL": n_acc, "TEXCOORD_0": u_acc}

    if joints is not None and weights is not None:
        attrs["JOINTS_0"] = _add(np.asarray(joints, dtype=np.uint8), 5121, "VEC4", 34962)
        attrs["WEIGHTS_0"] = _add(np.asarray(weights, dtype=np.float32), 5126, "VEC4", 34962)

    targets: list[dict] = []
    target_names: list[str] = []
    if morph_deltas:
        for tname, d_arr in morph_deltas.items():
            t_acc = _add(np.asarray(d_arr, dtype=np.float32), 5126, "VEC3", 34962, minmax=True)
            targets.append({"POSITION": t_acc})
            target_names.append(tname)

    prim: dict = {"attributes": attrs, "indices": i_acc}
    if targets:
        prim["targets"] = targets

    mesh_obj: dict = {"name": "SynthMesh", "primitives": [prim]}
    if target_names:
        mesh_obj["extras"] = {"targetNames": target_names}

    nodes: list[dict] = []
    skins: list[dict] = []
    scene_nodes: list[int] = []
    if skel_bones:
        name_to_idx = {b["name"]: i for i, b in enumerate(skel_bones)}
        ch: dict[str, list[int]] = {b["name"]: [] for b in skel_bones}
        for b in skel_bones:
            if b["parent"] in ch:
                ch[b["parent"]].append(name_to_idx[b["name"]])
        for b in skel_bones:
            nd = {"name": b["name"], "translation": b["rest_pos"]}
            if ch[b["name"]]:
                nd["children"] = ch[b["name"]]
            nodes.append(nd)
        ibms = np.stack([glb_io.translation_ibm(tuple(b["world_pos"])) for b in skel_bones], axis=0).astype("<f4")
        ibm_acc = _add(ibms, 5126, "MAT4")
        skins.append({"name": "SynthRig", "joints": list(range(len(skel_bones))), "inverseBindMatrices": ibm_acc})
        mesh_ni = len(nodes)
        nodes.append({"name": "SynthMeshNode", "mesh": 0, "skin": 0})
        scene_nodes = [0, mesh_ni]
    else:
        nodes.append({"name": "SynthMeshNode", "mesh": 0})
        scene_nodes = [0]

    gltf = {
        "asset": {"version": "2.0", "generator": "synth-test"},
        "scene": 0,
        "scenes": [{"name": "Scene", "nodes": scene_nodes}],
        "nodes": nodes,
        "meshes": [mesh_obj],
        "buffers": [{"byteLength": len(bb)}],
        "bufferViews": bvs,
        "accessors": accs,
    }
    if skins:
        gltf["skins"] = skins
    return glb_io.pack_glb(gltf, bb)


def _make_cylinder(z_bot: float, z_top: float, radius: float, n_seg: int = 8, n_rings: int = 4) -> tuple[np.ndarray, np.ndarray]:
    """Build a vertical cylinder in glTF Y-up coordinates (height along +Y)."""
    verts = []
    ys = np.linspace(z_bot, z_top, n_rings)
    for y in ys:
        for k in range(n_seg):
            a = 2.0 * math.pi * k / n_seg
            verts.append([radius * math.cos(a), float(y), radius * math.sin(a)])
    faces = []
    for r in range(n_rings - 1):
        for k in range(n_seg):
            kn = (k + 1) % n_seg
            a0, a1 = r * n_seg + k, r * n_seg + kn
            b0, b1 = (r + 1) * n_seg + k, (r + 1) * n_seg + kn
            faces.append([a0, a1, b1])
            faces.append([a0, b1, b0])
    return np.array(verts, dtype=np.float32), np.array(faces, dtype=np.uint16)


def _build_synthetic_workspace(root: Path) -> dict[str, Path]:
    """Create a complete synthetic .oesm + .oesp workspace with skeleton, body, head, eyes, morph bank, outfit, and anim."""
    base = root / "synth_base.oesm"
    mod = root / "synth_mod.oesp"
    for d, pid, kind, masters in (
        (base, "synth_base", "master", "masters: []"),
        (mod, "synth_mod", "plugin", "masters: [synth_base]"),
    ):
        (d / "meshes/actors/humanoid/heads").mkdir(parents=True, exist_ok=True)
        (d / "meshes/actors/humanoid/eyes").mkdir(parents=True, exist_ok=True)
        (d / "meshes/actors/humanoid/outfits").mkdir(parents=True, exist_ok=True)
        (d / "morphs/actors/humanoid").mkdir(parents=True, exist_ok=True)
        (d / "animations").mkdir(parents=True, exist_ok=True)
        (d / "records/actors").mkdir(parents=True, exist_ok=True)
        (d / "records/items").mkdir(parents=True, exist_ok=True)
        (d / "records/animations").mkdir(parents=True, exist_ok=True)
        (d / "records/cells").mkdir(parents=True, exist_ok=True)
        (d / "plugin.yaml").write_text(
            f"schema_version: 1\nid: {pid}\nkind: {kind}\nversion: 0.1.0\nauthor: Test\n{masters}\ndescription: Synthetic\n",
            encoding="utf-8",
        )

    (base / "elements.yaml").write_text(
        "schema_version: 1\nelements:\n  - { index: 0, symbol: Si, name: Silicon, category: metalloid, density_kg_m3: 2330.0, thermal_conductivity: 149.0, base_albedo_rgb: [0.5, 0.5, 0.5], metallic: 0.0, roughness: 0.5, subsurface: 0.0, luminescence: 0.0, thin_film_iridescence: 0.0, oxidizes: false, pyrolyzes_to: null }\n",
        encoding="utf-8",
    )

    # Synthetic 10-bone humanoid skeleton
    bones = [
        {"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0], "world_pos": [0.0, 0.0, 0.0]},
        {"name": "Pelvis", "parent": "Root", "rest_pos": [0.0, 0.95, 0.0], "world_pos": [0.0, 0.95, 0.0]},
        {"name": "Spine0", "parent": "Pelvis", "rest_pos": [0.0, 0.12, 0.0], "world_pos": [0.0, 1.07, 0.0]},
        {"name": "Spine1", "parent": "Spine0", "rest_pos": [0.0, 0.14, 0.0], "world_pos": [0.0, 1.21, 0.0]},
        {"name": "Chest", "parent": "Spine1", "rest_pos": [0.0, 0.16, 0.0], "world_pos": [0.0, 1.37, 0.0]},
        {"name": "Neck", "parent": "Chest", "rest_pos": [0.0, 0.18, 0.0], "world_pos": [0.0, 1.55, 0.0]},
        {"name": "Head", "parent": "Neck", "rest_pos": [0.0, 0.12, 0.0], "world_pos": [0.0, 1.67, 0.0]},
        {"name": "UpperArm.L", "parent": "Chest", "rest_pos": [0.18, 0.12, 0.0], "world_pos": [0.18, 1.49, 0.0]},
        {"name": "UpperArm.R", "parent": "Chest", "rest_pos": [-0.18, 0.12, 0.0], "world_pos": [-0.18, 1.49, 0.0]},
        {"name": "Thigh.L", "parent": "Pelvis", "rest_pos": [0.10, -0.04, 0.0], "world_pos": [0.10, 0.91, 0.0]},
    ]
    skel_path = base / "meshes/actors/humanoid/skeleton.glb"
    # Pack skeleton.glb
    name_to_idx = {b["name"]: i for i, b in enumerate(bones)}
    ch = {b["name"]: [] for b in bones}
    for b in bones:
        if b["parent"] in ch:
            ch[b["parent"]].append(name_to_idx[b["name"]])
    s_nodes = []
    for b in bones:
        nd = {"name": b["name"], "translation": b["rest_pos"]}
        if ch[b["name"]]:
            nd["children"] = ch[b["name"]]
        s_nodes.append(nd)
    ibms = np.stack([glb_io.translation_ibm(tuple(b["world_pos"])) for b in bones], axis=0).astype("<f4").tobytes()
    s_gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": s_nodes,
        "skins": [{"name": "SynthRig", "joints": list(range(len(bones))), "inverseBindMatrices": 0}],
        "buffers": [{"byteLength": len(ibms)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(ibms)}],
        "accessors": [{"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": len(bones), "type": "MAT4"}],
    }
    skel_path.write_bytes(glb_io.pack_glb(s_gltf, ibms))

    # Body (y=0.0..1.55) and Head (y=1.55..1.83) sharing an identical 8-vert neck ring at y=1.55, r=0.08
    b_v, b_f = _make_cylinder(0.0, 1.55, 0.16, n_seg=8, n_rings=6)
    # Taper top ring (indices 40..47) to r=0.08 to match head neck ring exactly
    for k in range(8):
        a = 2.0 * math.pi * k / 8
        b_v[40 + k] = [0.08 * math.cos(a), 1.55, 0.08 * math.sin(a)]
    h_v, h_f = _make_cylinder(1.55, 1.83, 0.08, n_seg=8, n_rings=4)
    # Eyes (8-vert small ring inside head at y=1.70, z=0.07)
    e_v, e_f = _make_cylinder(1.68, 1.72, 0.02, n_seg=6, n_rings=2)
    e_v[:, 2] += 0.07

    def _radial_delta(verts: np.ndarray, scale: float, lock_indices: list[int]) -> np.ndarray:
        d = np.zeros_like(verts)
        d[:, 0] = verts[:, 0] * scale
        d[:, 2] = verts[:, 2] * scale
        if lock_indices:
            d[lock_indices] = 0.0
        return d

    b_seam = list(range(40, 48))
    h_seam = list(range(0, 8))

    b_morphs = {
        "female": _radial_delta(b_v, -0.08, b_seam),
        "slim": _radial_delta(b_v, -0.15, b_seam),
        "muscular": _radial_delta(b_v, 0.22, b_seam),
        "large": _radial_delta(b_v, 0.30, b_seam),
    }
    h_morphs = {k: np.zeros_like(h_v) for k in b_morphs}
    e_morphs = {k: np.zeros_like(e_v) for k in b_morphs}

    b_j = np.zeros((len(b_v), 4), dtype=np.uint8)
    b_j[:, 0] = 1  # Pelvis
    b_j[b_v[:, 1] > 1.25, 0] = 4  # Chest
    b_w = np.zeros((len(b_v), 4), dtype=np.float32)
    b_w[:, 0] = 1.0

    h_j = np.zeros((len(h_v), 4), dtype=np.uint8)
    h_j[:, 0] = 6  # Head
    h_w = np.zeros((len(h_v), 4), dtype=np.float32)
    h_w[:, 0] = 1.0

    e_j = np.zeros((len(e_v), 4), dtype=np.uint8)
    e_j[:, 0] = 6
    e_w = np.zeros((len(e_v), 4), dtype=np.float32)
    e_w[:, 0] = 1.0

    body_glb = base / "meshes/actors/humanoid/body_base.glb"
    head_glb = base / "meshes/actors/humanoid/heads/head_default.glb"
    eyes_glb = base / "meshes/actors/humanoid/eyes/eyes_default.glb"
    body_glb.write_bytes(_pack_simple_glb(b_v, b_f, joints=b_j, weights=b_w, skel_bones=bones, morph_deltas=b_morphs))
    head_glb.write_bytes(_pack_simple_glb(h_v, h_f, joints=h_j, weights=h_w, skel_bones=bones, morph_deltas=h_morphs))
    eyes_glb.write_bytes(_pack_simple_glb(e_v, e_f, joints=e_j, weights=e_w, skel_bones=bones, morph_deltas=e_morphs))

    # Synthetic morph bank (3 targets: waist_width, elf_ears, eye_height with eyes_deltas!)
    hd = np.zeros((3, len(h_v), 3), dtype=np.float16)
    bd = np.zeros((3, len(b_v), 3), dtype=np.float16)
    ed = np.zeros((3, len(e_v), 3), dtype=np.float16)
    # 0: waist_width
    bd[0] = _radial_delta(b_v, 0.25, b_seam).astype(np.float16)
    # 1: elf_ears (push lateral head verts outward by +25mm)
    hd[1, 16:24, 0] = np.sign(h_v[16:24, 0]) * 0.025
    # 2: eye_height (lift upper head verts AND eyes_deltas by +18mm along glTF +Y)
    hd[2, 16:24, 1] = 0.018
    ed[2, :, 1] = 0.018

    np.savez_compressed(
        base / "morphs/actors/humanoid/core_bodyslide.npz",
        head_deltas=hd,
        body_deltas=bd,
        eyes_deltas=ed,
    )
    bank_doc = {
        "schema_version": 1,
        "license": "CC0-1.0",
        "npz_path": "morphs/actors/humanoid/core_bodyslide.npz",
        "head_vertex_count": len(h_v),
        "body_vertex_count": len(b_v),
        "eyes_vertex_count": len(e_v),
        "head_seam_indices": h_seam,
        "body_seam_indices": b_seam,
        "slider_groups": {
            "bodyslide": [
                {
                    "id": "torso_waist",
                    "label": "Torso & Waist",
                    "sliders": [
                        {"id": "waist_width", "label": "Waist Width", "pos_target": "synth/waist", "neg_target": None, "min": 0.0, "max": 1.0, "default": 0.0}
                    ],
                }
            ],
            "face": [
                {
                    "id": "ears",
                    "label": "Ears",
                    "sliders": [
                        {"id": "elf_ears", "label": "Elf Ears", "pos_target": "ears/ear-shape-pointed", "neg_target": None, "min": 0.0, "max": 1.0, "default": 0.0}
                    ],
                },
                {
                    "id": "eyes_brows",
                    "label": "Eyes & Brows",
                    "sliders": [
                        {"id": "eye_height", "label": "Eye Height", "pos_target": "eyes/eye-trans-up", "neg_target": None, "min": 0.0, "max": 1.0, "default": 0.0}
                    ],
                },
            ],
        },
        "targets": [
            {"index": 0, "id": "synth/waist", "category": "torso", "region": "body"},
            {"index": 1, "id": "ears/ear-shape-pointed", "category": "ears", "region": "head"},
            {"index": 2, "id": "eyes/eye-trans-up", "category": "eyes", "region": "head"},
        ],
    }
    (base / "morphs/actors/humanoid/core_bodyslide.yaml").write_text(
        yaml.safe_dump(bank_doc, sort_keys=False), encoding="utf-8"
    )
    (base / "morphs/actors/humanoid/neck_seam_contract.json").write_text(
        json.dumps({"body_seam_glb_indices": b_seam, "head_seam_glb_indices": h_seam}, indent=2),
        encoding="utf-8",
    )

    # Synthetic un-rigged 3D garment (cylinder around torso y=0.6..1.1, r=0.165)
    g_v, g_f = _make_cylinder(0.60, 1.10, 0.165, n_seg=10, n_rings=4)
    garment_glb = mod / "meshes/actors/humanoid/outfits/synth_tunic.glb"
    garment_glb.write_bytes(_pack_simple_glb(g_v, g_f))

    # Synthetic looping idle animation GLB (1.0s, 3 keyframes with Chest pitched +10 deg forward)
    times = np.array([0.0, 0.5, 1.0], dtype=np.float32)
    q_slouch = np.array([math.sin(math.radians(5.0)), 0.0, 0.0, math.cos(math.radians(5.0))], dtype=np.float32)
    q_mid = np.array([math.sin(math.radians(6.0)), 0.0, 0.0, math.cos(math.radians(6.0))], dtype=np.float32)
    chest_rots = np.stack([q_slouch, q_mid, q_slouch], axis=0)
    pelv_pos = np.array([[0.0, 0.95, 0.0], [0.0, 0.94, 0.0], [0.0, 0.95, 0.0]], dtype=np.float32)
    abuf = bytearray()
    abvs = []
    aaccs = []
    for arr, atype, mm in ((times, "SCALAR", True), (chest_rots, "VEC4", False), (pelv_pos, "VEC3", False)):
        off = len(abuf)
        raw = arr.astype("<f4").tobytes()
        abuf.extend(raw)
        abvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(raw)})
        acc = {"bufferView": len(abvs) - 1, "byteOffset": 0, "componentType": 5126, "count": len(arr), "type": atype}
        if mm:
            acc["min"] = [float(arr.min())]
            acc["max"] = [float(arr.max())]
        aaccs.append(acc)
    anim_gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": s_nodes,
        "animations": [
            {
                "name": "synth_idle",
                "channels": [
                    {"sampler": 0, "target": {"node": 4, "path": "rotation"}},
                    {"sampler": 1, "target": {"node": 1, "path": "translation"}},
                ],
                "samplers": [
                    {"input": 0, "interpolation": "LINEAR", "output": 1},
                    {"input": 0, "interpolation": "LINEAR", "output": 2},
                ],
                "extras": {"looping": True},
            }
        ],
        "buffers": [{"byteLength": len(abuf)}],
        "bufferViews": abvs,
        "accessors": aaccs,
    }
    anim_glb = base / "animations/synth_idle.glb"
    anim_glb.write_bytes(glb_io.pack_glb(anim_gltf, abuf))

    # Write loadorder.yaml
    lo = root / "loadorder.yaml"
    lo.write_text(
        "schema_version: 1\nactive_plugin: synth_mod.oesp\nplugins:\n  - path: synth_base.oesm\n    enabled: true\n  - path: synth_mod.oesp\n    enabled: true\n",
        encoding="utf-8",
    )
    return {
        "root": root,
        "loadorder": lo,
        "base": base,
        "mod": mod,
        "garment": garment_glb,
        "anim": anim_glb,
    }


class OasisStudioAddonIntegrationTests(unittest.TestCase):
    def test_mini_yaml_roundtrips_nested_bodyslide_schema(self) -> None:
        sample = {
            "schema_version": 1,
            "npz_path": "morphs/actors/humanoid/synth.npz",
            "head_seam_indices": [0, 1, 2, 3],
            "slider_groups": {
                "face": [
                    {
                        "id": "ears",
                        "label": "Ears",
                        "sliders": [
                            {"id": "elf_ears", "label": "Elf Ears", "pos_target": "ears/pointed", "neg_target": None, "min": 0.0, "max": 1.0}
                        ],
                    }
                ]
            },
            "targets": [{"index": 0, "id": "ears/pointed", "max_head_mm": 22.5}],
        }
        dumped = yaml.safe_dump(sample, sort_keys=False)
        parsed = mini_yaml.loads(dumped)
        self.assertEqual(parsed, sample)

    def test_headless_blender_oasis_studio_all_workflows(self) -> None:
        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_studio_e2e_") as td:
            ws = _build_synthetic_workspace(Path(td))
            report_path = Path(td) / "studio_e2e_report.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()

            driver = Path(td) / "run_studio_tests.py"
            driver.write_text(
                f"""
import json, math, struct, sys
from pathlib import Path
import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()

from oasis_studio import anim_ops, bodyslide_ops, glb_io, outfit_ops, sync_ops

st = bpy.context.scene.oasis_studio
st.repo_root = {json.dumps(str(REPO_ROOT))}
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.server_url = ""

# --- WORKFLOW 1: BodySlide + Head & Parts (elf_ears + eye_height eyes_deltas) + Sculpt Neck-Seam Lock ---
bodyslide_ops.load_actor_into_scene(bpy.context, editor_id="synth_mod:actor_test")
eyes_obj = bodyslide_ops.find_actor_slot_obj("eyes")
head_obj = bodyslide_ops.find_actor_slot_obj("head")
body_obj = bodyslide_ops.find_actor_slot_obj("body")
assert eyes_obj and head_obj and body_obj

eye_z_before = float(np.mean([v.co.z for v in eyes_obj.data.vertices]))
for sl in st.sliders:
    if sl.slider_id == "elf_ears":
        sl.value = 1.0
    elif sl.slider_id == "eye_height":
        sl.value = 0.8
bodyslide_ops.apply_morph_sliders_live(bpy.context)
eye_z_after = float(np.mean([v.co.z for v in eyes_obj.data.vertices]))
eye_lift_mm = (eye_z_after - eye_z_before) * 1000.0
assert eye_lift_mm > 10.0, f"Expected eyes_deltas lift > 10mm, got {{eye_lift_mm:.2f}}mm"

# Simulate freehand sculpt displacement right across the neck seam ring (15mm pull)
bodyslide_ops.toggle_sculpt_lock(bpy.context, target_slot="head")
kb = head_obj.data.shape_keys.key_blocks["Basis"]
for idx in range(8):
    kb.data[idx].co.x += 0.015
    head_obj.data.vertices[idx].co.x += 0.015
_, seam_gap = bodyslide_ops.toggle_sculpt_lock(bpy.context, target_slot="head")
assert seam_gap < 1e-6, f"Expected 0.000000m seam gap after lock, got {{seam_gap}}"

with oasis_studio.suppress_updates():
    st.active_tab = "HEAD_PARTS"
    st.prev_tab = "HEAD_PARTS"
actor_exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert actor_exp["ok"] and actor_exp["max_seam_gap_m"] == 0.0
assert actor_exp["scope"] == "head_parts"
assert len(actor_exp["exported_vpaths"]) >= 1
# Verify exported custom head GLB preserves runtime shape keys AND welded seam normals (< 0.25 deg)
head_vp = actor_exp["data_patch"]["body_meshes"]["head"]
head_out_disk = Path({json.dumps(str(ws['mod']))}) / Path(*head_vp.split("/"))
body_vp = actor_exp["data_patch"]["body_meshes"]["body"]
body_out_disk = Path({json.dumps(str(ws['mod']))}) / Path(*body_vp.split("/"))
if not body_out_disk.is_file():
    body_out_disk = Path({json.dumps(str(ws['base']))}) / Path(*body_vp.split("/"))
hg, hbb = glb_io.parse_glb(head_out_disk.read_bytes())
bg, bbb = glb_io.parse_glb(body_out_disk.read_bytes())
tnames = hg["meshes"][0].get("extras", {{}}).get("targetNames") or []
b_tnames = bg["meshes"][0].get("extras", {{}}).get("targetNames") or []
for req in ("female", "slim", "muscular", "large"):
    assert req in tnames, f"Missing runtime morph {{req}} on exported head: {{tnames}}"

hprim = hg["meshes"][0]["primitives"][0]
bprim = bg["meshes"][0]["primitives"][0]
hp0 = glb_io.read_accessor(hg, hbb, hprim["attributes"]["POSITION"]).astype(np.float64)
bp0 = glb_io.read_accessor(bg, bbb, bprim["attributes"]["POSITION"]).astype(np.float64)
hn0 = glb_io.read_accessor(hg, hbb, hprim["attributes"]["NORMAL"]).astype(np.float64)
bn0 = glb_io.read_accessor(bg, bbb, bprim["attributes"]["NORMAL"]).astype(np.float64)
seam_pairs = []
for hi in range(8):
    d2 = np.sum((bp0 - hp0[hi][None, :]) ** 2, axis=1)
    bi = int(np.argmin(d2))
    assert math.sqrt(float(d2[bi])) < 1e-6, f"Basis seam pos_err={{math.sqrt(float(d2[bi]))}}"
    seam_pairs.append((bi, hi))
for sname, mkey in (("Basis", None), ("female", "female"), ("muscular", "muscular"), ("large", "large")):
    hp = hp0.copy(); bp = bp0.copy(); hn = hn0.copy(); bn = bn0.copy()
    if mkey is not None:
        hti = tnames.index(mkey); bti = b_tnames.index(mkey)
        hp += glb_io.read_accessor(hg, hbb, hprim["targets"][hti]["POSITION"])
        bp += glb_io.read_accessor(bg, bbb, bprim["targets"][bti]["POSITION"])
        if "NORMAL" in hprim["targets"][hti] and "NORMAL" in bprim["targets"][bti]:
            hn += glb_io.read_accessor(hg, hbb, hprim["targets"][hti]["NORMAL"])
            bn += glb_io.read_accessor(bg, bbb, bprim["targets"][bti]["NORMAL"])
    hn /= np.maximum(np.linalg.norm(hn, axis=1, keepdims=True), 1e-8)
    bn /= np.maximum(np.linalg.norm(bn, axis=1, keepdims=True), 1e-8)
    for bi, hi in seam_pairs:
        pe = float(np.linalg.norm(bp[bi] - hp[hi]))
        assert pe < 1e-6, f"{{sname}} seam pos_err={{pe:.7f}}"
        ang = math.degrees(math.acos(float(np.clip(np.dot(bn[bi], hn[hi]), -1.0, 1.0))))
        assert ang < 0.25, f"{{sname}} seam normal_angle_err={{ang:.4f}} deg"

# --- WORKFLOW 2: Outfit Studio 1-Click Conforming across female/slim/muscular/large ---
with oasis_studio.suppress_updates():
    st.active_tab = "OUTFIT"
    st.prev_tab = "OUTFIT"
outfit_ops.load_outfit_into_scene(
    bpy.context,
    editor_id="synth_mod:item_tunic",
    item_data={{"item_class": "Armor", "apparel_slot": "outfit", "worn_mesh_path": "meshes/actors/humanoid/outfits/synth_tunic.glb"}},
)
conf = outfit_ops.conform_active_outfit(bpy.context, region="outfit", clearance_mm=4.0)
assert set(["female", "slim", "muscular", "large"]).issubset(set(conf["morphs"]))
outfit_obj = next(o for o in bpy.data.objects if o.type == "MESH" and o.get("oasis_outfit_target"))
# Verify zero poke-through on female/slim/muscular/large via true 3D BVH signed surface clearance (>= 3.5mm)
ref_body = next(o for o in bpy.data.objects if o.type == "MESH" and o.get("oasis_ref_slot") == "body")
ref_polys = [tuple(p.vertices) for p in ref_body.data.polygons]
for mname in ("female", "slim", "muscular", "large"):
    b_pts = np.array([ref_body.data.shape_keys.key_blocks[mname].data[i].co[:] for i in range(len(ref_body.data.vertices))], dtype=np.float32)
    o_pts = np.array([outfit_obj.data.shape_keys.key_blocks[mname].data[i].co[:] for i in range(len(outfit_obj.data.vertices))], dtype=np.float32)
    bvh_m = outfit_ops._build_bvh_from_coords(b_pts, ref_polys)
    for pt in o_pts:
        pv = Vector((float(pt[0]), float(pt[1]), float(pt[2])))
        loc, nrm, _, _ = bvh_m.find_nearest(pv)
        if nrm.dot(Vector((loc.x, loc.y, 0.0))) < 0.0:
            nrm = -nrm
        signed = float((pv - loc).dot(nrm))
        assert signed >= 0.0035, f"Poke-through on {{mname}}: signed={{signed:.5f}}m < 0.0035m"

# Verify 1-click Export Blank UV Layout (.png) in Outfit Studio
uv_res = bpy.ops.oasis_studio.export_uv_layout()
assert "FINISHED" in uv_res, f"export_uv_layout failed: {{uv_res}}"
uv_png = Path({json.dumps(str(ws['mod']))}) / "textures/actors/humanoid/shells/item_tunic_uv_layout.png"
assert uv_png.is_file(), f"Missing exported UV layout PNG: {{uv_png}}"
raw_png = uv_png.read_bytes()
assert raw_png[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
png_w, png_h = struct.unpack(">II", raw_png[16:24])
assert (png_w, png_h) == (2048, 2048), f"Expected 2048x2048 UV PNG, got {{png_w}}x{{png_h}}"

# --- WORKFLOW 3: Animation Additive Posture Tuner & Loop-Seamless GLB Export ---
with oasis_studio.suppress_updates():
    st.active_tab = "ANIMATION"
    st.prev_tab = "ANIMATION"
    st.saved_actor_state_json = ""
anim_ops.load_animation_into_scene(
    bpy.context,
    editor_id="synth_base:anim_synth_idle",
    anim_data={{"clip_name": "synth_idle", "clip_path": "animations/synth_idle.glb", "looping": True}},
)
arm = bpy.data.objects["OasisHumanoid"]
bpy.context.scene.frame_set(0)
bpy.context.view_layer.update()
q_before = arm.pose.bones["Chest"].rotation_quaternion.copy()

st.tune_spine_chest_pitch_deg = -6.0
st.tune_neck_head_pitch_deg = -6.0
anim_ops.bake_additive_posture(bpy.context)
bpy.context.scene.frame_set(0)
bpy.context.view_layer.update()
q_after = arm.pose.bones["Chest"].rotation_quaternion.copy()
ang_diff_deg = math.degrees(q_before.rotation_difference(q_after).angle)
assert ang_diff_deg > 1.5, f"Expected Chest pitch shift > 1.5 deg, got {{ang_diff_deg:.3f}}"

st.active_tab = "ANIMATION"
anim_exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert anim_exp["ok"] and anim_exp["export_stats"]["max_loop_quat_err"] < 1e-5

Path({json.dumps(str(report_path))}).write_text(json.dumps({{
    "ok": True,
    "eye_lift_mm": round(eye_lift_mm, 2),
    "seam_gap_m": seam_gap,
    "conformed_morphs": conf["morphs"],
    "chest_shift_deg": round(ang_diff_deg, 2),
    "loop_err": anim_exp["export_stats"]["max_loop_quat_err"],
}}))
""",
                encoding="utf-8",
            )

            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + "\n" + proc.stderr[-2000:])
            rep = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(rep["ok"])
            self.assertGreater(rep["eye_lift_mm"], 10.0)
            self.assertEqual(rep["seam_gap_m"], 0.0)
            self.assertGreater(rep["chest_shift_deg"], 1.5)
            self.assertLess(rep["loop_err"], 1e-5)

    def test_flask_open_dcc_stage_only_and_sync_from_blender_endpoints(self) -> None:
        from flask import Flask
        from oasis.routes import oasis as oasis_routes

        app = Flask(__name__)
        app.register_blueprint(oasis_routes.oasis_bp, url_prefix="/api/oasis")
        client = app.test_client()

        r0 = client.get("/api/oasis/ck/asset_rev")
        self.assertEqual(r0.status_code, 200)
        rev0 = int(r0.get_json()["server_asset_rev"])

        # Synthetic catalog mock via monkeypatch so zero real plugins are touched
        orig_read = oasis_routes._read_opak_payload
        orig_build = oasis_routes.build_ck_catalog
        orig_compile = oasis_routes.ensure_world_compiled
        try:
            synth_records = [
                {"editor_id": "synth:actor_a", "record_type": "Actor", "defining_plugin": "synth", "data": {"body_meshes": {}}},
                {"editor_id": "synth:item_b", "record_type": "Item", "defining_plugin": "synth", "data": {"worn_mesh_path": "meshes/a.glb"}},
                {"editor_id": "synth:anim_c", "record_type": "Animation", "defining_plugin": "synth", "data": {"clip_name": "idle"}},
            ]
            oasis_routes._read_opak_payload = lambda *_a, **_kw: {
                "plugins": [{"id": "synth", "path": "synth.oesp"}],
                "records": synth_records,
            }
            oasis_routes.build_ck_catalog = lambda cell_id="": {"ok": True, "records": synth_records, "server_asset_rev": oasis_routes._SERVER_ASSET_REV}
            oasis_routes.ensure_world_compiled = lambda force=False: None

            for eid, expected_tab in (
                ("synth:actor_a", "BODYSLIDE"),
                ("synth:item_b", "OUTFIT"),
                ("synth:anim_c", "ANIMATION"),
            ):
                resp = client.post("/api/oasis/ck/forge3d/open_dcc", json={"editor_id": eid, "stage_only": True})
                self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                data = resp.get_json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["active_tab"], expected_tab)
                self.assertTrue(Path(data["job_path"]).is_file())

            # Unconditionally reject direct core (.oesm) sync (master plugins are strictly read-only)
            r_deny = client.post(
                "/api/oasis/ck/forge3d/sync_from_blender",
                json={"editor_id": "synth:actor_a", "target_core": True, "exported_vpaths": [], "data_patch": {}},
            )
            self.assertEqual(r_deny.status_code, 403)
            r_deny_force = client.post(
                "/api/oasis/ck/forge3d/sync_from_blender",
                json={"editor_id": "synth:actor_a", "target_core": True, "allow_core_edit": True, "exported_vpaths": [], "data_patch": {}},
            )
            self.assertEqual(r_deny_force.status_code, 403)

            # Reject cross-type sync BEFORE writing anything to disk (HTTP 409)
            with tempfile.TemporaryDirectory(prefix="oasis_sync_recipe_") as s_td:
                s_root = Path(s_td)
                s_plug = s_root / "synth_mod.oesp"
                (s_plug / "records/actors").mkdir(parents=True, exist_ok=True)
                orig_ensure_active = oasis_routes._ensure_active_plugin
                orig_run_tx = oasis_routes._run_plugin_tx
                try:
                    oasis_routes._ensure_active_plugin = lambda: s_plug
                    oasis_routes._run_plugin_tx = lambda fn: fn()

                    r_mismatch = client.post(
                        "/api/oasis/ck/forge3d/sync_from_blender",
                        json={
                            "editor_id": "synth:actor_a",
                            "record_type": "Animation",
                            "exported_vpaths": [],
                            "data_patch": {"clip_name": "bad", "clip_path": "animations/idle.glb", "duration_s": 1.0},
                            "recompile_opak": False,
                        },
                    )
                    self.assertEqual(r_mismatch.status_code, 409)
                    self.assertFalse((s_plug / "records/animations/synth_actor_a.yaml").exists())

                    r_new_anim = client.post(
                        "/api/oasis/ck/forge3d/sync_from_blender",
                        json={
                            "editor_id": "synth_mod:anim_custom_wave",
                            "record_type": "Animation",
                            "create_if_missing": True,
                            "exported_vpaths": [],
                            "data_patch": {"clip_name": "custom_wave", "clip_path": "animations/custom_wave.glb", "duration_s": 1.0, "looping": True},
                            "recompile_opak": False,
                        },
                    )
                    self.assertEqual(r_new_anim.status_code, 200, r_new_anim.get_data(as_text=True))
                    new_anim_doc = yaml.safe_load((s_plug / "records/animations/synth_mod_anim_custom_wave.yaml").read_text(encoding="utf-8"))
                    self.assertEqual(new_anim_doc["record_type"], "Animation")
                    self.assertEqual(new_anim_doc["editor_id"], "synth_mod:anim_custom_wave")

                    r_ok = client.post(
                        "/api/oasis/ck/forge3d/sync_from_blender",
                        json={
                            "editor_id": "synth:actor_a",
                            "record_type": "Actor",
                            "exported_vpaths": [],
                            "data_patch": {
                                "studio_body_sliders": {"waist_width": 0.75},
                                "studio_face_sliders": {"elf_ears": 0.9},
                            },
                            "recompile_opak": False,
                        },
                    )
                    self.assertEqual(r_ok.status_code, 200, r_ok.get_data(as_text=True))
                    rev1 = int(r_ok.get_json()["server_asset_rev"])
                    self.assertGreater(rev1, rev0)
                    actor_yaml = s_plug / "records/actors/synth_actor_a.yaml"
                    saved_doc = yaml.safe_load(actor_yaml.read_text(encoding="utf-8"))
                    self.assertEqual(saved_doc["data"]["studio_body_sliders"], {"waist_width": 0.75})
                    self.assertEqual(saved_doc["data"]["studio_face_sliders"], {"elf_ears": 0.9})

                    # Explicit empty {} overrides/clears master saved sliders when overriding
                    r_clr = client.post(
                        "/api/oasis/ck/forge3d/sync_from_blender",
                        json={
                            "editor_id": "synth:actor_a",
                            "record_type": "Actor",
                            "exported_vpaths": [],
                            "data_patch": {"studio_body_sliders": {}},
                            "recompile_opak": False,
                        },
                    )
                    self.assertEqual(r_clr.status_code, 200, r_clr.get_data(as_text=True))
                    cleared_doc = yaml.safe_load(actor_yaml.read_text(encoding="utf-8"))
                    self.assertEqual(cleared_doc["data"]["studio_body_sliders"], {})
                    self.assertEqual(cleared_doc["data"]["studio_face_sliders"], {"elf_ears": 0.9})
                finally:
                    oasis_routes._ensure_active_plugin = orig_ensure_active
                    oasis_routes._run_plugin_tx = orig_run_tx
        finally:
            oasis_routes._read_opak_payload = orig_read
            oasis_routes.build_ck_catalog = orig_build
            oasis_routes.ensure_world_compiled = orig_compile

    def test_open_dcc_split_packages_and_data_plugins_no_factory_reset(self) -> None:
        import shutil
        from oasis import forge3d

        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_split_vfs_") as td:
            root = Path(td)
            pkg_root = root / "packages" / "oasis" / "plugins"
            dat_root = root / "data" / "oasis" / "plugins"
            pkg_root.mkdir(parents=True)
            dat_root.mkdir(parents=True)

            # Build single workspace under scratch then move synth_mod to data/oasis/plugins (split layout!)
            ws = _build_synthetic_workspace(pkg_root)
            mod_dst = dat_root / "synth_mod.oesp"
            shutil.move(str(ws["mod"]), str(mod_dst))
            lo_path = dat_root / "loadorder.yaml"
            lo_path.write_text(
                "schema_version: 1\nactive_plugin: synth_mod.oesp\nplugins:\n  - path: synth_base.oesm\n    enabled: true\n  - path: synth_mod.oesp\n    enabled: true\n",
                encoding="utf-8",
            )

            job_payload = {
                "repo_root": str(root),
                "loadorder_path": str(lo_path),
                "plugin_dirs": [str(ws["base"]), str(mod_dst)],
                "server_url": "",
                "active_tab": "BODYSLIDE",
                "editor_id": "synth_mod:actor_test",
                "record_type": "Actor",
                "record_data": {
                    "sex": "female",
                    "height_m": 1.702,
                    "scale": 1.0,
                    "body_morphs": {"female": 1.0},
                    "body_meshes": {
                        "body": "meshes/actors/humanoid/body_base.glb",
                        "head": "meshes/actors/humanoid/heads/head_default.glb",
                        "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
                    },
                },
            }
            staged = forge3d.launch_oasis_studio(job_payload, repo_root=root, stage_only=True)
            self.assertFalse(staged["use_factory_startup"])
            boot_path = Path(staged["boot_path"])
            boot_src = boot_path.read_text(encoding="utf-8")
            self.assertNotIn("read_factory_settings", boot_src)
            self.assertNotIn("--factory-startup", boot_src)

            rep_path = root / "split_probe.json"
            probe_py = root / "probe_split.py"
            probe_py.write_text(
                f"""
import json, sys
from pathlib import Path
import bpy

# Point oasis_studio import at real repo add-on while keeping split test workspace for VFS
sys.path.insert(0, {json.dumps(str((REPO_ROOT / "packages/oasis/blender").resolve()))})
exec(compile(Path({json.dumps(str(boot_path))}).read_text(encoding="utf-8"), {json.dumps(str(boot_path))}, "exec"), {{"__name__": "__main__"}})

from oasis_studio import bodyslide_ops
st = bpy.context.scene.oasis_studio
arm = bpy.data.objects.get("OasisHumanoid")
assert arm is not None
slots = {{o.get("oasis_slot"): len(o.data.vertices) for o in bpy.data.objects if o.type == "MESH" and o.get("oasis_slot")}}
assert set(["body", "head", "eyes"]).issubset(slots.keys()), slots
assert all(v > 0 for v in slots.values()), slots
assert len(st.sliders) >= 2, len(st.sliders)
assert abs(float(st.actor_scale) - 1.0) < 1e-4
st.actor_scale = 1.2
bpy.context.view_layer.update()
assert [round(float(x), 3) for x in arm.scale] == [1.2, 1.2, 1.2]
exp = bodyslide_ops.export_actor_custom_meshes(bpy.context)
assert abs(exp["data_patch"]["scale"] - 1.2) < 1e-4
Path({json.dumps(str(rep_path))}).write_text(json.dumps({{"ok": True, "slots": slots, "sliders": len(st.sliders), "scale": exp["data_patch"]["scale"]}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(probe_py)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + "\n" + proc.stderr[-2000:])
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertTrue(rep["ok"])
            self.assertGreaterEqual(rep["sliders"], 2)
            self.assertAlmostEqual(rep["scale"], 1.2, places=3)

    def test_gui_tab_auto_revert_strict_scope_zero_poll_and_bind_parity(self) -> None:
        from oasis import forge3d

        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_tab_scope_") as td:
            ws = _build_synthetic_workspace(Path(td))
            rep_path = Path(td) / "tab_scope_report.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()

            driver = Path(td) / "run_tab_scope.py"
            driver.write_text(
                f"""
import json, sys
from pathlib import Path
import bpy
import numpy as np

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()

from oasis_studio import anim_ops, bodyslide_ops, glb_io, rig_ops, sync_ops

st = bpy.context.scene.oasis_studio
st.repo_root = {json.dumps(str(REPO_ROOT))}
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.server_url = ""

# 1. Load actor with pelvis_attachment included alongside body/head/eyes
actor_data = {{
    "skeleton_path": "meshes/actors/humanoid/skeleton.glb",
    "sex": "male",
    "scale": 1.0,
    "body_meshes": {{
        "body": "meshes/actors/humanoid/body_base.glb",
        "head": "meshes/actors/humanoid/heads/head_default.glb",
        "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
        "pelvis": "meshes/actors/humanoid/outfits/synth_tunic.glb",
    }},
}}
with oasis_studio.suppress_updates():
    st.active_tab = "BODYSLIDE"
    st.prev_tab = "BODYSLIDE"
bodyslide_ops.load_actor_into_scene(bpy.context, editor_id="synth_mod:actor_scope", actor_data=actor_data)
body0 = bodyslide_ops._read_mesh_basis_coords(bodyslide_ops.find_actor_slot_obj("body")).copy()

# 2. Edit BodySlide sliders, then switch to HEAD_PARTS WITHOUT exporting -> must auto-revert body!
st.muscular = 0.85
bodyslide_ops.apply_morph_sliders_live(bpy.context)
for sl in st.sliders:
    if sl.tab == "bodyslide":
        sl.value = 0.5
        break
bodyslide_ops.apply_morph_sliders_live(bpy.context)
assert float(bodyslide_ops.find_actor_slot_obj("body").data.shape_keys.key_blocks["muscular"].value) > 0.5

st.active_tab = "HEAD_PARTS"  # triggers _on_active_tab_changed!
assert abs(float(st.muscular)) < 1e-6, f"Expected muscular reverted to 0.0, got {{st.muscular}}"
assert all(abs(float(sl.value)) < 1e-6 for sl in st.sliders if sl.tab == "bodyslide")
body_after_revert = bodyslide_ops._read_mesh_basis_coords(bodyslide_ops.find_actor_slot_obj("body"))
assert float(np.max(np.abs(body_after_revert - body0))) < 1e-6
assert bodyslide_ops.find_actor_slot_obj("pelvis_attachment") is not None

# 3. Switch back to BODYSLIDE, test non-destructive sculpt + Zero All Sliders (sculpt stays!) + Export Body with active = None
st.active_tab = "BODYSLIDE"
bodyslide_ops.toggle_sculpt_lock(bpy.context, target_slot="body")
body_obj = bodyslide_ops.find_actor_slot_obj("body")
kb = body_obj.data.shape_keys.key_blocks["Basis"]
# Pull a lower-torso vertex (away from neck seam rings R0..R3) by +12mm
kb.data[12].co.x += 0.012
body_obj.data.vertices[12].co.x += 0.012
bodyslide_ops.toggle_sculpt_lock(bpy.context, target_slot="body")
for sl in st.sliders:
    if sl.tab == "bodyslide":
        sl.value = 0.4
        break
bodyslide_ops.apply_morph_sliders_live(bpy.context)
# Zero All Sliders must keep sculpted delta at vert 12!
bpy.ops.oasis_studio.reset_sliders(tab="bodyslide")
v20_diff_mm = abs(float(kb.data[12].co.x) - float(body0[12, 0])) * 1000.0
assert v20_diff_mm > 10.0, f"Zero All Sliders wiped sculpted vertex! diff={{v20_diff_mm:.2f}}mm"

# Clear active object (was causing bpy.ops.object.select_all.poll() crash!) and export Body
bpy.context.view_layer.objects.active = None
exp_body = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert exp_body["ok"] and exp_body["scope"] == "body"
assert exp_body["data_patch"]["body_meshes"]["pelvis"] == "meshes/actors/humanoid/outfits/synth_tunic.glb"
assert exp_body["data_patch"]["body_meshes"]["head"] == "meshes/actors/humanoid/heads/head_default.glb"
exported_body_vp = exp_body["data_patch"]["body_meshes"]["body"]
assert "actor_scope_body.glb" in exported_body_vp

# 4. Switch to ANIMATION -> must display the newly exported body & pelvis_attachment, scrub POSE, switch back to REST
st.active_tab = "ANIMATION"
assert bodyslide_ops.find_actor_slot_obj("body").get("oasis_vpath") == exported_body_vp
assert bodyslide_ops.find_actor_slot_obj("pelvis_attachment") is not None
anim_ops.load_animation_into_scene(
    bpy.context,
    editor_id="synth_base:anim_synth_idle",
    anim_data={{"clip_name": "synth_idle", "clip_path": "animations/synth_idle.glb", "looping": True}},
)
assert bodyslide_ops.find_actor_slot_obj("body").get("oasis_vpath") == exported_body_vp
bpy.context.scene.frame_set(3)
bpy.context.view_layer.update()

# Exporting WHILE armature is in POSE mode must still export REST bind pose matching skeleton.glb (< 1e-6)
body_disk_posed = Path({json.dumps(str(Path(td) / "posed_test.glb"))})
skel_disk = Path({json.dumps(str(ws['base']))}) / "meshes/actors/humanoid/skeleton.glb"
rig_ops.export_mesh_object_to_glb(
    bpy.context,
    bodyslide_ops.find_actor_slot_obj("body"),
    bpy.data.objects["OasisHumanoid"],
    body_disk_posed,
    skel_disk,
    export_morph=True,
)
gp, bp = glb_io.parse_glb(body_disk_posed.read_bytes())
gs, bs = glb_io.parse_glb(skel_disk.read_bytes())
pp = glb_io.read_accessor(gp, bp, gp["meshes"][0]["primitives"][0]["attributes"]["POSITION"])
ibmp = glb_io.read_accessor(gp, bp, gp["skins"][0]["inverseBindMatrices"])
ibms = glb_io.read_accessor(gs, bs, gs["skins"][0]["inverseBindMatrices"])
assert float(np.max(np.abs(ibmp - ibms))) < 1e-6, "IBM mismatch vs skeleton.glb"
# Check vertex 0 (foot/base, untouched by sculpt at v20) matches within 0.000mm
assert float(np.linalg.norm(pp[0] - [body0[0, 0], body0[0, 2], -body0[0, 1]])) < 1e-5

# Switching from POSE Animation back to BODYSLIDE must clear action and snap to REST with pelvis_attachment intact
st.active_tab = "BODYSLIDE"
arm = bpy.data.objects["OasisHumanoid"]
assert arm.animation_data is None or arm.animation_data.action is None
assert max(float(pb.rotation_quaternion.rotation_difference((1, 0, 0, 0)).angle) for pb in arm.pose.bones) < 1e-6
assert bodyslide_ops.find_actor_slot_obj("pelvis_attachment") is not None

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{
    "ok": True,
    "sculpt_kept_mm": round(v20_diff_mm, 2),
    "exported_body_vp": exported_body_vp,
    "ibm_diff": float(np.max(np.abs(ibmp - ibms))),
}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + "\n" + proc.stderr[-2000:])
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertTrue(rep["ok"])
            self.assertGreater(rep["sculpt_kept_mm"], 10.0)
            self.assertLess(rep["ibm_diff"], 1e-6)

    def test_non_destructive_slider_recipes_idempotent_export_and_sculpt_orthogonality(self) -> None:
        from oasis import forge3d

        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_nondestructive_") as td:
            ws = _build_synthetic_workspace(Path(td))
            rep_path = Path(td) / "nondestructive_report.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()

            driver = Path(td) / "run_nondestructive.py"
            driver.write_text(
                f"""
import json, sys
from pathlib import Path
import bpy
import numpy as np

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()

from oasis_studio import bodyslide_ops, glb_io, sync_ops

st = bpy.context.scene.oasis_studio
st.repo_root = {json.dumps(str(REPO_ROOT))}
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.server_url = ""
st.editor_id = "synth_mod:actor_recipe"

base_actor_data = {{
    "skeleton_path": "meshes/actors/humanoid/skeleton.glb",
    "sex": "male",
    "scale": 1.0,
    "body_meshes": {{
        "body": "meshes/actors/humanoid/body_base.glb",
        "head": "meshes/actors/humanoid/heads/head_default.glb",
        "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
    }},
}}

# 1. Load clean actor, capture neutral core basis coords
with oasis_studio.suppress_updates():
    st.active_tab = "BODYSLIDE"
    st.prev_tab = "BODYSLIDE"
bodyslide_ops.load_actor_into_scene(bpy.context, editor_id="synth_mod:actor_recipe", actor_data=base_actor_data)
body_neutral = bodyslide_ops._read_mesh_basis_coords(bodyslide_ops.find_actor_slot_obj("body")).copy()
head_neutral = bodyslide_ops._read_mesh_basis_coords(bodyslide_ops.find_actor_slot_obj("head")).copy()

def _get_sl(sid):
    return next(s for s in st.sliders if s.slider_id == sid)

# Verify overdrive min/max bounds (-1.5..1.5) work and return cleanly to 0.75 / 0.90
_get_sl("waist_width").value = 1.25
bodyslide_ops.apply_morph_sliders_live(bpy.context)
assert abs(float(_get_sl("waist_width").value) - 1.25) < 1e-4

_get_sl("waist_width").value = 0.75
_get_sl("elf_ears").value = 0.90
bodyslide_ops.apply_morph_sliders_live(bpy.context)

# 2. Export Body & Export Head -> UI sliders MUST NOT reset to 0.0!
exp1_body = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert abs(float(_get_sl("waist_width").value) - 0.75) < 1e-4, f"Body slider zeroed after export: {{_get_sl('waist_width').value}}"
assert exp1_body["data_patch"]["studio_body_sliders"] == {{"waist_width": 0.75}}

with oasis_studio.suppress_updates():
    st.active_tab = "HEAD_PARTS"
    st.prev_tab = "HEAD_PARTS"
exp1_head = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert abs(float(_get_sl("elf_ears").value) - 0.90) < 1e-4, f"Face slider zeroed after export: {{_get_sl('elf_ears').value}}"
assert exp1_head["data_patch"]["studio_face_sliders"] == {{"elf_ears": 0.9}}

body_vp = exp1_body["data_patch"]["body_meshes"]["body"]
body_disk = Path({json.dumps(str(ws['mod']))}) / Path(*body_vp.split("/"))
g1, b1 = glb_io.parse_glb(body_disk.read_bytes())
pos1 = glb_io.read_accessor(g1, b1, g1["meshes"][0]["primitives"][0]["attributes"]["POSITION"]).copy()

# 3. Export Body a SECOND time -> 0.000000m delta (no double-baking!)
with oasis_studio.suppress_updates():
    st.active_tab = "BODYSLIDE"
    st.prev_tab = "BODYSLIDE"
exp2_body = sync_ops.export_and_sync(bpy.context, notify_server=False)
g2, b2 = glb_io.parse_glb(body_disk.read_bytes())
pos2 = glb_io.read_accessor(g2, b2, g2["meshes"][0]["primitives"][0]["attributes"]["POSITION"]).copy()
double_bake_delta = float(np.max(np.abs(pos2 - pos1)))
assert double_bake_delta < 1e-6, f"Double-bake detected! delta={{double_bake_delta}}"

# 4. Zero-sculpt reload -> Zero All Sliders -> returns < 1e-6m of neutral core base and reverts to body_base.glb!
reloaded_no_sculpt = {{
    "skeleton_path": "meshes/actors/humanoid/skeleton.glb",
    "sex": "male",
    "scale": 1.0,
    "studio_body_sliders": exp2_body["data_patch"]["studio_body_sliders"],
    "studio_face_sliders": exp1_head["data_patch"]["studio_face_sliders"],
    "body_meshes": {{
        "body": body_vp,
        "head": exp1_head["data_patch"]["body_meshes"]["head"],
        "eyes": exp1_head["data_patch"]["body_meshes"]["eyes"],
    }},
}}
bodyslide_ops.load_actor_into_scene(bpy.context, editor_id="synth_mod:actor_recipe", actor_data=reloaded_no_sculpt)
assert abs(float(_get_sl("waist_width").value) - 0.75) < 1e-4
assert abs(float(_get_sl("elf_ears").value) - 0.90) < 1e-4

# Un-exported slider edit followed by tab switch must revert to saved 0.75 (not 0.0!)
_get_sl("waist_width").value = 0.25
bodyslide_ops.apply_morph_sliders_live(bpy.context)
st.active_tab = "HEAD_PARTS"
assert abs(float(_get_sl("waist_width").value) - 0.75) < 1e-4, f"Expected revert to 0.75, got {{_get_sl('waist_width').value}}"
st.active_tab = "BODYSLIDE"

bpy.ops.oasis_studio.reset_sliders(tab="bodyslide")
body_after_zero = bodyslide_ops._read_mesh_basis_coords(bodyslide_ops.find_actor_slot_obj("body"))
zero_err = float(np.max(np.abs(body_after_zero - body_neutral)))
assert zero_err < 1e-5, f"Expected return to neutral core basis after Zero All Sliders, got {{zero_err}}"
exp_reverted = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert exp_reverted["data_patch"]["body_meshes"]["body"] == "meshes/actors/humanoid/body_base.glb"
assert exp_reverted["data_patch"]["studio_body_sliders"] == {{}}

# 5. Freehand sculpt + slider orthogonality across Export -> Reload -> Zero All Sliders!
_get_sl("waist_width").value = 0.75
bodyslide_ops.apply_morph_sliders_live(bpy.context)
bodyslide_ops.toggle_sculpt_lock(bpy.context, target_slot="body")
b_obj = bodyslide_ops.find_actor_slot_obj("body")
b_kb = b_obj.data.shape_keys.key_blocks["Basis"]
b_kb.data[12].co.x += 0.008
b_obj.data.vertices[12].co.x += 0.008
bodyslide_ops.toggle_sculpt_lock(bpy.context, target_slot="body")
exp_sculpt = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert exp_sculpt["data_patch"]["studio_body_sliders"] == {{"waist_width": 0.75}}

bodyslide_ops.load_actor_into_scene(
    bpy.context,
    editor_id="synth_mod:actor_recipe",
    actor_data={{
        "skeleton_path": "meshes/actors/humanoid/skeleton.glb",
        "sex": "male",
        "scale": 1.0,
        "studio_body_sliders": exp_sculpt["data_patch"]["studio_body_sliders"],
        "studio_face_sliders": exp1_head["data_patch"]["studio_face_sliders"],
        "body_meshes": exp_sculpt["data_patch"]["body_meshes"],
    }},
)
assert abs(float(_get_sl("waist_width").value) - 0.75) < 1e-4
bpy.ops.oasis_studio.reset_sliders(tab="bodyslide")
b_after = bodyslide_ops._read_mesh_basis_coords(bodyslide_ops.find_actor_slot_obj("body"))
# Vertex 12 retains its +8mm sculpt offset while other lower-torso slider verts (e.g. 13) return to neutral!
sculpt_err = abs((float(b_after[12, 0]) - float(body_neutral[12, 0])) - 0.008)
other_err = abs(float(b_after[13, 0]) - float(body_neutral[13, 0]))
assert sculpt_err < 5e-5, f"Sculpt offset corrupted on reload+zero: err={{sculpt_err}}"
assert other_err < 5e-5, f"Non-sculpted slider vertex did not zero cleanly: err={{other_err}}"

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{
    "ok": True,
    "double_bake_delta": double_bake_delta,
    "zero_err": zero_err,
    "sculpt_err": sculpt_err,
    "other_err": other_err,
}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + "\n" + proc.stderr[-2000:])
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertTrue(rep["ok"])
            self.assertLess(rep["double_bake_delta"], 1e-6)
            self.assertLess(rep["zero_err"], 1e-5)
            self.assertLess(rep["sculpt_err"], 5e-5)
            self.assertLess(rep["other_err"], 5e-5)

    def test_socket_attachment_export_mount_parity_and_body_tab_scoping(self) -> None:
        """Verify 53-bone socket attachments export compact sub-rigs, track female morph mounts <0.5mm, and scope tabs."""
        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_studio_socket_") as td:
            ws = _build_synthetic_workspace(Path(td))
            skel_p = ws["base"] / "meshes/actors/humanoid/skeleton.glb"
            sg, sbb = glb_io.parse_glb(skel_p.read_bytes())
            sg["extras"] = {
                "sockets": {
                    "head_mount": {"parent_bone": "Head", "local_pos": [0.0, 0.08, 0.0], "local_euler_deg": [0.0, 0.0, 0.0]},
                    "back_mount": {"parent_bone": "Chest", "local_pos": [0.0, 0.14, -0.11], "local_euler_deg": [0.0, 0.0, 0.0]},
                    "pelvis_mount": {"parent_bone": "Pelvis", "local_pos": [0.0, -0.05, 0.08], "local_euler_deg": [0.0, 0.0, 0.0]},
                    "tail_mount": {"parent_bone": "Pelvis", "local_pos": [0.0, 0.03, -0.09], "local_euler_deg": [0.0, 0.0, 0.0]},
                },
                "morph_bone_deltas": {
                    "female": {
                        "Chest": [0.0, -0.02, 0.01],
                        "Pelvis": [0.0, 0.015, 0.0],
                    }
                },
            }
            skel_p.write_bytes(glb_io.pack_glb(sg, sbb))
            (ws["mod"] / "meshes/actors/humanoid/back").mkdir(parents=True, exist_ok=True)
            (ws["mod"] / "meshes/actors/humanoid/tail").mkdir(parents=True, exist_ok=True)
            (ws["mod"] / "meshes/actors/humanoid/pelvis").mkdir(parents=True, exist_ok=True)
            (ws["mod"] / "meshes/actors/humanoid/head_mount").mkdir(parents=True, exist_ok=True)
            (ws["mod"] / "meshes/actors/custom_sub").mkdir(parents=True, exist_ok=True)

            rep_path = Path(td) / "socket_rep.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = Path(td) / "run_socket_test.py"
            driver.write_text(
                f"""
import json, math, sys
from pathlib import Path
import bmesh, bpy
from mathutils import Euler, Vector

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()

from oasis_studio import bodyslide_ops, glb_io, rig_ops, sync_ops

base_dir = Path({json.dumps(str(ws['base']))})
mod_dir = Path({json.dumps(str(ws['mod']))})
skel_p = Path({json.dumps(str(skel_p))})
back_glb = mod_dir / "meshes/actors/humanoid/back/synth_wings.glb"
tail_glb = mod_dir / "meshes/actors/humanoid/tail/synth_tail.glb"
pelvis_glb = mod_dir / "meshes/actors/humanoid/pelvis/synth_pelvis_subrig.glb"
head_mount_glb = mod_dir / "meshes/actors/humanoid/head_mount/synth_horns.glb"
custom_att_glb = mod_dir / "meshes/actors/custom_sub/synth_custom_att.glb"

def _make_subrig(prefix, bone_specs, out_glb, attach_socket, physics_mode):
    arm_d = bpy.data.armatures.new(f"{{prefix}}ArmData")
    arm_o = bpy.data.objects.new(f"{{prefix}}Arm", arm_d)
    bpy.context.scene.collection.objects.link(arm_o)
    bpy.context.view_layer.objects.active = arm_o
    bpy.ops.object.mode_set(mode="EDIT")
    created = {{}}
    for bn, parent_n, head, tail in bone_specs:
        eb = arm_d.edit_bones.new(bn)
        eb.head = head
        eb.tail = tail
        if parent_n:
            eb.parent = created[parent_n]
        created[bn] = eb
    bpy.ops.object.mode_set(mode="OBJECT")

    md = bpy.data.meshes.new(f"{{prefix}}MeshData")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.06)
    bm.to_mesh(md)
    bm.free()
    # Stretch tip vertices down to -0.075m along -Z when testing Anatomy chain
    if len(bone_specs) == 5:
        for i in (2, 3, 6, 7):
            md.vertices[i].co.z = -0.075
    mo = bpy.data.objects.new(f"{{prefix}}Mesh", md)
    bpy.context.scene.collection.objects.link(mo)
    mo.parent = arm_o
    mod = mo.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_o
    for idx, (bn, _, _, _) in enumerate(bone_specs):
        vg = mo.vertex_groups.new(name=bn)
        if len(bone_specs) == 5:
            if idx == 0:
                vg.add([0, 1, 4, 5], 1.0, "REPLACE")
            elif idx == 4:
                vg.add([2, 3, 6, 7], 1.0, "REPLACE")
        else:
            vids = [v.index for v in md.vertices] if idx == 0 else ([0, 1] if idx == 1 else [2, 3])
            vg.add(vids, 0.7 if idx == 0 else 0.5, "REPLACE")

    rig_ops.export_socket_attachment_to_glb(
        bpy.context,
        mo,
        arm_o,
        out_glb,
        attach_socket=attach_socket,
        physics_mode=physics_mode,
        export_morph=False,
    )
    bpy.data.objects.remove(mo, do_unlink=True)
    bpy.data.objects.remove(arm_o, do_unlink=True)

_make_subrig(
    "Wing",
    [
        ("WingMount", None, (0.0, 0.0, 0.0), (0.0, 0.05, 0.0)),
        ("WingMid.L", "WingMount", (0.08, 0.02, 0.02), (0.20, 0.05, 0.05)),
        ("WingTip.L", "WingMid.L", (0.20, 0.05, 0.05), (0.34, 0.08, 0.06)),
    ],
    back_glb,
    "back_mount",
    "wings",
)
_make_subrig(
    "Tail",
    [
        ("TailRoot", None, (0.0, 0.0, 0.0), (0.0, 0.08, -0.02)),
        ("TailTip", "TailRoot", (0.0, 0.08, -0.02), (0.0, 0.18, -0.04)),
    ],
    tail_glb,
    "tail_mount",
    "chain",
)
_make_subrig(
    "HeadAtt",
    [
        ("HeadAttRoot", None, (0.0, 0.0, 0.0), (0.0, 0.0, 0.05)),
        ("HornTip", "HeadAttRoot", (0.0, 0.0, 0.05), (0.03, 0.0, 0.12)),
    ],
    head_mount_glb,
    "head_mount",
    "none",
)
_make_subrig(
    "Pelvis5Bone",
    [
        ("PelvisRoot", None, (0.0, 0.0, 0.0), (0.0, 0.0, 0.02)),
        ("Scrotum", "PelvisRoot", (0.0, 0.004, -0.026), (0.0, 0.004, -0.045)),
        ("Anatomy.1", "PelvisRoot", (0.0, -0.020, -0.008), (0.0, -0.035, -0.028)),
        ("Anatomy.2", "Anatomy.1", (0.0, -0.035, -0.028), (0.0, -0.047, -0.048)),
        ("Anatomy.3", "Anatomy.2", (0.0, -0.047, -0.048), (0.0, -0.056, -0.068)),
    ],
    pelvis_glb,
    "pelvis_mount",
    "pelvis_pendulum",
)
_make_subrig(
    "PelvisAtt",
    [
        ("PelvisMount", None, (0.0, 0.0, 0.0), (0.0, -0.04, 0.0)),
        ("Anatomy.1", "PelvisMount", (0.0, -0.04, 0.0), (0.0, -0.10, -0.02)),
    ],
    custom_att_glb,
    "pelvis_mount",
    "pelvis_pendulum",
)

# 1. Standalone Blender glTF import checks:
#    a) 3-bone back subrig (<= 7 bones, 0 Icospheres)
before_sa = set(bpy.data.objects)
bpy.ops.import_scene.gltf(filepath=str(back_glb), disable_bone_shape=True, merge_vertices=False)
added_sa = [o for o in bpy.data.objects if o not in before_sa]
icos = [o for o in added_sa if o.type == "MESH" and o.name.startswith("Icosphere")]
arms_sa = [o for o in added_sa if o.type == "ARMATURE"]
assert len(icos) == 0, f"Unexpected Icosphere helpers: {{[o.name for o in icos]}}"
assert len(arms_sa) == 1 and len(arms_sa[0].data.bones) == 3, f"Expected 3 local bones, got {{[len(a.data.bones) for a in arms_sa]}}"
for o in added_sa:
    if o.name in bpy.data.objects:
        bpy.data.objects.remove(o, do_unlink=True)

#    b) 5-bone pelvis subrig standalone import + Pose Mode rotation > 15mm tip displacement
import numpy as _np
before_p5 = set(bpy.data.objects)
bpy.ops.import_scene.gltf(filepath=str(pelvis_glb), disable_bone_shape=True, merge_vertices=False)
added_p5 = [o for o in bpy.data.objects if o not in before_p5]
p5_arms = [o for o in added_p5 if o.type == "ARMATURE"]
p5_meshes = [o for o in added_p5 if o.type == "MESH" and not o.name.startswith("Icosphere")]
assert len(p5_arms) == 1 and len(p5_meshes) == 1
p5_arm, p5_mesh = p5_arms[0], p5_meshes[0]
assert set(b.name for b in p5_arm.data.bones) == {{"PelvisRoot", "Scrotum", "Anatomy.1", "Anatomy.2", "Anatomy.3"}} and len(p5_arm.data.bones) == 5
assert any(m.type == "ARMATURE" and m.object == p5_arm for m in p5_mesh.modifiers)
dg_p0 = bpy.context.evaluated_depsgraph_get()
ev_p0 = p5_mesh.evaluated_get(dg_p0)
co_p0 = _np.array([ev_p0.matrix_world @ v.co for v in ev_p0.data.vertices], dtype=_np.float64)
p5_arm.data.pose_position = "POSE"
for bn, deg in (("Anatomy.1", 25.0), ("Anatomy.2", 20.0), ("Anatomy.3", 15.0)):
    pb = p5_arm.pose.bones[bn]
    pb.rotation_mode = "XYZ"
    pb.rotation_euler = Euler((math.radians(deg), 0.0, 0.0), "XYZ")
bpy.context.view_layer.update()
dg_p1 = bpy.context.evaluated_depsgraph_get()
ev_p1 = p5_mesh.evaluated_get(dg_p1)
co_p1 = _np.array([ev_p1.matrix_world @ v.co for v in ev_p1.data.vertices], dtype=_np.float64)
pelvis_tip_disp_mm = float(_np.max(_np.linalg.norm(co_p1 - co_p0, axis=1))) * 1000.0
assert pelvis_tip_disp_mm > 15.0, f"Expected 5-bone pelvis subrig tip disp > 15mm, got {{pelvis_tip_disp_mm:.2f}}mm"
for o in added_p5:
    if o.name in bpy.data.objects:
        bpy.data.objects.remove(o, do_unlink=True)

# 2. Configure job on Oasis Studio & load actor with canonical/legacy alias slots (wings -> part_back, pelvis_attachment -> part_pelvis)
st = bpy.context.scene.oasis_studio
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.plugin_dirs_json = json.dumps([str(base_dir), str(mod_dir)])
st.editor_id = "synth_mod:actor_socket"
st.record_type = "Actor"
st.female = 0.0
init_body_meshes = {{
    "body": "meshes/actors/humanoid/body_base.glb",
    "head": "meshes/actors/humanoid/heads/head_default.glb",
    "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
    "head_mount": "meshes/actors/humanoid/head_mount/synth_horns.glb",
    "wings": "meshes/actors/humanoid/back/synth_wings.glb",
    "pelvis_attachment": "meshes/actors/custom_sub/synth_custom_att.glb",
}}
bodyslide_ops.load_actor_into_scene(
    bpy.context,
    editor_id="synth_mod:actor_socket",
    actor_data={{"body_meshes": init_body_meshes, "body_morphs": {{"female": 0.0}}}},
)
arm = bpy.data.objects.get("OasisHumanoid")
assert arm is not None
# Socket-named dropdown properties must initialize to equipped VFS paths (even legacy keys & custom subdirs), NEVER __NONE__
assert st.part_back == "meshes/actors/humanoid/back/synth_wings.glb", f"part_back was {{st.part_back!r}}"
assert st.part_pelvis == "meshes/actors/custom_sub/synth_custom_att.glb", f"part_pelvis was {{st.part_pelvis!r}}"
assert st.part_head_mount == "meshes/actors/humanoid/head_mount/synth_horns.glb", f"part_head_mount was {{st.part_head_mount!r}}"

# Reject exporting a socket attachment bound to OasisHumanoid
try:
    rig_ops.export_socket_attachment_to_glb(
        bpy.context,
        bodyslide_ops.find_actor_slot_obj("body"),
        arm,
        mod_dir / "meshes/actors/humanoid/back/bad.glb",
        attach_socket="back_mount",
    )
    raise AssertionError("Expected ValueError when exporting OasisHumanoid as socket attachment")
except ValueError:
    pass

# Verify live dropdown swap removes & respawns socket-mounted attachment in viewport
st.part_back = "__NONE__"
assert bodyslide_ops.find_actor_slot_obj("back") is None, "Dropdown __NONE__ should clear back mesh"
st.part_back = "meshes/actors/humanoid/back/synth_wings.glb"
wing_mesh = bodyslide_ops.find_actor_slot_obj("back")
assert wing_mesh is not None
wing_arm = wing_mesh.parent if (wing_mesh.parent and wing_mesh.parent != arm and wing_mesh.parent.type == "ARMATURE") else None
assert wing_arm is not None, "Expected local wing armature mounted to back_mount"

_, exp_m0 = rig_ops.resolve_socket_bl_matrix(skel_p, "back_mount", 0.0)
bpy.context.view_layer.update()
mount_err0_mm = float((wing_arm.matrix_world.translation - exp_m0.translation).length) * 1000.0
assert mount_err0_mm < 0.5, f"Male back_mount parity err={{mount_err0_mm:.4f}}mm"

# 3. Dial female = 1.0 and check automatic socket mount tracking
st.female = 1.0
bodyslide_ops.apply_morph_sliders_live(bpy.context)
_, exp_m1 = rig_ops.resolve_socket_bl_matrix(skel_p, "back_mount", 1.0)
bpy.context.view_layer.update()
shift_mm = float((exp_m1.translation - exp_m0.translation).length) * 1000.0
mount_err1_mm = float((wing_arm.matrix_world.translation - exp_m1.translation).length) * 1000.0
assert shift_mm > 5.0 and mount_err1_mm < 0.5, f"Female back_mount tracking failed: shift={{shift_mm:.2f}}mm err={{mount_err1_mm:.4f}}mm"

# 4. Verify HEAD_PARTS scope preserves saved body modular slots and syncs head_mount, while BODYSLIDE syncs canonical back/tail/pelvis
bodyslide_ops.swap_modular_part(bpy.context, "back", "")
with oasis_studio.suppress_updates():
    st.active_tab = "HEAD_PARTS"
    st.prev_tab = "HEAD_PARTS"
head_exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert head_exp["ok"] and head_exp["scope"] == "head_parts"
assert head_exp["data_patch"].get("body_meshes", {{}}).get("back") == "meshes/actors/humanoid/back/synth_wings.glb"
assert head_exp["data_patch"].get("body_meshes", {{}}).get("head_mount") == "meshes/actors/humanoid/head_mount/synth_horns.glb"

bodyslide_ops.swap_modular_part(bpy.context, "back", "meshes/actors/humanoid/back/synth_wings.glb")
bodyslide_ops.swap_modular_part(bpy.context, "tail", "meshes/actors/humanoid/tail/synth_tail.glb")
bodyslide_ops.swap_modular_part(bpy.context, "pelvis", "meshes/actors/humanoid/pelvis/synth_pelvis_subrig.glb")
with oasis_studio.suppress_updates():
    st.active_tab = "BODYSLIDE"
    st.prev_tab = "BODYSLIDE"
body_exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert body_exp["ok"] and body_exp["scope"] == "body"
bm = body_exp["data_patch"]["body_meshes"]
assert bm.get("back") == "meshes/actors/humanoid/back/synth_wings.glb", bm
assert bm.get("tail") == "meshes/actors/humanoid/tail/synth_tail.glb", bm
assert bm.get("pelvis") == "meshes/actors/humanoid/pelvis/synth_pelvis_subrig.glb", bm
assert "wings" not in bm and "pelvis_attachment" not in bm, bm

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{
    "mount_err0_mm": round(mount_err0_mm, 6),
    "mount_err1_mm": round(mount_err1_mm, 6),
    "shift_mm": round(shift_mm, 3),
    "pelvis_tip_disp_mm": round(pelvis_tip_disp_mm, 2),
}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertLess(rep["mount_err0_mm"], 0.5)
            self.assertLess(rep["mount_err1_mm"], 0.5)

    def test_unified_stage_hidden_rig_export_and_pose_deformation(self) -> None:
        """Verify hidden-rig export keeps skinning, tabs use one single rig without clones, and Animation deforms live body."""
        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_studio_stage_") as td:
            ws = _build_synthetic_workspace(Path(td))
            rep_path = Path(td) / "stage_rep.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            hidden_export_glb = Path(td) / "hidden_body_export.glb"
            driver = Path(td) / "run_stage_test.py"
            driver.write_text(
                f"""
import json, sys
from pathlib import Path
import bpy
import numpy as np

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()

from oasis_studio import anim_ops, bodyslide_ops, glb_io, outfit_ops, rig_ops, sync_ops, vfs_io

st = bpy.context.scene.oasis_studio
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.plugin_dirs_json = json.dumps([str(Path({json.dumps(str(ws['base']))})), str(Path({json.dumps(str(ws['mod']))}))])
st.editor_id = "synth_mod:actor_stage"
st.record_type = "Actor"

bodyslide_ops.load_actor_into_scene(bpy.context, editor_id="synth_mod:actor_stage")
arm = bpy.data.objects["OasisHumanoid"]
body_obj = bodyslide_ops.find_actor_slot_obj("body")
assert arm.data.pose_position == "REST"

# 1. Hiding OasisHumanoid in viewport/Outliner must NEVER cause export_mesh_object_to_glb to drop skinning
arm.hide_viewport = True
arm.hide_set(True)
skel_p = Path({json.dumps(str(ws['base']))}) / "meshes/actors/humanoid/skeleton.glb"
out_glb = Path({json.dumps(str(hidden_export_glb))})
rig_ops.export_mesh_object_to_glb(bpy.context, body_obj, arm, out_glb, skel_p, export_morph=True)
assert arm.hide_viewport is True and arm.hide_get() is True, "Expected hidden visibility restored after export"
arm.hide_viewport = False
arm.hide_set(False)
hg, hb = glb_io.parse_glb(out_glb.read_bytes())
assert len(hg.get("skins") or []) == 1 and len(hg["skins"][0]["joints"]) == 10, hg.get("skins")
hprim = hg["meshes"][0]["primitives"][0]
assert "JOINTS_0" in hprim["attributes"] and "WEIGHTS_0" in hprim["attributes"]
hw = glb_io.read_accessor(hg, hb, int(hprim["attributes"]["WEIGHTS_0"]))
assert float(hw.sum(axis=1).min()) > 0.99

# 2. Switch BODYSLIDE -> OUTFIT -> ANIMATION: zero ReferenceMannequin / Ref_* / Preview_* clones, single OasisHumanoid
st.active_tab = "OUTFIT"
assert not any(o.get("oasis_reference_body") or o.name.startswith("Ref_") for o in bpy.data.objects), [o.name for o in bpy.data.objects]
assert "ReferenceMannequin" not in bpy.data.collections
assert [o.name for o in bpy.data.objects if o.type == "ARMATURE"] == ["OasisHumanoid"]
arm = bpy.data.objects["OasisHumanoid"]
body_obj = bodyslide_ops.find_actor_slot_obj("body")
assert body_obj is not None and outfit_ops._get_fit_mannequin_objs(bpy.context).get("body") == body_obj

st.active_tab = "ANIMATION"
assert not any(o.name.startswith("Preview_") for o in bpy.data.objects), [o.name for o in bpy.data.objects]
assert not any(o.get("oasis_reference_body") or o.name.startswith("Ref_") for o in bpy.data.objects)
assert [o.name for o in bpy.data.objects if o.type == "ARMATURE"] == ["OasisHumanoid"]
assert bpy.data.objects["OasisHumanoid"] == arm
assert bodyslide_ops.find_actor_slot_obj("body") == body_obj

rest_co = np.array([v.co.copy() for v in body_obj.data.vertices], dtype=np.float64)
anim_ops.load_animation_into_scene(
    bpy.context,
    editor_id="synth_base:anim_synth_idle",
    anim_data={{"clip_name": "synth_idle", "clip_path": "animations/synth_idle.glb", "looping": True}},
)
assert arm.data.pose_position == "POSE"
assert not any(o.name.startswith("Preview_") for o in bpy.data.objects)
assert bodyslide_ops.find_actor_slot_obj("body") == body_obj
bpy.context.scene.frame_set(15)
bpy.context.view_layer.update()
dg = bpy.context.evaluated_depsgraph_get()
ev_body = body_obj.evaluated_get(dg)
posed_co = np.array([v.co.copy() for v in ev_body.data.vertices], dtype=np.float64)
pose_disp_mm = float(np.max(np.linalg.norm(posed_co - rest_co, axis=1))) * 1000.0
assert pose_disp_mm > 5.0, f"Expected live depsgraph deformation > 5mm on posed body, got {{pose_disp_mm:.3f}}mm"

# 3. Leaving ANIMATION must clear Action and snap back to REST
st.active_tab = "BODYSLIDE"
assert arm.data.pose_position == "REST"
assert arm.animation_data is None or arm.animation_data.action is None

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{"pose_disp_mm": round(pose_disp_mm, 3)}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertGreater(rep["pose_disp_mm"], 5.0)

    def test_anim_basis_morphed_rig_parity_roundtrip_and_idempotent_names(self) -> None:
        """Verify morphed rest rig + non-identity rest_rot basis conversion (<0.5mm), 1e-4 roundtrip, and non-stacking names."""
        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_studio_basis_") as td:
            ws = _build_synthetic_workspace(Path(td))
            # Build synthetic skeleton with non-identity rest_rot (30 deg Z) + morph_bone_deltas.female (60mm shift!)
            skel_p = ws["base"] / "meshes/actors/humanoid/skeleton.glb"
            body_p = ws["base"] / "meshes/actors/humanoid/body_base.glb"
            clip_p = ws["base"] / "animations/synth_idle.glb"

            q30 = [0.0, 0.0, math.sin(math.radians(15.0)), math.cos(math.radians(15.0))]
            rot_bones = [
                {"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0], "rest_rot": [0.0, 0.0, 0.0, 1.0]},
                {"name": "Pelvis", "parent": "Root", "rest_pos": [0.0, 0.95, 0.0], "rest_rot": [0.0, 0.0, 0.0, 1.0]},
                {"name": "Chest", "parent": "Pelvis", "rest_pos": [0.0, 0.42, 0.0], "rest_rot": [0.0, 0.0, 0.0, 1.0]},
                {"name": "UpperArm.L", "parent": "Chest", "rest_pos": [0.18, 0.12, 0.0], "rest_rot": q30},
                {"name": "Finger1.L", "parent": "UpperArm.L", "rest_pos": [0.45, 0.0, 0.0], "rest_rot": q30},
            ]
            # Write synthetic skeleton GLB with non-identity rotation nodes + female bone delta using pure numpy
            def _trs_mat(t, q):
                qx, qy, qz, qw = q
                m = np.eye(4, dtype=np.float64)
                m[0, 0] = 1 - 2*(qy*qy + qz*qz); m[0, 1] = 2*(qx*qy - qz*qw); m[0, 2] = 2*(qx*qz + qy*qw)
                m[1, 0] = 2*(qx*qy + qz*qw); m[1, 1] = 1 - 2*(qx*qx + qz*qz); m[1, 2] = 2*(qy*qz - qx*qw)
                m[2, 0] = 2*(qx*qz - qy*qw); m[2, 1] = 2*(qy*qz + qx*qw); m[2, 2] = 1 - 2*(qx*qx + qy*qy)
                m[0, 3], m[1, 3], m[2, 3] = t
                return m

            name_to_i = {b["name"]: i for i, b in enumerate(rot_bones)}
            ch = {b["name"]: [] for b in rot_bones}
            for b in rot_bones:
                if b["parent"] in ch:
                    ch[b["parent"]].append(name_to_i[b["name"]])
            s_nodes = []
            world_m = {}
            ibms = []
            for b in rot_bones:
                rr = b["rest_rot"]
                m_rel = _trs_mat(b["rest_pos"], rr)
                m_w = (world_m[b["parent"]] @ m_rel) if b["parent"] else m_rel
                world_m[b["name"]] = m_w
                ibms.append(np.linalg.inv(m_w).T.astype("<f4"))
                nd = {"name": b["name"], "translation": b["rest_pos"], "rotation": rr}
                if ch[b["name"]]:
                    nd["children"] = ch[b["name"]]
                s_nodes.append(nd)
            ibm_bytes = np.stack(ibms, axis=0).astype("<f4").tobytes()
            s_gltf = {
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": [0]}],
                "nodes": s_nodes,
                "skins": [{"name": "SynthRig", "joints": list(range(len(rot_bones))), "inverseBindMatrices": 0}],
                "buffers": [{"byteLength": len(ibm_bytes)}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(ibm_bytes)}],
                "accessors": [{"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": len(rot_bones), "type": "MAT4"}],
                "extras": {
                    "morph_bone_deltas": {
                        "female": {
                            "UpperArm.L": [-0.06, -0.02, 0.0],
                            "Finger1.L": [0.0, 0.03, -0.02],
                        }
                    }
                },
            }
            skel_p.write_bytes(glb_io.pack_glb(s_gltf, ibm_bytes))

            # Build matching skinned + morphed body mesh for rot_bones
            verts, faces = _make_cylinder(0.0, 1.55, 0.14, n_seg=8, n_rings=6)
            joints = np.zeros((len(verts), 4), dtype=np.uint8)
            weights = np.zeros((len(verts), 4), dtype=np.float32)
            weights[:, 0] = 1.0
            for vi, pt in enumerate(verts):
                if pt[1] > 1.35 and (vi % 4 == 0):
                    verts[vi] = [0.65, 1.50, 0.02]
                    joints[vi, 0] = 4  # Finger1.L
                elif pt[1] > 1.20:
                    joints[vi, 0] = 3  # UpperArm.L
                elif pt[1] > 1.00:
                    joints[vi, 0] = 2  # Chest
                else:
                    joints[vi, 0] = 1  # Pelvis
            fem_delta = np.zeros_like(verts)
            fem_delta[:, 0] = -0.03
            body_p.write_bytes(
                _pack_simple_glb(
                    verts,
                    faces,
                    joints=joints,
                    weights=weights,
                    skel_bones=[{"name": b["name"], "parent": b["parent"], "rest_pos": b["rest_pos"], "world_pos": world_m[b["name"]][:3, 3].tolist()} for b in rot_bones],
                    morph_deltas={"female": fem_delta},
                )
            )
            glb_io.canonicalize_skinned_glb_to_skeleton(body_p, skel_p, require_skin=True)

            # Build animated clip rotating Pelvis, UpperArm.L (-65 deg), Finger1.L (-45 deg) + Pelvis translation
            times = np.array([0.0, 0.5, 1.0], dtype=np.float32)
            def _q_z(deg):
                r = math.radians(deg) * 0.5
                return [0.0, 0.0, math.sin(r), math.cos(r)]
            def _q_mul(q1, q2):
                x1,y1,z1,w1 = q1; x2,y2,z2,w2 = q2
                return [
                    w1*x2 + x1*w2 + y1*z2 - z1*y2,
                    w1*y2 - x1*z2 + y1*w2 + z1*x2,
                    w1*z2 + x1*y2 - y1*x2 + z1*w2,
                    w1*w2 - x1*x2 - y1*y2 - z1*z2,
                ]
            ua0 = _q_mul(q30, _q_z(-55.0))
            ua1 = _q_mul(q30, _q_z(-75.0))
            fg0 = _q_mul(q30, _q_z(-35.0))
            fg1 = _q_mul(q30, _q_z(-55.0))
            pv0 = [0.0, 0.95, 0.0]; pv1 = [0.02, 0.92, 0.03]

            abuf = bytearray(); abvs = []; aaccs = []
            def _add_anim(arr, atype, mm=False):
                off = len(abuf)
                raw = np.asarray(arr, dtype="<f4").tobytes()
                abuf.extend(raw)
                abvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(raw)})
                acc = {"bufferView": len(abvs)-1, "byteOffset": 0, "componentType": 5126, "count": len(arr), "type": atype}
                if mm:
                    acc["min"] = [float(np.min(arr))]; acc["max"] = [float(np.max(arr))]
                aaccs.append(acc)
                return len(aaccs)-1

            t_acc = _add_anim(times, "SCALAR", True)
            ua_acc = _add_anim([ua0, ua1, ua0], "VEC4")
            fg_acc = _add_anim([fg0, fg1, fg0], "VEC4")
            pv_acc = _add_anim([pv0, pv1, pv0], "VEC3")
            clip_p.write_bytes(glb_io.pack_glb({
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": [0]}],
                "nodes": s_nodes,
                "animations": [{
                    "name": "synth_idle",
                    "samplers": [
                        {"input": t_acc, "interpolation": "LINEAR", "output": ua_acc},
                        {"input": t_acc, "interpolation": "LINEAR", "output": fg_acc},
                        {"input": t_acc, "interpolation": "LINEAR", "output": pv_acc},
                    ],
                    "channels": [
                        {"sampler": 0, "target": {"node": 3, "path": "rotation"}},
                        {"sampler": 1, "target": {"node": 4, "path": "rotation"}},
                        {"sampler": 2, "target": {"node": 1, "path": "translation"}},
                    ],
                    "extras": {"looping": True},
                }],
                "buffers": [{"byteLength": len(abuf)}],
                "bufferViews": abvs,
                "accessors": aaccs,
            }, abuf))

            rep_path = Path(td) / "basis_rep.json"
            rt_clip_p = Path(td) / "roundtrip_idle.glb"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = Path(td) / "run_basis_test.py"
            driver.write_text(
                f"""
import json, math, sys
from pathlib import Path
import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()
from oasis_studio import anim_ops, bodyslide_ops, glb_io, rig_ops

st = bpy.context.scene.oasis_studio
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.plugin_dirs_json = json.dumps([str(Path({json.dumps(str(ws['base']))})), str(Path({json.dumps(str(ws['mod']))}))])
st.editor_id = "synth_mod:actor_basis"
st.record_type = "Actor"

skel_p = Path({json.dumps(str(skel_p))})
body_p = Path({json.dumps(str(body_p))})
clip_p = Path({json.dumps(str(clip_p))})

# 1. Repeat load + export 5 cycles to ensure ZERO body_body_ or OasisHumanoid.001 accumulation
for cyc in range(5):
    bodyslide_ops.load_actor_into_scene(
        bpy.context,
        editor_id="synth_mod:actor_basis",
        actor_data={{"sex": "female", "body_morphs": {{"female": 1.0}}, "body_meshes": {{"body": "meshes/actors/humanoid/body_base.glb", "head": "meshes/actors/humanoid/heads/head_default.glb", "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb"}}}},
    )
    arm_names = [o.name for o in bpy.data.objects if o.type == "ARMATURE"]
    assert arm_names == ["OasisHumanoid"], f"Cycle {{cyc}} bad arm names: {{arm_names}}"
    bobj = bodyslide_ops.find_actor_slot_obj("body")
    hobj = bodyslide_ops.find_actor_slot_obj("head")
    eobj = bodyslide_ops.find_actor_slot_obj("eyes")
    assert not bobj.name.startswith("body_body_"), bobj.name
    assert not hobj.name.startswith("head_head_"), hobj.name
    assert not eobj.name.startswith("eyes_eyes_"), eobj.name
    if cyc < 4:
        rig_ops.export_mesh_object_to_glb(bpy.context, bobj, bpy.data.objects["OasisHumanoid"], Path({json.dumps(str(td))}) / f"tmp_{{cyc}}.glb", skel_p)

st.active_tab = "ANIMATION"
arm = bpy.data.objects["OasisHumanoid"]
bobj = bodyslide_ops.find_actor_slot_obj("body")
anim_ops.load_animation_into_scene(
    bpy.context,
    editor_id="synth_base:anim_synth_idle",
    anim_data={{"clip_name": "synth_idle", "clip_path": "animations/synth_idle.glb", "looping": True}},
)

# 2. Compare Blender evaluated depsgraph vs pure morphed glTF matrix skinning at frame 0 & frame 15
parsed = anim_ops._parse_clip_glb(clip_p)
info = rig_ops.compute_morphed_skeleton_rest(skel_p, {{"female": 1.0}})
skel = info["skel"]
bg, bb = glb_io.parse_glb(body_p.read_bytes())
prim = bg["meshes"][0]["primitives"][0]
j0 = glb_io.read_accessor(bg, bb, int(prim["attributes"]["JOINTS_0"]))
w0 = glb_io.read_accessor(bg, bb, int(prim["attributes"]["WEIGHTS_0"]))
pos0 = glb_io.read_accessor(bg, bb, int(prim["attributes"]["POSITION"])).astype(np.float64)
tnames = (bg["meshes"][0].get("extras") or {{}}).get("targetNames") or []
if "female" in tnames:
    ti = tnames.index("female")
    pos0 = pos0 + glb_io.read_accessor(bg, bb, int(prim["targets"][ti]["POSITION"])).astype(np.float64)

def _sample_track_q(kfs, t):
    if not kfs: return None
    if t <= kfs[0][0]: return Quaternion((kfs[0][1][3], kfs[0][1][0], kfs[0][1][1], kfs[0][1][2])).normalized()
    for i in range(len(kfs) - 1):
        t0, q0 = kfs[i]; t1, q1 = kfs[i + 1]
        if t <= t1:
            a = (t - t0) / max(t1 - t0, 1e-8)
            qa = Quaternion((q0[3], q0[0], q0[1], q0[2])).normalized()
            qb = Quaternion((q1[3], q1[0], q1[1], q1[2])).normalized()
            return qa.slerp(qb, a).normalized()
    ql = kfs[-1][1]
    return Quaternion((ql[3], ql[0], ql[1], ql[2])).normalized()

def _sample_track_p(kfs, t):
    if not kfs: return Vector((0.0, 0.0, 0.0))
    if t <= kfs[0][0]: return Vector(kfs[0][1])
    for i in range(len(kfs) - 1):
        t0, p0 = kfs[i]; t1, p1 = kfs[i + 1]
        if t <= t1:
            a = (t - t0) / max(t1 - t0, 1e-8)
            return Vector(p0).lerp(Vector(p1), a)
    return Vector(kfs[-1][1])

max_err_mm = 0.0
for frame in (0, 15):
    t_s = float(frame) / 30.0
    world_anim = {{}}
    for b in skel["bones"]:
        bn = b["name"]; pn = b["parent"]
        rp = info["rest_pos"][bn]
        po = _sample_track_p(parsed["pos_tracks"].get(bn), t_s)
        q_an = _sample_track_q(parsed["rot_tracks"].get(bn), t_s) or info["rest_rot"][bn]
        m_rel = Matrix.Translation(rp + po) @ q_an.to_matrix().to_4x4()
        world_anim[bn] = (world_anim[pn] @ m_rel) if pn else m_rel
    pal = [world_anim[b["name"]] @ info["world_rest"][b["name"]].inverted() for b in skel["bones"]]
    ref_bl = np.zeros_like(pos0)
    for vi in range(len(pos0)):
        v = Vector(pos0[vi])
        out = Vector((0.0, 0.0, 0.0))
        for k in range(4):
            wk = float(w0[vi, k])
            if wk > 1e-6:
                out += wk * (pal[int(j0[vi, k])] @ v)
        ref_bl[vi] = [out.x, -out.z, out.y]
    bpy.context.scene.frame_set(frame)
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    ev = bobj.evaluated_get(dg)
    bl_pts = np.array([ev.matrix_world @ v.co for v in ev.data.vertices], dtype=np.float64)
    err = float(np.max(np.linalg.norm(bl_pts - ref_bl, axis=1))) * 1000.0
    max_err_mm = max(max_err_mm, err)
assert max_err_mm < 0.5, f"Synth morphed+rotated rig err={{max_err_mm:.4f}}mm"

# 3. Round-trip export_action_to_oasis_glb with 0 edits -> < 1e-4 max quat drift
rt_p = Path({json.dumps(str(rt_clip_p))})
anim_ops.export_action_to_oasis_glb(bpy.context, arm, rt_p, skel_p, "synth_idle", looping=True)
parsed_rt = anim_ops._parse_clip_glb(rt_p)
max_q_err = 0.0
for bn, kfs in parsed["rot_tracks"].items():
    rt_kfs = parsed_rt["rot_tracks"].get(bn) or []
    assert len(rt_kfs) > 0, f"Missing rot track {{bn}} in roundtrip"
    for f_i in (0, 15):
        qa = _sample_track_q(kfs, f_i / 30.0)
        qb = _sample_track_q(rt_kfs, f_i / 30.0)
        dot = abs(qa.w * qb.w + qa.x * qb.x + qa.y * qb.y + qa.z * qb.z)
        q_err = min((qa - qb).magnitude, (qa + qb).magnitude)
        max_q_err = max(max_q_err, q_err)
assert max_q_err < 1e-4, f"Roundtrip quat drift={{max_q_err:.6f}}"

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{"max_err_mm": round(max_err_mm, 5), "max_q_err": round(max_q_err, 7)}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertLess(rep["max_err_mm"], 0.5)
            self.assertLess(rep["max_q_err"], 1e-4)

    def test_collar_seam_weight_weld_ring_falloff_and_extreme_twist(self) -> None:
        """Verify bit-identical seam weights, 3-ring tab-local falloff, <1e-6m posed+morphed gap & <0.5 deg normals."""
        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_studio_collar_") as td:
            ws = _build_synthetic_workspace(Path(td))
            skel_p = ws["base"] / "meshes/actors/humanoid/skeleton.glb"
            sg, sbb = glb_io.parse_glb(skel_p.read_bytes())
            # Ensure Clavicle.L/R exist alongside Chest/Neck/Head for extreme multi-axis twist test
            s_bones = [
                {"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0], "world_pos": [0.0, 0.0, 0.0]},
                {"name": "Pelvis", "parent": "Root", "rest_pos": [0.0, 0.95, 0.0], "world_pos": [0.0, 0.95, 0.0]},
                {"name": "Chest", "parent": "Pelvis", "rest_pos": [0.0, 0.42, 0.0], "world_pos": [0.0, 1.37, 0.0]},
                {"name": "Neck", "parent": "Chest", "rest_pos": [0.0, 0.14, 0.0], "world_pos": [0.0, 1.51, 0.0]},
                {"name": "Head", "parent": "Neck", "rest_pos": [0.0, 0.14, 0.0], "world_pos": [0.0, 1.65, 0.0]},
                {"name": "Clavicle.L", "parent": "Chest", "rest_pos": [0.04, 0.12, 0.0], "world_pos": [0.04, 1.49, 0.0]},
                {"name": "Clavicle.R", "parent": "Chest", "rest_pos": [-0.04, 0.12, 0.0], "world_pos": [-0.04, 1.49, 0.0]},
            ]
            # Rebuild synthetic 6-ring body (y=1.15..1.55) and 5-ring head (y=1.55..1.83) sharing r=0.08 seam ring at y=1.55
            b_v, b_f = _make_cylinder(1.15, 1.55, 0.08, n_seg=8, n_rings=6)
            h_v, h_f = _make_cylinder(1.55, 1.83, 0.08, n_seg=8, n_rings=5)
            b_seam = list(range(40, 48))
            h_seam = list(range(0, 8))

            def _weights_for(n_v, seam_list, perturb):
                j = np.zeros((n_v, 4), dtype=np.uint8)
                w = np.zeros((n_v, 4), dtype=np.float32)
                for vi in range(n_v):
                    if vi in seam_list and perturb:
                        # Intentionally mismatched head seam weights before weld!
                        j[vi] = [3, 4, 0, 0]
                        w[vi] = [0.95, 0.05, 0.0, 0.0]
                    elif vi in seam_list:
                        j[vi] = [2, 3, 5, 6]
                        w[vi] = [0.40, 0.35, 0.15, 0.10]
                    else:
                        j[vi] = [2, 3, 0, 0]
                        w[vi] = [0.60, 0.40, 0.0, 0.0]
                return j, w

            bj, bw = _weights_for(len(b_v), b_seam, False)
            hj, hw = _weights_for(len(h_v), h_seam, True)

            def _shared_morphs(verts, scale):
                d = np.zeros_like(verts)
                d[:, 0] = verts[:, 0] * scale
                d[:, 2] = verts[:, 2] * scale
                return d

            b_morph = {
                "female": _shared_morphs(b_v, -0.14),
                "muscular": _shared_morphs(b_v, 0.16),
                "female_muscular": _shared_morphs(b_v, 0.12),
            }
            h_morph = {
                "female": _shared_morphs(h_v, -0.14),
                "muscular": _shared_morphs(h_v, 0.16),
                "female_muscular": _shared_morphs(h_v, 0.12),
            }

            body_p = ws["base"] / "meshes/actors/humanoid/body_base.glb"
            head_p = ws["base"] / "meshes/actors/humanoid/heads/head_default.glb"
            # Write updated synthetic skeleton
            name_to_idx = {b["name"]: i for i, b in enumerate(s_bones)}
            ch = {b["name"]: [] for b in s_bones}
            for b in s_bones:
                if b["parent"] in ch:
                    ch[b["parent"]].append(name_to_idx[b["name"]])
            s_nodes = []
            for b in s_bones:
                nd = {"name": b["name"], "translation": b["rest_pos"]}
                if ch[b["name"]]:
                    nd["children"] = ch[b["name"]]
                s_nodes.append(nd)
            ibms = np.stack([glb_io.translation_ibm(tuple(b["world_pos"])) for b in s_bones], axis=0).astype("<f4").tobytes()
            skel_p.write_bytes(glb_io.pack_glb({
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": [0]}],
                "nodes": s_nodes,
                "skins": [{"name": "SynthRig", "joints": list(range(len(s_bones))), "inverseBindMatrices": 0}],
                "buffers": [{"byteLength": len(ibms)}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(ibms)}],
                "accessors": [{"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": len(s_bones), "type": "MAT4"}],
            }, ibms))
            body_p.write_bytes(_pack_simple_glb(b_v, b_f, joints=bj, weights=bw, skel_bones=s_bones, morph_deltas=b_morph))
            head_p.write_bytes(_pack_simple_glb(h_v, h_f, joints=hj, weights=hw, skel_bones=s_bones, morph_deltas=h_morph))

            # Update morph bank to match new 48-vert body + 40-vert head with uniform radial slider near collar
            bd = np.zeros((3, len(b_v), 3), dtype=np.float16)
            hd = np.zeros((3, len(h_v), 3), dtype=np.float16)
            bd[0, :, 0] = (b_v[:, 0] * 0.25).astype(np.float16)
            hd[1, :, 0] = (h_v[:, 0] * 0.25).astype(np.float16)
            np.savez_compressed(ws["base"] / "morphs/actors/humanoid/core_bodyslide.npz", head_deltas=hd, body_deltas=bd, eyes_deltas=np.zeros((3, 12, 3), dtype=np.float16))
            (ws["base"] / "morphs/actors/humanoid/neck_seam_contract.json").write_text(
                json.dumps({"body_seam_glb_indices": b_seam, "head_seam_glb_indices": h_seam}), encoding="utf-8"
            )
            bank_y = mini_yaml.load_file(ws["base"] / "morphs/actors/humanoid/core_bodyslide.yaml")
            bank_y["body_vertex_count"] = len(b_v)
            bank_y["head_vertex_count"] = len(h_v)
            bank_y["body_seam_indices"] = b_seam
            bank_y["head_seam_indices"] = h_seam
            (ws["base"] / "morphs/actors/humanoid/core_bodyslide.yaml").write_text(yaml.safe_dump(bank_y, sort_keys=False), encoding="utf-8")

            rep_path = Path(td) / "collar_rep.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = Path(td) / "run_collar_test.py"
            driver.write_text(
                f"""
import json, math, sys
from pathlib import Path
import bpy
import numpy as np
from mathutils import Euler, Vector

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()
from oasis_studio import bodyslide_ops, glb_io, sync_ops

st = bpy.context.scene.oasis_studio
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.plugin_dirs_json = json.dumps([str(Path({json.dumps(str(ws['base']))})), str(Path({json.dumps(str(ws['mod']))}))])
st.editor_id = "synth_mod:actor_collar"
st.record_type = "Actor"

bodyslide_ops.load_actor_into_scene(
    bpy.context,
    editor_id="synth_mod:actor_collar",
    actor_data={{"body_meshes": {{"body": "meshes/actors/humanoid/body_base.glb", "head": "meshes/actors/humanoid/heads/head_default.glb"}}}},
)
bobj = bodyslide_ops.find_actor_slot_obj("body")
hobj = bodyslide_ops.find_actor_slot_obj("head")

# 1. Verify 3-ring falloff across BodySlide slider + freehand sculpt (R0=0, 0 < R1 < R2 < R3)
for sl in st.sliders:
    if sl.slider_id == "waist_width":
        sl.value = 1.0
bodyslide_ops.apply_morph_sliders_live(bpy.context)
r_d = np.linalg.norm(np.array([v.co[:] for v in bobj.data.vertices]) - np.array([[p[0], -p[2], p[1]] for p in {json.dumps(b_v.tolist())}]), axis=1) * 1000.0
assert float(np.max(r_d[40:48])) == 0.0, r_d[40:48]
assert 0.5 < float(np.mean(r_d[32:40])) < float(np.mean(r_d[24:32])) < float(np.mean(r_d[16:24])), r_d

# 2. Export Body + Head -> weld_seam_weights_between_glbs + weld_seam_normals_between_glbs
with oasis_studio.suppress_updates():
    st.active_tab = "HEAD_PARTS"; st.prev_tab = "HEAD_PARTS"
for sl in st.sliders:
    if sl.slider_id == "elf_ears":
        sl.value = 0.8
bodyslide_ops.apply_morph_sliders_live(bpy.context)
exp_h = sync_ops.export_and_sync(bpy.context, notify_server=False)
with oasis_studio.suppress_updates():
    st.active_tab = "BODYSLIDE"; st.prev_tab = "BODYSLIDE"
exp_b = sync_ops.export_and_sync(bpy.context, notify_server=False)

b_disk = Path({json.dumps(str(ws['mod']))}) / Path(*exp_b["data_patch"]["body_meshes"]["body"].split("/"))
h_disk = Path({json.dumps(str(ws['mod']))}) / Path(*exp_h["data_patch"]["body_meshes"]["head"].split("/"))
bg, bbb = glb_io.parse_glb(b_disk.read_bytes())
hg, hbb = glb_io.parse_glb(h_disk.read_bytes())
bp0 = glb_io.read_accessor(bg, bbb, bg["meshes"][0]["primitives"][0]["attributes"]["POSITION"])
hp0 = glb_io.read_accessor(hg, hbb, hg["meshes"][0]["primitives"][0]["attributes"]["POSITION"])
bj0 = glb_io.read_accessor(bg, bbb, bg["meshes"][0]["primitives"][0]["attributes"]["JOINTS_0"])
hj0 = glb_io.read_accessor(hg, hbb, hg["meshes"][0]["primitives"][0]["attributes"]["JOINTS_0"])
bw0 = glb_io.read_accessor(bg, bbb, bg["meshes"][0]["primitives"][0]["attributes"]["WEIGHTS_0"])
hw0 = glb_io.read_accessor(hg, hbb, hg["meshes"][0]["primitives"][0]["attributes"]["WEIGHTS_0"])
bn0 = glb_io.read_accessor(bg, bbb, bg["meshes"][0]["primitives"][0]["attributes"]["NORMAL"])
hn0 = glb_io.read_accessor(hg, hbb, hg["meshes"][0]["primitives"][0]["attributes"]["NORMAL"])
max_norm_ang = 0.0
for hi in range(8):
    bi = 40 + int(np.argmin(np.sum((bp0[40:48] - hp0[hi][None,:])**2, axis=1)))
    assert np.array_equal(bj0[bi], hj0[hi]), (bj0[bi], hj0[hi])
    assert np.array_equal(bw0[bi], hw0[hi]), (bw0[bi], hw0[hi])
    dot = float(np.clip(np.dot(bn0[bi], hn0[hi]), -1.0, 1.0))
    max_norm_ang = max(max_norm_ang, math.degrees(math.acos(dot)))
assert max_norm_ang < 0.5, max_norm_ang

# 3. Reload exported GLBs, set female=1.0, muscular=0.6, apply extreme twist in POSE mode, check <1e-6m gap
bodyslide_ops.load_actor_into_scene(
    bpy.context,
    editor_id="synth_mod:actor_collar",
    actor_data={{"body_morphs": {{"female": 1.0, "muscular": 0.6}}, "body_meshes": {{"body": exp_b["data_patch"]["body_meshes"]["body"], "head": exp_h["data_patch"]["body_meshes"]["head"]}}}},
)
arm = bpy.data.objects["OasisHumanoid"]
bobj = bodyslide_ops.find_actor_slot_obj("body")
hobj = bodyslide_ops.find_actor_slot_obj("head")
arm.data.pose_position = "POSE"
for bn, eul in (
    ("Chest", (math.radians(25.0), math.radians(20.0), 0.0)),
    ("Neck", (math.radians(-30.0), 0.0, math.radians(35.0))),
    ("Clavicle.L", (0.0, 0.0, math.radians(20.0))),
    ("Clavicle.R", (0.0, 0.0, math.radians(-20.0))),
):
    pb = arm.pose.bones[bn]
    pb.rotation_mode = "QUATERNION"
    pb.rotation_quaternion = Euler(eul, "XYZ").to_quaternion()
bpy.context.view_layer.update()
dg = bpy.context.evaluated_depsgraph_get()
be = bobj.evaluated_get(dg); he = hobj.evaluated_get(dg)
bp_p = np.array([be.matrix_world @ be.data.vertices[i].co for i in range(40, 48)])
hp_p = np.array([he.matrix_world @ he.data.vertices[i].co for i in range(0, 8)])
posed_gap_m = max(float(np.min(np.linalg.norm(bp_p - hp[None, :], axis=1))) for hp in hp_p)
assert posed_gap_m < 1e-6, f"Expected posed+morphed gap < 1e-6m, got {{posed_gap_m}}"

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{"posed_gap_m": posed_gap_m, "max_norm_ang": round(max_norm_ang, 5)}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertLess(rep["posed_gap_m"], 1e-6)
            self.assertLess(rep["max_norm_ang"], 0.5)

    def test_animation_auto_ik_and_bake_pose_offset_all_frames(self) -> None:
        """Verify Auto Reverse IK chain connectivity, all-frame pose-offset baking, loop closure & GLB export."""
        dcc_exe = forge3d.detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_studio_auto_ik_") as td:
            ws = _build_synthetic_workspace(Path(td))
            skel_p = ws["base"] / "meshes/actors/humanoid/skeleton.glb"
            # Expand synthetic skeleton with full arm & leg IK chains
            s_bones = [
                {"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0], "world_pos": [0.0, 0.0, 0.0]},
                {"name": "Pelvis", "parent": "Root", "rest_pos": [0.0, 0.95, 0.0], "world_pos": [0.0, 0.95, 0.0]},
                {"name": "Spine0", "parent": "Pelvis", "rest_pos": [0.0, 0.12, 0.0], "world_pos": [0.0, 1.07, 0.0]},
                {"name": "Spine1", "parent": "Spine0", "rest_pos": [0.0, 0.14, 0.0], "world_pos": [0.0, 1.21, 0.0]},
                {"name": "Chest", "parent": "Spine1", "rest_pos": [0.0, 0.16, 0.0], "world_pos": [0.0, 1.37, 0.0]},
                {"name": "Neck", "parent": "Chest", "rest_pos": [0.0, 0.18, 0.0], "world_pos": [0.0, 1.55, 0.0]},
                {"name": "Head", "parent": "Neck", "rest_pos": [0.0, 0.12, 0.0], "world_pos": [0.0, 1.67, 0.0]},
                {"name": "Clavicle.L", "parent": "Chest", "rest_pos": [0.06, 0.12, 0.0], "world_pos": [0.06, 1.49, 0.0]},
                {"name": "UpperArm.L", "parent": "Clavicle.L", "rest_pos": [0.12, 0.0, 0.0], "world_pos": [0.18, 1.49, 0.0]},
                {"name": "Forearm.L", "parent": "UpperArm.L", "rest_pos": [0.26, 0.0, 0.0], "world_pos": [0.44, 1.49, 0.0]},
                {"name": "Hand.L", "parent": "Forearm.L", "rest_pos": [0.24, 0.0, 0.0], "world_pos": [0.68, 1.49, 0.0]},
                {"name": "Thigh.L", "parent": "Pelvis", "rest_pos": [0.10, -0.04, 0.0], "world_pos": [0.10, 0.91, 0.0]},
                {"name": "Calf.L", "parent": "Thigh.L", "rest_pos": [0.0, -0.43, 0.0], "world_pos": [0.10, 0.48, 0.0]},
                {"name": "Foot.L", "parent": "Calf.L", "rest_pos": [0.0, -0.43, 0.0], "world_pos": [0.10, 0.05, 0.0]},
                {"name": "Toe.L", "parent": "Foot.L", "rest_pos": [0.0, -0.04, 0.12], "world_pos": [0.10, 0.01, 0.12]},
            ]
            name_to_idx = {b["name"]: i for i, b in enumerate(s_bones)}
            ch = {b["name"]: [] for b in s_bones}
            for b in s_bones:
                if b["parent"] in ch:
                    ch[b["parent"]].append(name_to_idx[b["name"]])
            s_nodes = []
            for b in s_bones:
                nd = {"name": b["name"], "translation": b["rest_pos"]}
                if ch[b["name"]]:
                    nd["children"] = ch[b["name"]]
                s_nodes.append(nd)
            ibms = np.stack([glb_io.translation_ibm(tuple(b["world_pos"])) for b in s_bones], axis=0).astype("<f4").tobytes()
            skel_p.write_bytes(glb_io.pack_glb({
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": [0]}],
                "nodes": s_nodes,
                "skins": [{"name": "SynthRig", "joints": list(range(len(s_bones))), "inverseBindMatrices": 0}],
                "buffers": [{"byteLength": len(ibms)}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(ibms)}],
                "accessors": [{"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": len(s_bones), "type": "MAT4"}],
            }, ibms))

            # Build 30-frame 1.0s looping idle_breathe.glb animating Spine1, UpperArm.L, Forearm.L
            n_frames = 31
            times = np.linspace(0.0, 1.0, n_frames, dtype=np.float32)
            spine_rots = []
            uarm_rots = []
            farm_rots = []
            for fi in range(n_frames):
                ph = 2.0 * math.pi * (fi / 30.0)
                a_sp = math.radians(3.0 * math.sin(ph))
                a_ua = math.radians(5.0 * math.sin(ph))
                a_fa = math.radians(4.0 * math.cos(ph) - 4.0)
                spine_rots.append([math.sin(a_sp * 0.5), 0.0, 0.0, math.cos(a_sp * 0.5)])
                uarm_rots.append([0.0, 0.0, math.sin(a_ua * 0.5), math.cos(a_ua * 0.5)])
                farm_rots.append([0.0, math.sin(a_fa * 0.5), 0.0, math.cos(a_fa * 0.5)])
            spine_rots[-1] = spine_rots[0]
            uarm_rots[-1] = uarm_rots[0]
            farm_rots[-1] = farm_rots[0]

            abuf = bytearray()
            abvs = []
            aaccs = []
            for arr, atype, mm in (
                (times, "SCALAR", True),
                (np.array(spine_rots, dtype=np.float32), "VEC4", False),
                (np.array(uarm_rots, dtype=np.float32), "VEC4", False),
                (np.array(farm_rots, dtype=np.float32), "VEC4", False),
            ):
                off = len(abuf)
                raw = arr.astype("<f4").tobytes()
                abuf.extend(raw)
                abvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(raw)})
                acc = {"bufferView": len(abvs) - 1, "byteOffset": 0, "componentType": 5126, "count": len(arr), "type": atype}
                if mm:
                    acc["min"] = [float(arr.min())]
                    acc["max"] = [float(arr.max())]
                aaccs.append(acc)

            idle_glb = ws["base"] / "animations/idle_breathe.glb"
            idle_glb.write_bytes(glb_io.pack_glb({
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": [0]}],
                "nodes": s_nodes,
                "animations": [{
                    "name": "idle_breathe",
                    "channels": [
                        {"sampler": 0, "target": {"node": name_to_idx["Spine1"], "path": "rotation"}},
                        {"sampler": 1, "target": {"node": name_to_idx["UpperArm.L"], "path": "rotation"}},
                        {"sampler": 2, "target": {"node": name_to_idx["Forearm.L"], "path": "rotation"}},
                    ],
                    "samplers": [
                        {"input": 0, "interpolation": "LINEAR", "output": 1},
                        {"input": 0, "interpolation": "LINEAR", "output": 2},
                        {"input": 0, "interpolation": "LINEAR", "output": 3},
                    ],
                    "extras": {"looping": True},
                }],
                "buffers": [{"byteLength": len(abuf)}],
                "bufferViews": abvs,
                "accessors": aaccs,
            }, abuf))

            rep_path = Path(td) / "auto_ik_rep.json"
            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = Path(td) / "run_auto_ik_test.py"
            driver.write_text(
                f"""
import json, math, sys
from pathlib import Path
import bpy
import numpy as np
from mathutils import Euler, Quaternion

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()
from oasis_studio import anim_ops, glb_io, rig_ops, sync_ops

st = bpy.context.scene.oasis_studio
assert not hasattr(st, "allow_core_edit"), "allow_core_edit property must be removed"
st.loadorder_path = {json.dumps(str(ws['loadorder']))}
st.plugin_dirs_json = json.dumps([str(Path({json.dumps(str(ws['base']))})), str(Path({json.dumps(str(ws['mod']))}))])
st.editor_id = "synth_mod:anim_idle_breathe"
st.record_type = "Animation"
with oasis_studio.suppress_updates():
    st.active_tab = "ANIMATION"
    st.prev_tab = "ANIMATION"

anim_ops.load_animation_into_scene(
    bpy.context,
    editor_id="synth_mod:anim_idle_breathe",
    anim_data={{"clip_name": "idle_breathe", "clip_path": "animations/idle_breathe.glb", "looping": True}},
)
arm = bpy.data.objects["OasisHumanoid"]
auto_ik_flag = arm.pose.use_auto_ik if hasattr(arm.pose, "use_auto_ik") else arm.data.use_auto_ik
assert auto_ik_flag is True, "Expected Auto Reverse IK enabled on load"
assert arm.mode == "POSE", f"Expected POSE mode on load, got {{arm.mode}}"
for cb in ("Forearm.L", "Hand.L", "Calf.L", "Foot.L"):
    assert arm.data.bones[cb].use_connect is True, f"Expected {{cb}} connected for Auto IK"
assert arm.data.bones["Pelvis"].use_connect is False

# 1. Verify interactive Auto Reverse IK moves parent UpperArm.L & Forearm.L when grabbing Hand.L
for pb in arm.pose.bones:
    pb.select = False
arm.pose.bones["Hand.L"].select = True
arm.data.bones.active = arm.data.bones["Hand.L"]
bpy.ops.transform.translate(value=(-0.15, -0.15, 0.05))
bpy.context.view_layer.update()
ik_u_deg = math.degrees(arm.pose.bones["UpperArm.L"].rotation_quaternion.angle)
ik_f_deg = math.degrees(arm.pose.bones["Forearm.L"].rotation_quaternion.angle)
assert ik_u_deg > 1.0 and ik_f_deg > 5.0, f"Auto IK failed to bend arm: upper={{ik_u_deg}}, fore={{ik_f_deg}}"

# Verify Reload Unsaved Clip restores clean baseline
assert "FINISHED" in bpy.ops.oasis_studio.reload_anim_clip()

# 2. Record baseline quaternions across all frames 0..30
test_bones = ("UpperArm.L", "Forearm.L", "Spine1")
q_before = {{bn: [] for bn in test_bones}}
for fr in range(31):
    bpy.context.scene.frame_set(fr)
    bpy.context.view_layer.update()
    for bn in test_bones:
        q_before[bn].append(arm.pose.bones[bn].rotation_quaternion.copy())

# 3. Rotate UpperArm.L, Forearm.L, and Spine1 at frame 10 WITHOUT inserting a keyframe
bpy.context.scene.frame_set(10)
bpy.context.view_layer.update()
user_offsets = {{
    "UpperArm.L": Euler((math.radians(12.0), math.radians(-18.0), math.radians(15.0)), "XYZ").to_quaternion(),
    "Forearm.L": Euler((math.radians(-28.0), math.radians(14.0), math.radians(8.0)), "XYZ").to_quaternion(),
    "Spine1": Euler((math.radians(-9.0), math.radians(6.0), 0.0), "XYZ").to_quaternion(),
}}
for bn, dq in user_offsets.items():
    pb = arm.pose.bones[bn]
    pb.rotation_quaternion = (dq @ pb.rotation_quaternion).normalized()
bpy.context.view_layer.update()

st.anim_apply_scope = "ALL_MODIFIED"
assert "FINISHED" in bpy.ops.oasis_studio.bake_pose_offset_all_frames()

# Assert all frames 0..30 incorporate exact pose offset with zero sign-flip spikes and loop error < 1e-5
max_offset_err = 0.0
min_consec_dot = 1.0
for bn, dq in user_offsets.items():
    prev_q = None
    for fr in range(31):
        bpy.context.scene.frame_set(fr)
        bpy.context.view_layer.update()
        q_act = arm.pose.bones[bn].rotation_quaternion.copy()
        q_exp = (dq @ q_before[bn][fr]).normalized()
        max_offset_err = max(max_offset_err, min((q_act - q_exp).magnitude, (q_act + q_exp).magnitude))
        if prev_q is not None:
            min_consec_dot = min(min_consec_dot, float(q_act.dot(prev_q)))
        prev_q = q_act

    # Also inspect raw F-Curve evaluated values at every frame for hemisphere continuity
    indexed = anim_ops._index_action_fcurves(arm.animation_data.action)
    qfcs = indexed[(bn, "rotation_quaternion")]
    prev_fc_q = None
    for fr in range(31):
        fc_q = Quaternion([float(qfcs[i].evaluate(float(fr))) for i in range(4)]).normalized()
        if prev_fc_q is not None:
            assert float(fc_q.dot(prev_fc_q)) > 0.9, f"Sign-flip spike in F-Curve for {{bn}} frame {{fr}}"
        prev_fc_q = fc_q

assert max_offset_err < 1e-4, f"Pose offset propagation error={{max_offset_err}}"
assert min_consec_dot > 0.9, f"Sign-flip spike across baked frames: {{min_consec_dot}}"

# Assert loop closure < 1e-5 in Blender frames 0 vs 30
loop_bl_err = 0.0
for bn in test_bones:
    bpy.context.scene.frame_set(0); bpy.context.view_layer.update()
    q0 = arm.pose.bones[bn].rotation_quaternion.copy()
    bpy.context.scene.frame_set(30); bpy.context.view_layer.update()
    q30 = arm.pose.bones[bn].rotation_quaternion.copy()
    loop_bl_err = max(loop_bl_err, float((q30 - q0).magnitude))
assert loop_bl_err < 1e-5, f"Blender loop closure error={{loop_bl_err}}"

# 4. Idempotent no-op when re-running without additional edits
bpy.context.scene.frame_set(10)
bpy.context.view_layer.update()
res_noop = anim_ops.bake_pose_offset_all_frames(bpy.context, scope="ALL_MODIFIED")
assert res_noop["bone_count"] == 0, f"Expected idempotent no-op, got {{res_noop}}"

# 5. SELECTED_IK_CHAIN scope with Hand.L selected picks up modified Forearm.L/UpperArm.L but skips Spine1
for pb in arm.pose.bones:
    pb.select = False
arm.pose.bones["Hand.L"].select = True
arm.pose.bones["Forearm.L"].rotation_quaternion = (Euler((0.1, 0.0, 0.0), "XYZ").to_quaternion() @ arm.pose.bones["Forearm.L"].rotation_quaternion).normalized()
arm.pose.bones["Spine1"].rotation_quaternion = (Euler((0.1, 0.0, 0.0), "XYZ").to_quaternion() @ arm.pose.bones["Spine1"].rotation_quaternion).normalized()
res_sel = anim_ops.bake_pose_offset_all_frames(bpy.context, scope="SELECTED_IK_CHAIN")
assert "Forearm.L" in res_sel["modified_bones"] and "Spine1" not in res_sel["modified_bones"], res_sel
# Revert the temporary selection-scope edit via Reload before Export & Sync of Step 3, then re-apply Step 3 cleanly
assert "FINISHED" in bpy.ops.oasis_studio.reload_anim_clip()
bpy.context.scene.frame_set(10); bpy.context.view_layer.update()
for bn, dq in user_offsets.items():
    pb = arm.pose.bones[bn]
    pb.rotation_quaternion = (dq @ pb.rotation_quaternion).normalized()
assert "FINISHED" in bpy.ops.oasis_studio.bake_pose_offset_all_frames()

# 6. Export & Sync Animation and verify glTF parity (< 1e-4)
anim_exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert anim_exp["ok"] and anim_exp["export_stats"]["max_loop_quat_err"] < 1e-5
out_glb = Path({json.dumps(str(ws['mod']))}) / "animations/idle_breathe.glb"
assert out_glb.is_file()
parsed_exp = anim_ops._parse_clip_glb(out_glb)
skel_p = Path({json.dumps(str(ws['base']))}) / "meshes/actors/humanoid/skeleton.glb"
bmaps = rig_ops.compute_bone_basis_maps(arm, skel_p, {{}})
max_gltf_err = 0.0
for fr in (0, 10, 20, 30):
    bpy.context.scene.frame_set(fr); bpy.context.view_layer.update()
    t_s = fr / 30.0
    for bn in test_bones:
        q_bl_gltf, _ = rig_ops.pose_basis_to_oasis_local(arm.pose.bones[bn], bmaps[bn])
        kfs = parsed_exp["rot_tracks"][bn]
        best_q = min(kfs, key=lambda kv: abs(kv[0] - t_s))[1]
        qa = Quaternion((q_bl_gltf[3], q_bl_gltf[0], q_bl_gltf[1], q_bl_gltf[2]))
        qb = Quaternion((best_q[3], best_q[0], best_q[1], best_q[2]))
        err = min((qa - qb).magnitude, (qa + qb).magnitude)
        max_gltf_err = max(max_gltf_err, err)
assert max_gltf_err < 1e-4, f"Exported GLB glTF parity error={{max_gltf_err}}"

Path({json.dumps(str(rep_path))}).write_text(json.dumps({{
    "ok": True,
    "ik_u_deg": round(ik_u_deg, 2),
    "ik_f_deg": round(ik_f_deg, 2),
    "max_offset_err": round(max_offset_err, 7),
    "min_consec_dot": round(min_consec_dot, 5),
    "loop_bl_err": round(loop_bl_err, 7),
    "max_gltf_err": round(max_gltf_err, 7),
}}))
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertTrue(rep["ok"])
            self.assertGreater(rep["ik_u_deg"], 1.0)
            self.assertLess(rep["max_offset_err"], 1e-4)
            self.assertGreater(rep["min_consec_dot"], 0.9)
            self.assertLess(rep["loop_bl_err"], 1e-5)
            self.assertLess(rep["max_gltf_err"], 1e-4)

    def test_cross_tab_formid_isolation_and_immutable_master(self) -> None:
        """Verify Actor->Animation and cross-tab exports never trigger E_OVERRIDE_TYPE_MISMATCH or modify .oesm masters."""
        import hashlib
        dcc_exe = forge3d.detect_dcc_executable()
        forge_pack = forge3d._resolve_forge_pack_exe() if hasattr(forge3d, "_resolve_forge_pack_exe") else None
        if forge_pack is None:
            cand = REPO_ROOT / "packages/oasis/engine/target/release/forge-pack"
            if cand.is_file():
                forge_pack = cand
        if not dcc_exe:
            self.skipTest("Blender executable not installed")

        with tempfile.TemporaryDirectory(prefix="oasis_cross_tab_") as td:
            root = Path(td)
            ws = _build_synthetic_workspace(root)
            # Add canonical synth_base:anim_idle_breathe pointing to animations/idle_breathe.glb
            import shutil
            shutil.copyfile(ws["anim"], ws["base"] / "animations/idle_breathe.glb")
            (ws["base"] / "records/animations/synth_base_anim_idle_breathe.yaml").write_text(
                "record_type: Animation\nlocal_id: 10\neditor_id: synth_base:anim_idle_breathe\ndata:\n  clip_name: idle_breathe\n  category: Idle\n  duration_s: 1.0\n  looping: true\n  full_body: true\n  clip_path: animations/idle_breathe.glb\n",
                encoding="utf-8",
            )
            (ws["mod"] / "records/actors/synth_mod_actor_sebile.yaml").write_text(
                "record_type: Actor\nlocal_id: 20\neditor_id: synth_mod:actor_sebile\ndata:\n  archetype: humanoid\n  sex: female\n  height_m: 1.702\n  mind: { controller: reflex, default_posture: standing, packages: [] }\n  body_parts: { body: { material_mg: { Si: 10000 } } }\n  body_meshes:\n    body: meshes/actors/humanoid/body_base.glb\n    head: meshes/actors/humanoid/heads/head_default.glb\n    eyes: meshes/actors/humanoid/eyes/eyes_default.glb\n",
                encoding="utf-8",
            )
            base_hashes_before = {
                str(p.relative_to(ws["base"])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ws["base"].rglob("*")) if p.is_file()
            }

            job_json = root / "actor_job.json"
            job_json.write_text(json.dumps({
                "repo_root": str(root),
                "loadorder_path": str(ws["loadorder"]),
                "plugin_dirs": [str(ws["base"]), str(ws["mod"])],
                "server_url": "",
                "active_tab": "BODYSLIDE",
                "editor_id": "synth_mod:actor_sebile",
                "record_type": "Actor",
                "record_data": {
                    "sex": "female",
                    "height_m": 1.702,
                    "body_morphs": {"female": 1.0},
                    "body_meshes": {
                        "body": "meshes/actors/humanoid/body_base.glb",
                        "head": "meshes/actors/humanoid/heads/head_default.glb",
                        "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
                    },
                },
            }), encoding="utf-8")

            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = root / "run_cross_tab.py"
            driver.write_text(
                f"""
import json, math, sys
from pathlib import Path
import bpy
from mathutils import Euler

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()
from oasis_studio import anim_ops, sync_ops

st = bpy.context.scene.oasis_studio
assert not hasattr(st, "allow_core_edit")
sync_ops.open_context_job({json.dumps(str(job_json))})

# 1. Switching Actor -> OUTFIT without an Item FormID must raise ValueError (zero corrupt YAML!)
with oasis_studio.suppress_updates():
    st.active_tab = "OUTFIT"; st.prev_tab = "OUTFIT"
try:
    sync_ops.export_and_sync(bpy.context, notify_server=False)
    raise AssertionError("Expected Outfit export without Item FormID to fail")
except ValueError:
    pass

# 2. Switching Actor -> ANIMATION, loading idle_breathe.glb, baking & exporting must target synth_base:anim_idle_breathe
with oasis_studio.suppress_updates():
    st.active_tab = "ANIMATION"; st.prev_tab = "ANIMATION"
anim_ops.load_animation_into_scene(
    bpy.context,
    anim_data={{"clip_name": "idle_breathe", "clip_path": "animations/idle_breathe.glb", "looping": True}},
)
arm = bpy.data.objects["OasisHumanoid"]
bpy.context.scene.frame_set(5); bpy.context.view_layer.update()
arm.pose.bones["UpperArm.L"].rotation_quaternion = (Euler((0.1, 0.0, 0.1), "XYZ").to_quaternion() @ arm.pose.bones["UpperArm.L"].rotation_quaternion).normalized()
anim_ops.bake_pose_offset_all_frames(bpy.context)
exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert exp["target_editor_id"] == "synth_base:anim_idle_breathe", exp
assert exp["record_type"] == "Animation", exp

# 3. Switching Animation -> BODYSLIDE when opened purely from Animation must fail cleanly (never overwrite Animation as Actor!)
with oasis_studio.suppress_updates():
    st.actor_editor_id = ""
    st.saved_actor_state_json = ""
    st.editor_id = "synth_base:anim_idle_breathe"
    st.record_type = "Animation"
    st.active_tab = "BODYSLIDE"; st.prev_tab = "BODYSLIDE"
try:
    sync_ops.export_and_sync(bpy.context, notify_server=False)
    raise AssertionError("Expected BodySlide export on Animation FormID to fail")
except ValueError:
    pass
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")

            # Assert synth_base.oesm files are 100% untouched
            base_hashes_after = {
                str(p.relative_to(ws["base"])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ws["base"].rglob("*")) if p.is_file()
            }
            self.assertEqual(base_hashes_before, base_hashes_after)

            # Assert override written cleanly in synth_mod.oesp/records/animations/ and NO corrupt actor YAML in animations/
            ov_yaml = ws["mod"] / "records/animations/synth_base_anim_idle_breathe.yaml"
            self.assertTrue(ov_yaml.is_file())
            self.assertFalse((ws["mod"] / "records/animations/synth_mod_actor_sebile.yaml").exists())
            ov_doc = yaml.safe_load(ov_yaml.read_text(encoding="utf-8"))
            self.assertEqual(ov_doc["record_type"], "Animation")
            self.assertEqual(ov_doc["override"], "synth_base:anim_idle_breathe")
            self.assertTrue((ws["mod"] / "animations/idle_breathe.glb").is_file())

            if forge_pack is not None:
                v_proc = subprocess.run(
                    [str(forge_pack), "validate", str(ws["loadorder"]), "--json"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(v_proc.returncode, 0, v_proc.stdout + v_proc.stderr)
                v_json = json.loads(v_proc.stdout)
                self.assertTrue(v_json["ok"], v_json)
                self.assertEqual(v_json["errors"], [], v_json)
                self.assertEqual(v_json["warnings"], [], v_json)

                c_proc = subprocess.run(
                    [str(forge_pack), "build", str(ws["loadorder"]), "--out", str(root / "world.opak")],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(c_proc.returncode, 0, c_proc.stdout + c_proc.stderr)

    def test_head_mount_hair_subrig_fit_tweak_export_and_sync(self) -> None:
        import hashlib

        dcc_exe = forge3d.detect_dcc_executable()
        if dcc_exe is None:
            self.skipTest("Blender executable not available")

        scratch_base = REPO_ROOT / "data/tmp/scratch/oasis_studio_hair_fit_test"
        scratch_base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch_base) as td:
            root = Path(td)
            ws = _build_synthetic_workspace(root)
            (ws["mod"] / "meshes/actors/humanoid/hair").mkdir(parents=True, exist_ok=True)
            base_hashes_before = {
                str(p.relative_to(ws["base"])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ws["base"].rglob("*")) if p.is_file()
            }
            hair_vp = "meshes/actors/humanoid/hair/synth_hair.glb"
            hair_disk = ws["mod"] / hair_vp

            # Wire synth_mod:actor_hero to equip the synthetic hair
            hero_yaml = ws["mod"] / "records/actors/synth_mod_actor_hero.yaml"
            hero_doc = {
                "record_type": "Actor",
                "local_id": 21,
                "editor_id": "synth_mod:actor_hero",
                "data": {
                    "archetype": "humanoid",
                    "sex": "female",
                    "height_m": 1.702,
                    "mind": {"controller": "reflex", "default_posture": "standing", "packages": []},
                    "body_parts": {"body": {"material_mg": {"Si": 10000}}},
                    "body_meshes": {
                        "body": "meshes/actors/humanoid/body_base.glb",
                        "head": "meshes/actors/humanoid/heads/head_default.glb",
                        "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
                        "hair": hair_vp,
                    },
                },
            }
            hero_yaml.write_text(yaml.safe_dump(hero_doc, sort_keys=False), encoding="utf-8")

            job_json = root / "actor_head_parts_job.json"
            job_json.write_text(
                json.dumps({
                    "editor_id": "synth_mod:actor_hero",
                    "record_type": "Actor",
                    "tab": "HEAD_PARTS",
                    "target_plugin": "synth_mod",
                    "plugin_dirs": [str(ws["base"]), str(ws["mod"])],
                    "loadorder_path": str(ws["loadorder"]),
                    "record_data": hero_doc["data"],
                }),
                encoding="utf-8",
            )

            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = root / "run_hair_fit_test.py"
            driver.write_text(
                f"""
import json, sys
from pathlib import Path
import bmesh, bpy
from mathutils import Vector

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()
from oasis_studio import bodyslide_ops, glb_io, rig_ops, sync_ops

# 1. Create synthetic 8-bone Hair* sub-rig GLB at head_mount origin
bpy.ops.wm.read_factory_settings(use_empty=True)
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=0.20)
mesh = bpy.data.meshes.new("SynthHairMesh")
bm.to_mesh(mesh); bm.free()
h_obj = bpy.data.objects.new("SynthHairMesh", mesh)
bpy.context.scene.collection.objects.link(h_obj)

arm_data = bpy.data.armatures.new("SynthHairRig")
h_arm = bpy.data.objects.new("SynthHairRig", arm_data)
bpy.context.scene.collection.objects.link(h_arm)
bpy.context.view_layer.objects.active = h_arm
bpy.ops.object.mode_set(mode="EDIT")
eb_r = arm_data.edit_bones.new("HairRoot"); eb_r.head = Vector((0,0,0)); eb_r.tail = Vector((0,0,0.08))
for nm, hx, hy, hz in (
    ("HairFront.L.1", 0.08, -0.05, -0.05),
    ("HairFront.L.2", 0.08, -0.05, -0.18),
    ("HairFront.R.1", -0.08, -0.05, -0.05),
    ("HairFront.R.2", -0.08, -0.05, -0.18),
    ("HairBack.1", 0.0, 0.08, -0.06),
    ("HairBack.2", 0.0, 0.09, -0.18),
    ("HairBack.3", 0.0, 0.10, -0.32),
):
    eb = arm_data.edit_bones.new(nm)
    eb.head = Vector((hx, hy, hz))
    eb.tail = Vector((hx, hy, hz - 0.10))
    if nm.endswith(".2"):
        eb.parent = arm_data.edit_bones[nm[:-2] + ".1"]
    elif nm.endswith(".3"):
        eb.parent = arm_data.edit_bones[nm[:-2] + ".2"]
    else:
        eb.parent = eb_r
bpy.ops.object.mode_set(mode="OBJECT")

vg_root = h_obj.vertex_groups.new(name="HairRoot")
vg_back = h_obj.vertex_groups.new(name="HairBack.1")
for vi, v in enumerate(h_obj.data.vertices):
    if v.co.z >= 0.0:
        vg_root.add([vi], 1.0, "REPLACE")
    else:
        vg_back.add([vi], 1.0, "REPLACE")

rig_ops.export_socket_attachment_to_glb(
    bpy.context, h_obj, h_arm, Path({json.dumps(str(hair_disk))}),
    attach_socket="head_mount", physics_mode="hair_chain", use_skin_pigment=False, export_morph=False, cloth_sim=None,
)

# 2. Open Actor and switch to HEAD_PARTS tab, verify loaded hair + snapshot, then apply Object-Mode move/scale + vertex edit
res = sync_ops.open_context_job({json.dumps(str(job_json))})
assert res["ok"] is True
st = bpy.context.scene.oasis_studio
with oasis_studio.suppress_updates():
    st.active_tab = "HEAD_PARTS"
    st.prev_tab = "HEAD_PARTS"
hair_obj = bodyslide_ops.find_actor_slot_obj("hair")
assert hair_obj is not None
assert not bodyslide_ops._is_attachment_dirty(
    bpy.context, hair_obj, Path({json.dumps(str(ws["base"] / "meshes/actors/humanoid/skeleton.glb"))}), 0.0
)

# Move +0.025m Z and scale 1.20x in Object Mode, plus nudge vertex 0
hair_obj.location.z += 0.025
hair_obj.scale = (1.20, 1.20, 1.20)
hair_obj.data.vertices[0].co.y -= 0.015
bpy.context.view_layer.update()

# Export via Export & Sync Head & Parts (automatic dirty detection)
exp = sync_ops.export_and_sync(bpy.context, notify_server=False)
assert {json.dumps(hair_vp)} in (exp.get("exported_vpaths") or []), exp

# Explicit Export & Sync Active Hair / Attachment must also succeed
hair_obj.location.z += 0.010
bpy.context.view_layer.update()
exp2 = sync_ops.export_head_attachment_and_sync(bpy.context, notify_server=False)
assert exp2["vpath"] == {json.dumps(hair_vp)}, exp2

# Parse final GLB and validate bones, skin weights, metadata, and baked transform
g, b = glb_io.parse_glb(Path({json.dumps(str(hair_disk))}).read_bytes())
nodes = g.get("nodes") or []
jnames = [nodes[ji]["name"] for ji in g["skins"][0]["joints"]]
expected = {{"HairRoot", "HairFront.L.1", "HairFront.L.2", "HairFront.R.1", "HairFront.R.2", "HairBack.1", "HairBack.2", "HairBack.3"}}
assert set(jnames) == expected, jnames
attrs = g["meshes"][0]["primitives"][0]["attributes"]
assert "JOINTS_0" in attrs and "WEIGHTS_0" in attrs
ext = g.get("extras") or {{}}
assert ext.get("attach_socket") == "head_mount", ext
assert (ext.get("oasis_attachment") or {{}}).get("physics_mode") == "hair_chain", ext
assert "cloth_sim" not in ext, ext
pos = glb_io.read_accessor(g, b, int(attrs["POSITION"]))
# Original cube height was 0.20 (y in [-0.10, +0.10]); after 1.2x scale +0.035m Y_gltf (+Z_bl) max_y > 0.14
assert float(pos[:, 1].max()) > 0.14, f"Expected baked +Z_bl shift/scale in glTF +Y, got max_y={{pos[:, 1].max()}}"
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")

            base_hashes_after = {
                str(p.relative_to(ws["base"])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ws["base"].rglob("*")) if p.is_file()
            }
            self.assertEqual(base_hashes_before, base_hashes_after)

    def test_socket_attachment_sculpt_mode_null_active_3x_idempotent_export(self) -> None:
        import hashlib

        dcc_exe = forge3d.detect_dcc_executable()
        if dcc_exe is None:
            self.skipTest("Blender executable not available")

        scratch_base = REPO_ROOT / "data/tmp/scratch/oasis_studio_hair_3x_idempotent"
        scratch_base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch_base) as td:
            root = Path(td)
            ws = _build_synthetic_workspace(root)
            (ws["mod"] / "meshes/actors/humanoid/hair").mkdir(parents=True, exist_ok=True)
            base_hashes_before = {
                str(p.relative_to(ws["base"])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ws["base"].rglob("*")) if p.is_file()
            }
            hair_vp = "meshes/actors/humanoid/hair/synth_hair_3x.glb"
            hair_disk = ws["mod"] / hair_vp

            hero_yaml = ws["mod"] / "records/actors/synth_mod_actor_hero.yaml"
            hero_doc = {
                "record_type": "Actor",
                "local_id": 22,
                "editor_id": "synth_mod:actor_hero",
                "data": {
                    "archetype": "humanoid",
                    "sex": "female",
                    "height_m": 1.702,
                    "mind": {"controller": "reflex", "default_posture": "standing", "packages": []},
                    "body_parts": {"body": {"material_mg": {"Si": 10000}}},
                    "body_meshes": {
                        "body": "meshes/actors/humanoid/body_base.glb",
                        "head": "meshes/actors/humanoid/heads/head_default.glb",
                        "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
                        "hair": hair_vp,
                    },
                },
            }
            hero_yaml.write_text(yaml.safe_dump(hero_doc, sort_keys=False), encoding="utf-8")

            job_json = root / "actor_3x_job.json"
            job_json.write_text(
                json.dumps({
                    "editor_id": "synth_mod:actor_hero",
                    "record_type": "Actor",
                    "tab": "HEAD_PARTS",
                    "target_plugin": "synth_mod",
                    "plugin_dirs": [str(ws["base"]), str(ws["mod"])],
                    "loadorder_path": str(ws["loadorder"]),
                    "record_data": hero_doc["data"],
                }),
                encoding="utf-8",
            )

            blender_dir = (REPO_ROOT / "packages/oasis/blender").resolve()
            driver = root / "run_3x_idempotent_test.py"
            driver.write_text(
                f"""
import json, math, sys
from pathlib import Path
import bmesh, bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector

sys.path.insert(0, {json.dumps(str(blender_dir))})
import oasis_studio
oasis_studio.register()
from oasis_studio import bodyslide_ops, glb_io, rig_ops, sync_ops

# 1. Build synthetic 8-bone Hair* sub-rig GLB at head_mount origin
bpy.ops.wm.read_factory_settings(use_empty=True)
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=0.20)
mesh = bpy.data.meshes.new("SynthHairMesh")
bm.to_mesh(mesh); bm.free()
h_obj = bpy.data.objects.new("SynthHairMesh", mesh)
bpy.context.scene.collection.objects.link(h_obj)

arm_data = bpy.data.armatures.new("SynthHairRig")
h_arm = bpy.data.objects.new("SynthHairRig", arm_data)
bpy.context.scene.collection.objects.link(h_arm)
rig_ops.safe_mode_set(bpy.context, "EDIT", h_arm)
eb_r = arm_data.edit_bones.new("HairRoot"); eb_r.head = Vector((0,0,0)); eb_r.tail = Vector((0,0,0.08))
for nm, hx, hy, hz in (
    ("HairFront.L.1", 0.08, -0.05, -0.05),
    ("HairFront.L.2", 0.08, -0.05, -0.18),
    ("HairFront.R.1", -0.08, -0.05, -0.05),
    ("HairFront.R.2", -0.08, -0.05, -0.18),
    ("HairBack.1", 0.0, 0.08, -0.06),
    ("HairBack.2", 0.0, 0.09, -0.18),
    ("HairBack.3", 0.0, 0.10, -0.32),
):
    eb = arm_data.edit_bones.new(nm)
    eb.head = Vector((hx, hy, hz))
    eb.tail = Vector((hx, hy, hz - 0.10))
    if nm.endswith(".2"):
        eb.parent = arm_data.edit_bones[nm[:-2] + ".1"]
    elif nm.endswith(".3"):
        eb.parent = arm_data.edit_bones[nm[:-2] + ".2"]
    else:
        eb.parent = eb_r
rig_ops.safe_mode_set(bpy.context, "OBJECT", h_arm)

vg_root = h_obj.vertex_groups.new(name="HairRoot")
vg_back = h_obj.vertex_groups.new(name="HairBack.1")
for vi, v in enumerate(h_obj.data.vertices):
    if v.co.z >= 0.0:
        vg_root.add([vi], 1.0, "REPLACE")
    else:
        vg_back.add([vi], 1.0, "REPLACE")

rig_ops.export_socket_attachment_to_glb(
    bpy.context, h_obj, h_arm, Path({json.dumps(str(hair_disk))}),
    attach_socket="head_mount", physics_mode="hair_chain", use_skin_pigment=False, export_morph=False, cloth_sim=None,
)

# 2. Open Actor in HEAD_PARTS, enter SCULPT mode, displace vertices, apply non-uniform scale + move + rot, set active=None
res = sync_ops.open_context_job({json.dumps(str(job_json))})
assert res["ok"] is True
st = bpy.context.scene.oasis_studio
with oasis_studio.suppress_updates():
    st.active_tab = "HEAD_PARTS"
    st.prev_tab = "HEAD_PARTS"

hair_obj = bodyslide_ops.find_actor_slot_obj("hair")
arm_obj = bpy.data.objects["OasisHumanoid"]
local_arm = bpy.data.objects[str(hair_obj["oasis_local_armature"])]
assert hair_obj is not None and local_arm is not None

rig_ops.safe_mode_set(bpy.context, "SCULPT", hair_obj)
for i in range(0, len(hair_obj.data.vertices), 2):
    hair_obj.data.vertices[i].co += Vector((0.008, -0.012, 0.014))
rig_ops.safe_mode_set(bpy.context, "OBJECT", hair_obj)

hair_obj.rotation_mode = "XYZ"
hair_obj.location = Vector((0.012, -0.008, 0.022))
hair_obj.rotation_euler = Euler((math.radians(4.5), math.radians(-2.0), math.radians(3.0)), "XYZ")
hair_obj.scale = Vector((1.12, 0.94, 1.08))
bpy.context.view_layer.update()

# Record exact viewport reference before testing: Click 1 from active SCULPT mode, Clicks 2 & 3 with active=None!
mw_ref = hair_obj.matrix_world.copy()
arm_mw_ref = local_arm.matrix_world.copy()
expected_world_vs = np.array([list(mw_ref @ v.co) for v in hair_obj.data.vertices], dtype=np.float32)

skel_p = Path({json.dumps(str(ws["base"] / "meshes/actors/humanoid/skeleton.glb"))})
_, mat_sock_bl = rig_ops.resolve_socket_bl_matrix(skel_p, "head_mount", female_weight=1.0)
m_sock_w = arm_obj.matrix_world @ mat_sock_bl

pos_snapshots = []
for click in range(3):
    if click == 0:
        rig_ops.safe_mode_set(bpy.context, "SCULPT", hair_obj)
    else:
        rig_ops.safe_mode_set(bpy.context, "OBJECT", hair_obj)
        bpy.context.view_layer.objects.active = None
    exp = sync_ops.export_head_attachment_and_sync(bpy.context, notify_server=False)
    assert exp["vpath"] == {json.dumps(hair_vp)}, exp
    bpy.context.view_layer.update()

    # Verify < 0.001 mm (< 1e-6 m) translation drift & < 0.001 deg rotation drift on live objects
    loc_drift = (hair_obj.matrix_world.to_translation() - mw_ref.to_translation()).length
    rot_drift_deg = math.degrees(hair_obj.matrix_world.to_quaternion().rotation_difference(mw_ref.to_quaternion()).angle)
    arm_loc_drift = (local_arm.matrix_world.to_translation() - arm_mw_ref.to_translation()).length
    arm_rot_drift_deg = math.degrees(local_arm.matrix_world.to_quaternion().rotation_difference(arm_mw_ref.to_quaternion()).angle)
    assert loc_drift < 1e-6 and rot_drift_deg < 1e-3, f"Click {{click}} mesh drift: {{loc_drift}}m, {{rot_drift_deg}}deg"
    assert arm_loc_drift < 1e-6 and arm_rot_drift_deg < 1e-3, f"Click {{click}} arm drift: {{arm_loc_drift}}m, {{arm_rot_drift_deg}}deg"

    g, b = glb_io.parse_glb(Path({json.dumps(str(hair_disk))}).read_bytes())
    nodes = g.get("nodes") or []
    skin = g["skins"][0]
    joints = skin["joints"]
    jnames = [nodes[ji]["name"] for ji in joints]
    assert set(jnames) == {{"HairRoot", "HairFront.L.1", "HairFront.L.2", "HairFront.R.1", "HairFront.R.2", "HairBack.1", "HairBack.2", "HairBack.3"}}, jnames

    # Verify exact IBMs match rest world matrices (< 1e-4)
    ibms = glb_io.read_accessor(g, b, int(skin["inverseBindMatrices"])).reshape((-1, 4, 4))
    parent_of = {{}}
    for pi, nd in enumerate(nodes):
        for ci in nd.get("children") or []:
            parent_of[int(ci)] = pi
    def _nloc(ni):
        nd = nodes[ni]
        tr = nd.get("translation") or [0.0, 0.0, 0.0]
        rt = nd.get("rotation") or [0.0, 0.0, 0.0, 1.0]
        sc = nd.get("scale") or [1.0, 1.0, 1.0]
        return Matrix.Translation(Vector(tr)) @ Quaternion((rt[3], rt[0], rt[1], rt[2])).to_matrix().to_4x4() @ Matrix.Diagonal(Vector((sc[0], sc[1], sc[2], 1.0)))
    def _nworld(ni):
        m = _nloc(ni); p = parent_of.get(ni)
        while p is not None: m = _nloc(p) @ m; p = parent_of.get(p)
        return m
    for k, ji in enumerate(joints):
        err = float(np.max(np.abs((np.array(_nworld(ji), dtype=np.float32) @ ibms[k].T) - np.eye(4, dtype=np.float32))))
        assert err < 1e-4, f"Click {{click}} IBM err={{err}}"

    attrs = g["meshes"][0]["primitives"][0]["attributes"]
    assert "JOINTS_0" in attrs and "WEIGHTS_0" in attrs
    pos = glb_io.read_accessor(g, b, int(attrs["POSITION"]))
    pos_snapshots.append(pos.copy())

    # Verify < 0.1 mm world vertex parity against viewport mesh when mounted on head_mount
    exp_world = np.array([list(m_sock_w @ Vector((gx, -gz, gy))) for gx, gy, gz in pos], dtype=np.float32)
    from mathutils.kdtree import KDTree
    kd = KDTree(len(expected_world_vs))
    for i, p in enumerate(expected_world_vs): kd.insert(Vector(p), i)
    kd.balance()
    max_err = max(kd.find(Vector(p))[2] for p in exp_world)
    assert max_err < 1e-4, f"Click {{click}} world vert parity err={{max_err}}"

assert float(np.max(np.abs(pos_snapshots[1] - pos_snapshots[0]))) < 1e-6
assert float(np.max(np.abs(pos_snapshots[2] - pos_snapshots[0]))) < 1e-6
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [str(dcc_exe), "--background", "--python-exit-code", "1", "--python", str(driver)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"Blender failed:\n{proc.stdout[-2500:]}\n{proc.stderr[-2500:]}")

            base_hashes_after = {
                str(p.relative_to(ws["base"])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ws["base"].rglob("*")) if p.is_file()
            }
            self.assertEqual(base_hashes_before, base_hashes_after)


if __name__ == "__main__":
    unittest.main()
