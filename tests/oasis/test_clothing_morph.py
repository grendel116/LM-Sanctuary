"""Tests for Oasis rig Bone Collections, clothing morph/weight conforming, and Blender modes."""

from __future__ import annotations

import json
import math
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages"))

from oasis import anim_io, clothing_morph, forge3d


def _make_fake_mathutils():
    class FakeVec:
        def __init__(self, coords=(0.0, 0.0, 0.0)):
            self.x = float(coords[0])
            self.y = float(coords[1])
            self.z = float(coords[2])

        def __iter__(self):
            return iter((self.x, self.y, self.z))

        def __len__(self):
            return 3

        def __getitem__(self, idx):
            return (self.x, self.y, self.z)[idx]

        def __add__(self, other):
            return FakeVec((self.x + other[0], self.y + other[1], self.z + other[2]))

        def __sub__(self, other):
            return FakeVec((self.x - other[0], self.y - other[1], self.z - other[2]))

        def __mul__(self, scalar):
            return FakeVec((self.x * scalar, self.y * scalar, self.z * scalar))

        def __truediv__(self, scalar):
            return FakeVec((self.x / scalar, self.y / scalar, self.z / scalar))

        def dot(self, other) -> float:
            return self.x * other[0] + self.y * other[1] + self.z * other[2]

        def normalized(self):
            n = math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)
            if n <= 1e-12:
                return FakeVec((0.0, 0.0, 1.0))
            return FakeVec((self.x / n, self.y / n, self.z / n))

        def copy(self):
            return FakeVec((self.x, self.y, self.z))

    class FakeMat:
        def __init__(self, rows=None):
            if rows is None:
                self.rows = (
                    (1.0, 0.0, 0.0, 0.0),
                    (0.0, 1.0, 0.0, 0.0),
                    (0.0, 0.0, 1.0, 0.0),
                    (0.0, 0.0, 0.0, 1.0),
                )
            else:
                self.rows = tuple(tuple(float(v) for v in r) for r in rows)

        def to_3x3(self):
            return self

        def inverted_safe(self):
            return self

        def transposed(self):
            return self

        def __matmul__(self, other):
            if isinstance(other, FakeVec) or isinstance(other, (tuple, list)):
                x, y, z = float(other[0]), float(other[1]), float(other[2])
                return FakeVec((
                    self.rows[0][0] * x + self.rows[0][1] * y + self.rows[0][2] * z,
                    self.rows[1][0] * x + self.rows[1][1] * y + self.rows[1][2] * z,
                    self.rows[2][0] * x + self.rows[2][1] * y + self.rows[2][2] * z,
                ))
            return self

    class FakeKDTree:
        def __init__(self, size: int):
            self._items: list[tuple[FakeVec, int]] = []

        def insert(self, co, index: int) -> None:
            self._items.append((FakeVec(co), int(index)))

        def balance(self) -> None:
            pass

        def find_n(self, co, n: int):
            q = FakeVec(co)
            scored = []
            for p, idx in self._items:
                d = math.sqrt((p.x - q.x) ** 2 + (p.y - q.y) ** 2 + (p.z - q.z) ** 2)
                scored.append((d, p, idx))
            scored.sort(key=lambda t: t[0])
            return [(p, idx, d) for d, p, idx in scored[:n]]

        def find(self, co):
            return self.find_n(co, 1)[0]

    mathutils_mod = types.ModuleType("mathutils")
    mathutils_mod.Vector = FakeVec
    mathutils_mod.Matrix = FakeMat
    mathutils_mod.Quaternion = mock.MagicMock()
    mathutils_mod.Euler = mock.MagicMock()

    kdtree_mod = types.ModuleType("mathutils.kdtree")
    kdtree_mod.KDTree = FakeKDTree
    mathutils_mod.kdtree = kdtree_mod
    return mathutils_mod, kdtree_mod, FakeVec, FakeMat


def _make_fake_bpy():
    fake_bpy = types.ModuleType("bpy")
    fake_bpy.app = types.SimpleNamespace(
        background=True,
        timers=mock.MagicMock(),
        handlers=types.SimpleNamespace(persistent=lambda fn: fn, save_post=[]),
    )
    fake_bpy.types = types.SimpleNamespace(
        Panel=type("Panel", (), {}),
        Operator=type("Operator", (), {}),
        Scene=type("Scene", (), {}),
    )
    fake_bpy.utils = types.SimpleNamespace(
        register_class=mock.MagicMock(),
        unregister_class=mock.MagicMock(),
    )
    fake_bpy.context = types.SimpleNamespace(scene={})
    fake_bpy.props = mock.MagicMock()
    return fake_bpy


class _FakeBoneCollection:
    def __init__(self, name: str):
        self.name = name
        self.is_visible = True
        self.bones: set[str] = set()

    def assign(self, bone) -> None:
        self.bones.add(bone.name)

    def unassign(self, bone) -> None:
        self.bones.discard(bone.name)


class _FakeCollectionList(list):
    def get(self, name: str, default=None):
        for item in self:
            if item.name == name:
                return item
        return default

    def new(self, name: str):
        col = _FakeBoneCollection(name)
        self.append(col)
        return col

    def remove(self, col) -> None:
        if col in self:
            super().remove(col)


def _build_tight_bodice_glb(body_bytes: bytes) -> tuple[bytes, np.ndarray, np.ndarray]:
    body_gltf, body_bin = forge3d._parse_glb_chunks(body_bytes)
    body_pos, body_norms, _morphs, _bj, _bw = clothing_morph._extract_body_geometry(body_gltf, body_bin)
    torso_mask = (body_pos[:, 1] >= 0.85) & (body_pos[:, 1] <= 1.30)
    torso_idx = np.nonzero(torso_mask)[0]
    cloth_pos = (body_pos[torso_idx] + body_norms[torso_idx] * 0.004).astype("<f4")
    # Simple synthetic fan/strip triangles across the selected torso vertices
    n = len(cloth_pos)
    tris = np.array([[0, i, (i + 1) % n] for i in range(1, n - 1)], dtype="<u4").ravel()

    bin_buf = bytearray()
    bin_buf.extend(cloth_pos.tobytes())
    pos_len = len(bin_buf)
    idx_off = pos_len
    bin_buf.extend(tris.tobytes())
    idx_len = len(bin_buf) - idx_off

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0},
                        "indices": 1,
                    }
                ]
            }
        ],
        "buffers": [{"byteLength": len(bin_buf)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": pos_len, "target": 34962},
            {"buffer": 0, "byteOffset": idx_off, "byteLength": idx_len, "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "byteOffset": 0,
                "componentType": 5126,
                "count": int(n),
                "type": "VEC3",
                "min": [float(v) for v in np.min(cloth_pos, axis=0)],
                "max": [float(v) for v in np.max(cloth_pos, axis=0)],
            },
            {
                "bufferView": 1,
                "byteOffset": 0,
                "componentType": 5125,
                "count": int(len(tris)),
                "type": "SCALAR",
            },
        ],
    }
    return forge3d._pack_glb(gltf, bytes(bin_buf)), body_pos, body_norms


class TestClothingMorphAndRig(unittest.TestCase):
    def _import_tools(self):
        fake_bpy = _make_fake_bpy()
        mathutils_mod, kdtree_mod, fake_vec, fake_mat = _make_fake_mathutils()
        blender_dir = str((REPO_ROOT / "packages" / "oasis" / "blender").resolve())
        with mock.patch.dict(
            sys.modules,
            {"bpy": fake_bpy, "mathutils": mathutils_mod, "mathutils.kdtree": kdtree_mod},
        ):
            for k in [m for m in list(sys.modules) if m == "sanctuary_oasis_tools" or m.startswith("sanctuary_oasis_tools.")]:
                sys.modules.pop(k, None)
            sys.path.insert(0, blender_dir)
            try:
                import sanctuary_oasis_tools
                from sanctuary_oasis_tools import morph_ops, rig_ops

                return sanctuary_oasis_tools, rig_ops, morph_ops, fake_vec, fake_mat
            finally:
                if blender_dir in sys.path:
                    sys.path.remove(blender_dir)

    def test_all_71_bones_classify_and_context_visibility(self):
        _tools, rig_ops, _morph_ops, _fv, _fm = self._import_tools()
        skel_path = REPO_ROOT / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "skeleton.glb"
        skel = anim_io.load_skeleton_def(lambda _vp: skel_path)
        bone_names = [str(b["name"]) for b in skel["bones"]]
        self.assertEqual(len(bone_names), 71)

        arm_data = types.SimpleNamespace(
            bones=[types.SimpleNamespace(name=bn) for bn in bone_names],
            collections=_FakeCollectionList([_FakeBoneCollection("Physics / Secondary")]),
        )
        arm_obj = types.SimpleNamespace(data=arm_data)

        for bn in bone_names:
            col = rig_ops.classify_bone_collection(bn)
            self.assertIn(col, rig_ops.BONE_COLLECTION_ORDER)

        expected = {
            "base_body": {"Core Rig"},
            "actor": {"Core Rig"},
            "clothing": {"Core Rig", "Cloth"},
            "wings": {"Core Rig", "Wings"},
            "hair": {"Core Rig", "Hair"},
            "animation": {"Core Rig"},
        }
        for mode, vis_set in expected.items():
            state = rig_ops.organize_rig_bone_collections(arm_obj, context_mode=mode)
            self.assertIsNone(arm_data.collections.get("Physics / Secondary"))
            self.assertEqual([c.name for c in arm_data.collections], list(rig_ops.BONE_COLLECTION_ORDER))
            self.assertEqual({k for k, v in state.items() if v}, vis_set)

        sebile_yaml = (
            REPO_ROOT / "packages" / "oasis" / "plugins" / "sanctuary.oesp" / "records" / "actors" / "sanctuary_actor_sebile.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("body: meshes/actors/humanoid/female_body.glb", sebile_yaml)

    def test_conform_silk_wrap_to_male_body_preserves_cloth_weights(self):
        wrap_path = REPO_ROOT / "packages" / "oasis" / "plugins" / "sanctuary.oesp" / "meshes" / "armor" / "silk_sanctuary_wrap.glb"
        male_path = REPO_ROOT / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "male_body.glb"
        skel_path = REPO_ROOT / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "skeleton.glb"
        skel = anim_io.load_skeleton_def(lambda _vp: skel_path)
        cloth_indices = {i for i, b in enumerate(skel["bones"]) if str(b["name"]).startswith("Cloth")}

        raw_wrap = wrap_path.read_bytes()
        raw_male = male_path.read_bytes()
        conformed, report = clothing_morph.conform_clothing_glb_to_body_glb(
            raw_wrap,
            raw_male,
            transfer_weights=True,
            preserve_cloth_weights=True,
            cloth_bone_indices=cloth_indices,
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["morph_targets"], ["Small", "Regular", "Muscular", "Large", "Toned", "Heroic"])
        info = forge3d.inspect_glb_bytes(conformed)
        self.assertEqual(info["vertex_count"], 450)

        # Verify Cloth* weights are intact and Small contracts while Large/Heroic expand
        orig_gltf, orig_bin = forge3d._parse_glb_chunks(raw_wrap)
        new_gltf, new_bin = forge3d._parse_glb_chunks(conformed)
        orig_attrs = orig_gltf["meshes"][0]["primitives"][0]["attributes"]
        new_attrs = new_gltf["meshes"][0]["primitives"][0]["attributes"]

        orig_j = clothing_morph._read_accessor_array(orig_gltf, orig_bin, orig_attrs["JOINTS_0"])
        orig_w = clothing_morph._read_accessor_array(orig_gltf, orig_bin, orig_attrs["WEIGHTS_0"])
        new_j = clothing_morph._read_accessor_array(new_gltf, new_bin, new_attrs["JOINTS_0"])
        new_w = clothing_morph._read_accessor_array(new_gltf, new_bin, new_attrs["WEIGHTS_0"])
        for i in range(len(orig_j)):
            if any(int(j) in cloth_indices and float(wt) > 0.0 for j, wt in zip(orig_j[i], orig_w[i])):
                np.testing.assert_array_equal(new_j[i], orig_j[i])
                np.testing.assert_allclose(new_w[i], orig_w[i], atol=1e-5)

        pos = clothing_morph._read_accessor_array(new_gltf, new_bin, new_attrs["POSITION"])
        names = new_gltf["meshes"][0]["extras"]["targetNames"]
        targets = new_gltf["meshes"][0]["primitives"][0]["targets"]
        small_delta = clothing_morph._read_accessor_array(new_gltf, new_bin, targets[names.index("Small")]["POSITION"])
        large_delta = clothing_morph._read_accessor_array(new_gltf, new_bin, targets[names.index("Large")]["POSITION"])
        small_rad = np.mean(np.linalg.norm((pos + small_delta)[:, [0, 2]], axis=1))
        base_rad = np.mean(np.linalg.norm(pos[:, [0, 2]], axis=1))
        large_rad = np.mean(np.linalg.norm((pos + large_delta)[:, [0, 2]], axis=1))
        self.assertLess(small_rad, base_rad)
        self.assertGreater(large_rad, base_rad)

    def test_conform_tight_bodice_to_female_body_clearance_and_weights(self):
        fem_path = REPO_ROOT / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "female_body.glb"
        raw_fem = fem_path.read_bytes()
        bodice_glb, body_pos, body_norms = _build_tight_bodice_glb(raw_fem)

        conformed, report = clothing_morph.conform_clothing_glb_to_body_glb(
            bodice_glb,
            raw_fem,
            transfer_weights=True,
        )
        self.assertEqual(report["morph_targets"], ["Petite", "Regular", "Athletic", "Chubby", "Lusty", "Luscious"])
        self.assertTrue(report["transferred_weights"])

        fem_gltf, fem_bin = forge3d._parse_glb_chunks(raw_fem)
        _, _, fem_deltas, _, _ = clothing_morph._extract_body_geometry(fem_gltf, fem_bin)

        c_gltf, c_bin = forge3d._parse_glb_chunks(conformed)
        c_prim = c_gltf["meshes"][0]["primitives"][0]
        c_pos = clothing_morph._read_accessor_array(c_gltf, c_bin, c_prim["attributes"]["POSITION"])
        c_j = clothing_morph._read_accessor_array(c_gltf, c_bin, c_prim["attributes"]["JOINTS_0"])
        c_w = clothing_morph._read_accessor_array(c_gltf, c_bin, c_prim["attributes"]["WEIGHTS_0"])

        np.testing.assert_allclose(np.sum(c_w, axis=1), 1.0, atol=1e-4)
        self.assertTrue(np.any(c_j > 0))

        names = c_gltf["meshes"][0]["extras"]["targetNames"]
        for tname, tmap in zip(names, c_prim["targets"]):
            c_delta = clothing_morph._read_accessor_array(c_gltf, c_bin, tmap["POSITION"])
            morphed_cloth = c_pos + c_delta
            morphed_body = body_pos + fem_deltas[tname]
            idx_m, _ = clothing_morph._chunked_knn(morphed_cloth, morphed_body, k=1)
            idx_m = idx_m[:, 0]
            clearance = np.sum((morphed_cloth - morphed_body[idx_m]) * body_norms[idx_m], axis=1)
            self.assertGreaterEqual(float(np.min(clearance)), 0.0024, msg=f"Poke-through on morph {tname}")

    def test_blender_conform_and_launch_scripts(self):
        _tools, _rig_ops, morph_ops, FakeVec, FakeMat = self._import_tools()

        class FakeShapeKeyBlock:
            def __init__(self, name: str, coords: list[FakeVec]):
                self.name = name
                self.data = [types.SimpleNamespace(co=c.copy()) for c in coords]
                self.slider_min = 0.0
                self.slider_max = 1.0
                self.value = 0.0

        class FakeKeyBlocks(list):
            def get(self, name: str, default=None):
                for kb in self:
                    if kb.name == name:
                        return kb
                return default

        class FakeVertexGroups(list):
            def new(self, *, name: str):
                vg = types.SimpleNamespace(name=name, index=len(self), added={}, remove=lambda _idxs: None)
                vg.add = lambda idxs, w, _mode: [vg.added.__setitem__(idx, w) for idx in idxs]
                self.append(vg)
                return vg

        class FakeObj:
            def __init__(self, name: str, coords: list[FakeVec], norms: list[FakeVec], key_blocks=None, vgroups=None):
                self.name = name
                self.type = "MESH"
                self.matrix_world = FakeMat()
                self.modifiers = []
                self.parent = None
                self.matrix_parent_inverse = FakeMat()
                self.vertex_groups = vgroups or FakeVertexGroups()
                verts = [
                    types.SimpleNamespace(
                        co=c.copy(),
                        normal=n.copy(),
                        groups=[],
                    )
                    for c, n in zip(coords, norms)
                ]
                sk = types.SimpleNamespace(key_blocks=FakeKeyBlocks(key_blocks or []))
                self.data = types.SimpleNamespace(vertices=verts, edges=[], shape_keys=sk if key_blocks else None)

            def shape_key_add(self, *, name: str, from_mix: bool = False):
                if self.data.shape_keys is None:
                    self.data.shape_keys = types.SimpleNamespace(key_blocks=FakeKeyBlocks())
                basis_coords = [v.co.copy() for v in self.data.vertices]
                kb = FakeShapeKeyBlock(name, basis_coords)
                self.data.shape_keys.key_blocks.append(kb)
                return kb

        body_coords = [
            FakeVec((0.0, 0.0, 1.0)),
            FakeVec((0.1, 0.0, 1.0)),
            FakeVec((0.0, 0.1, 1.0)),
        ]
        body_norms = [FakeVec((0.0, -1.0, 0.0)) for _ in body_coords]
        luscious_coords = [FakeVec((c.x, c.y - 0.04, c.z)) for c in body_coords]
        body_vgs = FakeVertexGroups()
        spine_vg = body_vgs.new(name="Spine1")
        body_obj = FakeObj(
            "Ref_Body",
            body_coords,
            body_norms,
            key_blocks=[FakeShapeKeyBlock("Basis", body_coords), FakeShapeKeyBlock("Luscious", luscious_coords)],
            vgroups=body_vgs,
        )
        for v in body_obj.data.vertices:
            v.groups = [types.SimpleNamespace(group=spine_vg.index, weight=1.0)]

        cloth_coords = [FakeVec((0.05, -0.005, 1.0))]
        cloth_obj = FakeObj("SilkWrap", cloth_coords, [FakeVec((0.0, -1.0, 0.0))])
        transferred = morph_ops.conform_blender_clothing_to_body(
            cloth_obj,
            body_obj,
            transfer_weights=True,
            preserve_cloth_weights=True,
            rig_obj=None,
        )
        self.assertEqual(transferred, ["Luscious"])
        self.assertIsNotNone(cloth_obj.data.shape_keys.key_blocks.get("Luscious"))
        self.assertLess(cloth_obj.data.shape_keys.key_blocks.get("Luscious").data[0].co.y, -0.04)
        self.assertEqual(cloth_obj.vertex_groups[0].name, "Spine1")
        self.assertAlmostEqual(cloth_obj.vertex_groups[0].added[0], 1.0, places=5)

        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp)
            scripts: list[str] = []

            def _fake_run(args, **kwargs):
                sp = Path(args[-1])
                scripts.append(sp.read_text(encoding="utf-8"))
                out_blend = Path(args[-1]).with_suffix(".blend")
                out_blend.write_bytes(b"BLENDER")
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with (
                mock.patch.object(forge3d, "detect_dcc_executable", return_value=Path("blender")),
                mock.patch.object(forge3d.subprocess, "run", side_effect=_fake_run),
                mock.patch.object(forge3d.subprocess, "Popen") as popen,
            ):
                popen.return_value.pid = 88
                bones = [{"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0]}]
                res_body = forge3d.launch_dcc_for_base_body(
                    Path("female_body.glb"),
                    "meshes/actors/humanoid/female_body.glb",
                    fake_repo,
                    bones=bones,
                    blend_path=fake_repo / "base.blend",
                )
                res_cloth = forge3d.launch_dcc_for_clothing(
                    "sanctuary:item_silk_sanctuary_wrap",
                    Path("silk_sanctuary_wrap.glb"),
                    "meshes/armor/silk_sanctuary_wrap.glb",
                    fake_repo,
                    body_glb_path=Path("female_body.glb"),
                    bones=bones,
                    blend_path=fake_repo / "cloth.blend",
                )

            self.assertEqual(res_body["rig_mode"], "base_body")
            self.assertEqual(res_cloth["rig_mode"], "clothing")
            self.assertEqual(len(scripts), 2)
            for sc in scripts:
                compile(sc, "<dcc_build>", "exec")
            self.assertIn('context_mode="base_body"', scripts[0])
            self.assertIn('context_mode="clothing"', scripts[1])
            self.assertIn("is_reference_body=True", scripts[1])
            cloth_gui = (fake_repo / "data" / "tmp" / "scratch" / "cloth_gui.py").read_text(encoding="utf-8")
            compile(cloth_gui, "<cloth_gui>", "exec")
            self.assertIn('context_mode="clothing"', cloth_gui)

    def test_save_post_auto_exports_glbs_and_gui_syncs_slot_paths(self):
        tools, _rig_ops, _morph_ops, _fv, _fm = self._import_tools()
        mesh_ops = tools.mesh_ops
        fake_bpy = mesh_ops.bpy

        fake_bpy.app.background = True
        tools.register()
        tools.register()
        self.assertEqual(fake_bpy.app.handlers.save_post.count(mesh_ops.on_save_export_oasis_assets), 1)

        fake_bpy.context.scene = {"oasis_actor_slot_paths": json.dumps({"lashes": "meshes/actors/edited/actor_sebile/lashes.glb"})}
        with mock.patch.object(mesh_ops, "export_model_from_scene", return_value=[Path("lashes.glb")]) as exp:
            # No-op in background mode
            mesh_ops.on_save_export_oasis_assets()
            exp.assert_not_called()

            # Exports automatically in GUI mode when scene tracks actor slots or model GLB
            fake_bpy.app.background = False
            mesh_ops.on_save_export_oasis_assets()
            exp.assert_called_once_with(fake_bpy.context.scene)

            exp.reset_mock()
            fake_bpy.context.scene = {"oasis_model_glb_relpath": "meshes/armor/silk_sanctuary_wrap.glb"}
            mesh_ops.on_save_export_oasis_assets()
            exp.assert_called_once_with(fake_bpy.context.scene)

        tools.unregister()
        self.assertNotIn(mesh_ops.on_save_export_oasis_assets, fake_bpy.app.handlers.save_post)

        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp)
            blend_path = fake_repo / "sanctuary_actor_sebile.blend"
            blend_path.write_bytes(b"BLENDER")
            slot_map = {
                "body": "meshes/actors/humanoid/female_body.glb",
                "lashes": "meshes/actors/edited/actor_sebile/lashes.glb",
            }
            with mock.patch.object(forge3d.subprocess, "Popen") as popen:
                popen.return_value.pid = 99
                pid = forge3d._launch_blender_gui(
                    Path("blender"),
                    blend_path,
                    fake_repo,
                    is_animation=False,
                    rig_mode="actor",
                    slot_vpaths=slot_map,
                )
            self.assertEqual(pid, 99)
            gui_script = (fake_repo / "data" / "tmp" / "scratch" / "sanctuary_actor_sebile_gui.py").read_text(encoding="utf-8")
            compile(gui_script, "<actor_slot_gui>", "exec")
            self.assertIn("oasis_actor_slot_paths", gui_script)
            self.assertIn("meshes/actors/edited/actor_sebile/lashes.glb", gui_script)
            self.assertIn("meshes/actors/humanoid/female_body.glb", gui_script)

    def test_conform_clothing_decodes_sparse_only_body_morphs(self):
        # 4-vertex body quad + sparse-only morph displacing vertices [1, 2] by [0.12, 0.0, 0.04]
        body_pos = np.array(
            [[0.0, 0.9, 0.0], [0.2, 1.0, 0.05], [0.2, 1.2, 0.05], [0.0, 1.2, 0.0]],
            dtype="<f4",
        )
        body_tris = np.array([0, 1, 2, 0, 2, 3], dtype="<u2")
        body_joints = np.tile(np.array([1, 0, 0, 0], dtype="<u1"), (4, 1))
        body_weights = np.tile(np.array([1.0, 0.0, 0.0, 0.0], dtype="<f4"), (4, 1))
        sp_idx = np.array([1, 2], dtype="<u2")
        sp_delta = np.array([[0.12, 0.0, 0.04], [0.12, 0.0, 0.04]], dtype="<f4")

        bin_buf = bytearray()
        bvs: list[dict] = []

        def push_bv(raw: bytes, target: int | None = None) -> int:
            while len(bin_buf) % 4 != 0:
                bin_buf.append(0)
            off = len(bin_buf)
            bin_buf.extend(raw)
            while len(bin_buf) % 4 != 0:
                bin_buf.append(0)
            idx = len(bvs)
            bv = {"buffer": 0, "byteOffset": off, "byteLength": len(raw)}
            if target is not None:
                bv["target"] = target
            bvs.append(bv)
            return idx

        bv_pos = push_bv(body_pos.tobytes(), 34962)
        bv_idx = push_bv(body_tris.tobytes(), 34963)
        bv_jnt = push_bv(body_joints.tobytes(), 34962)
        bv_wgt = push_bv(body_weights.tobytes(), 34962)
        bv_sp_i = push_bv(sp_idx.tobytes())
        bv_sp_v = push_bv(sp_delta.tobytes())

        body_gltf = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0}],
            "meshes": [{
                "primitives": [{
                    "attributes": {"POSITION": 0, "JOINTS_0": 2, "WEIGHTS_0": 3},
                    "indices": 1,
                    "targets": [{"POSITION": 4}],
                }],
                "extras": {"targetNames": ["Lusty"]},
            }],
            "buffers": [{"byteLength": len(bin_buf)}],
            "bufferViews": bvs,
            "accessors": [
                {"bufferView": bv_pos, "componentType": 5126, "count": 4, "type": "VEC3"},
                {"bufferView": bv_idx, "componentType": 5123, "count": 6, "type": "SCALAR"},
                {"bufferView": bv_jnt, "componentType": 5121, "count": 4, "type": "VEC4"},
                {"bufferView": bv_wgt, "componentType": 5126, "count": 4, "type": "VEC4"},
                {
                    "componentType": 5126,
                    "count": 4,
                    "type": "VEC3",
                    "sparse": {
                        "count": 2,
                        "indices": {"bufferView": bv_sp_i, "byteOffset": 0, "componentType": 5123},
                        "values": {"bufferView": bv_sp_v, "byteOffset": 0},
                    },
                },
            ],
        }
        body_glb = forge3d._pack_glb(body_gltf, bytes(bin_buf))

        cloth_pos = (body_pos[[0, 1, 2]] + np.array([0.0, 0.0, 0.002], dtype="<f4")).astype("<f4")
        cloth_tris = np.array([0, 1, 2], dtype="<u4")
        cb = bytearray()
        cb.extend(cloth_pos.tobytes())
        c_pos_len = len(cb)
        cb.extend(cloth_tris.tobytes())
        c_idx_len = len(cb) - c_pos_len
        cloth_gltf = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
            "buffers": [{"byteLength": len(cb)}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": c_pos_len, "target": 34962},
                {"buffer": 0, "byteOffset": c_pos_len, "byteLength": c_idx_len, "target": 34963},
            ],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 1, "componentType": 5125, "count": 3, "type": "SCALAR"},
            ],
        }
        cloth_glb = forge3d._pack_glb(cloth_gltf, bytes(cb))

        conformed_bytes, summary = clothing_morph.conform_clothing_glb_to_body_glb(cloth_glb, body_glb)
        self.assertEqual(summary["morph_targets"], ["Lusty"])
        c_gltf, c_bin = forge3d._parse_glb_chunks(conformed_bytes)
        deltas = clothing_morph._read_accessor_array(c_gltf, c_bin, c_gltf["meshes"][0]["primitives"][0]["targets"][0]["POSITION"])
        self.assertGreater(float(deltas[1, 0]), 0.05)
        self.assertGreater(float(deltas[2, 2]), 0.015)


if __name__ == "__main__":
    unittest.main()
