"""Unit & route tests for the Oasis AI-native 3D modeling pipeline."""

from __future__ import annotations

import base64
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages"))

from oasis import forge3d, modeling_bridge
from oasis.routes import oasis as oasis_routes
from oasis.routes.oasis import oasis_bp
from sanctuary.adapters import vram_orchestrator


def _make_minimal_glb(*, omit_byte_offset: bool = False, y_offset: float = 0.0) -> bytes:
    """Build a minimal valid glTF 2.0 binary with 3 vertices (1 triangle)."""
    positions = struct.pack(
        "<9f",
        0.0, y_offset, 0.0,
        4.0, y_offset, 0.0,
        0.0, y_offset + 3.0, 5.0,
    )
    bv: dict[str, int] = {"buffer": 0, "byteLength": len(positions)}
    if not omit_byte_offset:
        bv["byteOffset"] = 0
    gltf = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(positions)}],
        "bufferViews": [bv],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0.0, y_offset, 0.0],
                "max": [4.0, y_offset + 3.0, 5.0],
            }
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_pad = (-len(json_bytes)) % 4
    if json_pad:
        json_bytes += b" " * json_pad
    bin_pad = (-len(positions)) % 4
    bin_bytes = positions + (b"\x00" * bin_pad)
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)
    return (
        struct.pack("<3I", 0x46546C67, 2, total_len)
        + struct.pack("<2I", len(json_bytes), 0x4E4F534A)
        + json_bytes
        + struct.pack("<2I", len(bin_bytes), 0x004E4942)
        + bin_bytes
    )


class TestModelingPipeline(unittest.TestCase):
    def test_modeling_bridge_probes_and_filters_reachable_mcp(self):
        with mock.patch.object(modeling_bridge, "_tcp_reachable", side_effect=lambda h, p, timeout_s=0.15: p == 9191):
            mcp = modeling_bridge.get_active_mcp_servers()
            self.assertEqual(mcp, {"blender_mcp": {"url": "http://127.0.0.1:9191/"}})
            status = modeling_bridge.probe_modeling_services()
            self.assertTrue(status["ok"])
            self.assertTrue(status["services"]["blender_mcp"]["reachable"])
            self.assertNotIn("newera_3d", status["services"])

    def test_modeling_bridge_starts_blender_mcp_headless(self):
        with (
            mock.patch.object(
                modeling_bridge,
                "_tcp_reachable",
                side_effect=lambda _h, p, timeout_s=0.15: p == 9191,
            ),
            mock.patch.object(modeling_bridge, "_wait_for_tcp", return_value=True),
            mock.patch.object(modeling_bridge, "_managed_pid", return_value=42),
            mock.patch.object(modeling_bridge.forge3d, "launch_dcc_with_mcp", return_value={"ok": True}) as launch,
        ):
            result = modeling_bridge.start_service("blender_mcp", with_blender=True, headless=True)
        self.assertTrue(result["ok"])
        launch.assert_called_once_with(background=True)

    def test_apply_forged_assets_supports_prefab_and_object_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "custom.oesl"
            plugin.mkdir(parents=True)
            for rec_type, expected_folder, eid in (
                ("Prefab", "prefabs", "sanctuary:object_stone_chamber_floor"),
                ("Object", "objects", "sanctuary:object_lounge"),
            ):
                forge3d.apply_forged_assets_to_record(
                    editor_id=eid,
                    item_class="Prefab",
                    primary_element="AlSi",
                    mass_mg=5000000,
                    dimensions_m=[14.0, 6.2, 14.0],
                    mesh_vpath=f"meshes/forged/{forge3d._slug(eid)}.glb",
                    existing_records=[{"editor_id": eid, "record_type": rec_type, "defining_plugin": "core", "data": {}}],
                    ensure_staging_fn=lambda: plugin,
                    next_local_id_fn=lambda _d: 0x0100,
                    safe_stem_fn=lambda s: s.replace(":", "_"),
                )
                out = plugin / "records" / expected_folder / f"{eid.replace(':', '_')}.yaml"
                self.assertTrue(out.is_file())
                self.assertIn(f"record_type: {rec_type}", out.read_text(encoding="utf-8"))

    def test_launch_dcc_with_mcp_emits_valid_python_and_online_mode(self):
        captured: list[tuple[str, list[str] | None, list[str] | None]] = []

        def _fake_launch(expr: str, *, extra_args=None, post_args=None):
            compile(expr, "<dcc_expr>", "exec")
            captured.append((expr, extra_args, post_args))
            return Path("blender.exe"), 1234

        with mock.patch.object(forge3d, "_launch_dcc_expression", side_effect=_fake_launch):
            forge3d.launch_dcc_with_mcp(background=True)
            forge3d.launch_dcc_for_glb(Path("test.glb"))
        self.assertEqual(captured[0][1], ["--background", "--online-mode"])
        self.assertEqual(captured[0][2], ["--command", "blender_mcp"])
        self.assertEqual(len(captured), 2)

    def test_normalize_glb_bytes_adds_missing_byte_offset(self):
        raw = _make_minimal_glb(omit_byte_offset=True)
        norm, count, dims = forge3d.normalize_glb_bytes(raw)
        self.assertEqual(count, 3)
        self.assertEqual(dims, [4.0, 3.0, 5.0])
        jlen, _ = struct.unpack_from("<2I", norm, 12)
        parsed = json.loads(norm[20 : 20 + jlen].decode("utf-8"))
        self.assertEqual(parsed["bufferViews"][0]["byteOffset"], 0)

        with self.assertRaises(ValueError):
            forge3d.normalize_glb_bytes(b"not-a-glb")

    def test_import_cell_glb_stages_architecture_and_cell_yaml(self):
        raw = _make_minimal_glb(omit_byte_offset=True)
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "custom.oesl"
            plugin.mkdir(parents=True)
            counter = iter(range(0x0100, 0x0110))

            res = forge3d.import_cell_glb(
                cell_editor_id="custom:cell_study",
                display_name="Stone Study",
                interior=True,
                glb_bytes=raw,
                existing_records=[],
                ensure_staging_fn=lambda: plugin,
                next_local_id_fn=lambda _d: next(counter),
                safe_stem_fn=lambda s: s.replace(":", "_"),
            )
            self.assertEqual(res["cell_editor_id"], "custom:cell_study")
            self.assertEqual(res["shell_editor_id"], "custom:arch_cell_study")
            self.assertTrue((plugin / res["mesh_vpath"]).is_file())
            self.assertTrue((plugin / "records" / "cells" / "custom_cell_study.yaml").is_file())
            arch_yaml = plugin / "records" / "items" / "custom_arch_cell_study.yaml"
            self.assertTrue(arch_yaml.is_file())
            self.assertIn("AlSi:", arch_yaml.read_text(encoding="utf-8"))

    def test_routes_modeling_status_and_import_cell_glb(self):
        app = Flask(__name__)
        app.register_blueprint(oasis_bp, url_prefix="/api/oasis")
        client = app.test_client()

        with mock.patch("oasis.modeling_bridge._tcp_reachable", return_value=False):
            r = client.get("/api/oasis/modeling/status")
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.get_json()["ok"])

        raw = _make_minimal_glb()
        b64 = base64.b64encode(raw).decode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            active_plugin = Path(tmp) / "sanctuary.oesp"
            active_plugin.mkdir(parents=True)
            counter = iter(range(0x2000, 0x2010))
            with (
                mock.patch("oasis.routes.oasis._read_opak_payload", return_value={"records": []}),
                mock.patch("oasis.routes.oasis._ensure_active_plugin", return_value=active_plugin),
                mock.patch("oasis.routes.oasis._next_plugin_local_id", side_effect=lambda _d: next(counter)),
                mock.patch("oasis.routes.oasis._run_plugin_tx", side_effect=lambda fn: fn()),
                mock.patch("oasis.routes.oasis.build_ck_catalog", return_value={"records": []}),
            ):
                resp = client.post(
                    "/api/oasis/ck/forge3d/import_cell_glb",
                    json={
                        "cell_editor_id": "sanctuary:cell_garden",
                        "display_name": "Outdoor Garden",
                        "interior": False,
                        "glb_base64": b64,
                    },
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertTrue(body["ok"])
                self.assertFalse(body["interior"])

    def test_import_glb_grounds_item_mesh_by_default(self):
        app = Flask(__name__)
        app.register_blueprint(oasis_bp, url_prefix="/api/oasis")
        client = app.test_client()
        raw = _make_minimal_glb(y_offset=-2.5)
        b64 = base64.b64encode(raw).decode("ascii")
        existing = [{
            "record_type": "Item",
            "editor_id": "sanctuary:item_test",
            "defining_plugin": "sanctuary",
            "local_id": 0x101,
            "data": {
                "item_class": "Clutter",
                "mesh_archetype": "item_test",
                "dimensions_m": [0.5, 0.5, 0.5],
                "parts": {"primary": {"material_mg": {"AlSi": 100000}}},
            },
        }, {
            "record_type": "Cell",
            "editor_id": "sanctuary:cell_test",
            "defining_plugin": "sanctuary",
            "local_id": 0x102,
            "data": {"display_name": "Test Cell", "placed_refs": [{
                "ref_id": "test_01",
                "base": "sanctuary:item_test",
                "position": [0.0, 2.5, 0.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "scale": 1.0,
            }]},
        }]
        with tempfile.TemporaryDirectory() as tmp:
            active_plugin = Path(tmp) / "sanctuary.oesp"
            active_plugin.mkdir(parents=True)
            with (
                mock.patch("oasis.routes.oasis._read_opak_payload", return_value={"records": existing}),
                mock.patch("oasis.routes.oasis._ensure_active_plugin", return_value=active_plugin),
                mock.patch("oasis.routes.oasis._run_plugin_tx", side_effect=lambda fn: fn()),
                mock.patch("oasis.routes.oasis.build_ck_catalog", return_value={"records": []}),
                mock.patch("oasis.routes.oasis._mesh_min_y", return_value=-2.5),
            ):
                resp = client.post(
                    "/api/oasis/ck/forge3d/import_glb",
                    json={"editor_id": "sanctuary:item_test", "glb_base64": b64},
                )
            self.assertEqual(resp.status_code, 200, msg=resp.get_data(as_text=True))
            override = forge3d._load_existing_yaml_doc(
                active_plugin / "records" / "items" / "sanctuary_item_test.yaml"
            )
            grounded = active_plugin / override["data"]["mesh_path"]
            self.assertTrue(forge3d.inspect_glb_bytes(grounded.read_bytes())["grounded_y"])
            cell_override = forge3d._load_existing_yaml_doc(
                active_plugin / "records" / "cells" / "sanctuary_cell_test.yaml"
            )
            self.assertEqual(
                cell_override["data"]["placed_refs"][0]["position"][1],
                0.0,
            )

    def test_cell_ref_save_skips_resource_pool_simulation(self):
        records = [{
            "record_type": "Cell",
            "editor_id": "sanctuary:cell_test",
            "defining_plugin": "sanctuary",
            "local_id": 0x102,
            "data": {"placed_refs": [{
                "ref_id": "prop_01",
                "base": "core:item_test",
                "position": [0.0, 1.0, 0.0],
            }]},
        }]
        with tempfile.TemporaryDirectory() as tmp:
            active_plugin = Path(tmp) / "sanctuary.oesp"
            active_plugin.mkdir(parents=True)
            with (
                mock.patch.object(oasis_routes, "_read_opak_payload", return_value={"records": records}),
                mock.patch.object(oasis_routes, "_ensure_active_plugin", return_value=active_plugin),
                mock.patch.object(oasis_routes, "compile_world", return_value={"ok": True}),
                mock.patch.object(oasis_routes, "build_ck_catalog", return_value={"ok": True}) as catalog,
            ):
                oasis_routes._save_active_cell_ref({
                    "cell_id": "sanctuary:cell_test",
                    "ref_id": "prop_01",
                    "position": [0.0, 0.0, 0.0],
                })
        catalog.assert_called_once_with(cell_id="sanctuary:cell_test")

    def test_modeling_bridge_returns_empty_when_unreachable(self):
        with mock.patch.object(modeling_bridge, "_tcp_reachable", return_value=False):
            self.assertEqual(modeling_bridge.get_active_mcp_servers(), {})
        with mock.patch.object(modeling_bridge, "_tcp_reachable", return_value=True):
            servers = modeling_bridge.get_active_mcp_servers()
            self.assertEqual(list(servers.keys()), ["blender_mcp"])

    def test_inspect_and_prepare_oasis_glb_merges_parts_and_grounds_y(self):
        raw_single = _make_minimal_glb()
        info_single = forge3d.inspect_glb_bytes(raw_single)
        self.assertEqual(info_single["bounds_min"], [0.0, 0.0, 0.0])
        self.assertEqual(info_single["bounds_max"], [4.0, 3.0, 5.0])
        self.assertTrue(info_single["grounded_y"])
        self.assertEqual(info_single["mesh_count"], 1)
        self.assertEqual(info_single["primitive_count"], 1)
        self.assertEqual(info_single["parts"], [])

        # Build a 2-mesh / 2-material GLB with negative Y (-0.5..0.5)
        pos_a = struct.pack("<9f", 0.0, -0.5, 0.0, 0.2, -0.5, 0.0, 0.0, 0.0, 0.2)
        pos_b = struct.pack("<9f", 0.0, 0.0, 0.0, 0.2, 0.0, 0.0, 0.0, 0.5, 0.2)
        idx_ab = struct.pack("<3H", 0, 1, 2)
        buf = pos_a + pos_b + idx_ab
        bvs = [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_a)},
            {"buffer": 0, "byteOffset": len(pos_a), "byteLength": len(pos_b)},
            {"buffer": 0, "byteOffset": len(pos_a) + len(pos_b), "byteLength": len(idx_ab)},
        ]
        gltf = {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": len(buf)}],
            "bufferViews": bvs,
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 2, "componentType": 5123, "count": 3, "type": "SCALAR"},
            ],
            "materials": [{"name": "gilded_frame.001"}, {"name": "wax"}],
            "nodes": [{"mesh": 0}, {"mesh": 1}],
            "scenes": [{"nodes": [0, 1]}],
            "scene": 0,
            "meshes": [
                {"name": "Frame", "primitives": [{"attributes": {"POSITION": 0}, "indices": 2, "material": 0}]},
                {"name": "Candles", "primitives": [{"attributes": {"POSITION": 1}, "indices": 2, "material": 1}]},
            ],
        }
        multi_raw = forge3d._pack_glb(gltf, buf)
        pre_info = forge3d.inspect_glb_bytes(multi_raw)
        self.assertFalse(pre_info["grounded_y"])
        self.assertEqual(pre_info["mesh_count"], 2)

        merged_bytes, vcnt, dims, parts = forge3d.prepare_oasis_glb_bytes(multi_raw, ground_y=True)
        self.assertEqual(vcnt, 6)
        self.assertEqual(dims, [0.2, 1.0, 0.2])
        self.assertEqual(
            parts,
            [
                {"name": "gilded_frame", "index_start": 0, "index_count": 3},
                {"name": "wax", "index_start": 3, "index_count": 3},
            ],
        )
        post_info = forge3d.inspect_glb_bytes(merged_bytes)
        self.assertTrue(post_info["grounded_y"])
        self.assertEqual(post_info["bounds_min"][1], 0.0)
        self.assertEqual(post_info["bounds_max"][1], 1.0)
        self.assertEqual(post_info["mesh_count"], 1)
        self.assertEqual(post_info["primitive_count"], 1)
        self.assertEqual(post_info["parts"], parts)

    def test_extract_glb_textures_packs_oasis_pbr_channels_and_propagates_all_parts(self):
        import io
        from PIL import Image

        def _png_bytes(rgba: tuple[int, int, int, int]) -> bytes:
            im = Image.new("RGBA", (4, 4), rgba)
            b = io.BytesIO()
            im.save(b, format="PNG")
            return b.getvalue()

        diff_png = _png_bytes((220, 170, 60, 255))
        norm_png = _png_bytes((128, 128, 255, 255))
        # glTF MR: R=unused, G=roughness(90), B=metallic(255)
        mr_png = _png_bytes((0, 90, 255, 255))
        # glTF AO: R=occlusion(180)
        ao_png = _png_bytes((180, 180, 180, 255))

        pos = struct.pack("<9f", 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
        uv = struct.pack("<6f", 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
        chunks = [pos, uv, diff_png, norm_png, mr_png, ao_png]
        buf = bytearray()
        bvs: list[dict[str, int]] = []
        for ch in chunks:
            while len(buf) % 4 != 0:
                buf.append(0)
            bvs.append({"buffer": 0, "byteOffset": len(buf), "byteLength": len(ch)})
            buf.extend(ch)

        gltf = {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": len(buf)}],
            "bufferViews": bvs,
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC2"},
            ],
            "images": [
                {"bufferView": 2, "mimeType": "image/png"},
                {"bufferView": 3, "mimeType": "image/png"},
                {"bufferView": 4, "mimeType": "image/png"},
                {"bufferView": 5, "mimeType": "image/png"},
            ],
            "textures": [{"source": 0}, {"source": 1}, {"source": 2}, {"source": 3}],
            "materials": [
                {
                    "name": "gilded_frame",
                    "pbrMetallicRoughness": {
                        "baseColorTexture": {"index": 0},
                        "metallicRoughnessTexture": {"index": 2},
                    },
                    "normalTexture": {"index": 1},
                    "occlusionTexture": {"index": 3},
                }
            ],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "material": 0}]}],
        }
        glb = forge3d._pack_glb(gltf, bytes(buf))
        info = forge3d.inspect_glb_bytes(glb)
        self.assertTrue(info["has_uvs"])
        self.assertEqual(info["embedded_textures"], ["d", "n", "pbr"])

        maps = forge3d.extract_glb_textures(glb)
        self.assertEqual(set(maps.keys()), {"d", "n", "pbr"})
        with Image.open(io.BytesIO(maps["pbr"])) as pbr_im:
            self.assertEqual(pbr_im.getpixel((0, 0)), (162, 90, 180, 255))

        with tempfile.TemporaryDirectory() as tmp:
            active_plugin = Path(tmp) / "sanctuary.oesp"
            active_plugin.mkdir(parents=True)
            vpaths = forge3d.write_texture_maps_to_staging(active_plugin, "candle_menorah", maps)
            forge3d.apply_forged_assets_to_record(
                editor_id="sanctuary:item_candle_menorah",
                item_class="Clutter",
                primary_element="Au",
                mass_mg=1000000,
                dimensions_m=None,
                mesh_vpath=None,
                diffuse_vpath=vpaths["d"],
                normal_vpath=vpaths["n"],
                pbr_vpath=vpaths["pbr"],
                existing_records=[
                    {
                        "editor_id": "sanctuary:item_candle_menorah",
                        "record_type": "Item",
                        "defining_plugin": "sanctuary",
                        "data": {
                            "parts": {
                                "gilded_frame": {"material_mg": {"Au": 850000}},
                                "wax": {"material_mg": {"Bio": 85000}},
                            }
                        },
                    }
                ],
                ensure_staging_fn=lambda: active_plugin,
                next_local_id_fn=lambda _d: 0x3001,
                safe_stem_fn=lambda s: s.replace(":", "_"),
            )
            doc_txt = (active_plugin / "records" / "items" / "sanctuary_item_candle_menorah.yaml").read_text(encoding="utf-8")
            self.assertEqual(doc_txt.count("diffuse_map:"), 2)
            self.assertEqual(doc_txt.count("pbr_map:"), 2)

    def test_sanctuary_blender_presets_and_gui_launch(self):
        import importlib.util
        import types

        presets_dir = REPO_ROOT / "packages" / "oasis" / "blender" / "presets"
        kc_path = presets_dir / "Sanctuary_Native.py"
        theme_path = presets_dir / "Sanctuary.xml"
        self.assertTrue(kc_path.is_file())
        self.assertTrue(theme_path.is_file())

        kc_source = kc_path.read_text(encoding="utf-8")
        compile(kc_source, str(kc_path), "exec")

        fake_bpy = types.ModuleType("bpy")
        fake_bpy.app = types.SimpleNamespace(background=False, timers=mock.MagicMock())
        fake_bpy.types = types.SimpleNamespace(
            Panel=type("Panel", (), {}),
            Operator=type("Operator", (), {}),
            Scene=type("Scene", (), {}),
        )
        fake_bpy.props = mock.MagicMock()
        fake_bpy.ops = types.SimpleNamespace(
            script=types.SimpleNamespace(execute_preset=mock.MagicMock()),
            preferences=types.SimpleNamespace(keyconfig_activate=mock.MagicMock()),
            wm=types.SimpleNamespace(save_userpref=mock.MagicMock()),
        )
        fake_bpy.context = types.SimpleNamespace(
            preferences=types.SimpleNamespace(
                themes=[types.SimpleNamespace(filepath="")],
                keymap=types.SimpleNamespace(active_keyconfig="Blender"),
            ),
            window_manager=types.SimpleNamespace(
                keyconfigs=types.SimpleNamespace(active=types.SimpleNamespace(name="Blender"))
            ),
            scene=types.SimpleNamespace(sanctuary_repo_root=str(REPO_ROOT)),
        )
        fake_mathutils = types.ModuleType("mathutils")
        for attr in ("Euler", "Matrix", "Quaternion", "Vector"):
            setattr(fake_mathutils, attr, mock.MagicMock())
        fake_kdtree = types.ModuleType("mathutils.kdtree")
        fake_kdtree.KDTree = mock.MagicMock()
        fake_mathutils.kdtree = fake_kdtree

        with tempfile.TemporaryDirectory() as tmp:
            scripts_dir = Path(tmp) / "blender_scripts"
            stale_kc = scripts_dir / "presets" / "keyconfig" / "Skyrim_Native.py"
            stale_kc.parent.mkdir(parents=True, exist_ok=True)
            stale_kc.write_text("# stale", encoding="utf-8")
            fake_bpy.utils = types.SimpleNamespace(user_resource=lambda kind: str(scripts_dir))

            with mock.patch.dict(
                sys.modules,
                {"bpy": fake_bpy, "mathutils": fake_mathutils, "mathutils.kdtree": fake_kdtree},
            ):
                spec = importlib.util.spec_from_file_location("Sanctuary_Native", kc_path)
                kc_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(kc_mod)

                items = [
                    ("view3d.rotate", {"type": "MIDDLEMOUSE", "value": "PRESS"}, None),
                    ("view3d.move", {"type": "MIDDLEMOUSE", "value": "PRESS", "shift": True}, None),
                    ("view3d.zoom", {"type": "MIDDLEMOUSE", "value": "PRESS", "ctrl": True}, None),
                    ("view3d.dolly", {"type": "MIDDLEMOUSE", "value": "PRESS", "ctrl": True, "shift": True}, None),
                ]
                kc_mod._patch_keymaps([("3D View", "VIEW_3D", {"items": items})])

                move_events = [kmi for op, kmi, _ in items if op == "view3d.move"]
                rotate_events = [kmi for op, kmi, _ in items if op == "view3d.rotate"]
                self.assertIn({"type": "MIDDLEMOUSE", "value": "PRESS"}, move_events)
                self.assertIn({"type": "MIDDLEMOUSE", "value": "PRESS", "shift": True}, move_events)
                self.assertIn({"type": "RIGHTMOUSE", "value": "PRESS"}, rotate_events)

                blender_dir = str((REPO_ROOT / "packages" / "oasis" / "blender").resolve())
                sys.path.insert(0, blender_dir)
                try:
                    for mod_name in [k for k in list(sys.modules) if k == "sanctuary_oasis_tools" or k.startswith("sanctuary_oasis_tools.")]:
                        sys.modules.pop(mod_name, None)
                    import sanctuary_oasis_tools

                    sanctuary_oasis_tools.apply_sanctuary_ui_presets(REPO_ROOT)
                finally:
                    if blender_dir in sys.path:
                        sys.path.remove(blender_dir)
                    for mod_name in [k for k in list(sys.modules) if k == "sanctuary_oasis_tools" or k.startswith("sanctuary_oasis_tools.")]:
                        sys.modules.pop(mod_name, None)

            self.assertFalse(stale_kc.exists())
            installed_theme = scripts_dir / "presets" / "interface_theme" / "Sanctuary.xml"
            installed_kc = scripts_dir / "presets" / "keyconfig" / "Sanctuary_Native.py"
            self.assertTrue(installed_theme.is_file())
            self.assertTrue(installed_kc.is_file())
            fake_bpy.ops.script.execute_preset.assert_called_once_with(
                filepath=str(installed_theme),
                menu_idname="USERPREF_MT_interface_theme_presets",
            )
            fake_bpy.ops.preferences.keyconfig_activate.assert_called_once_with(
                filepath=str(installed_kc),
            )
            fake_bpy.ops.wm.save_userpref.assert_called_once()

            fake_repo = Path(tmp) / "repo"
            blend_path = fake_repo / "actor.blend"
            blend_path.parent.mkdir(parents=True, exist_ok=True)
            blend_path.write_bytes(b"BLENDER")
            with mock.patch.object(forge3d.subprocess, "Popen") as popen:
                popen.return_value.pid = 77
                pid = forge3d._launch_blender_gui(Path("blender"), blend_path, fake_repo, is_animation=False)
            self.assertEqual(pid, 77)
            gui_script = (fake_repo / "data" / "tmp" / "scratch" / "actor_gui.py").read_text(encoding="utf-8")
            compile(gui_script, "<actor_gui>", "exec")
            self.assertIn("apply_sanctuary_ui_presets", gui_script)
            self.assertIn("show_backface_culling = True", gui_script)
            self.assertNotIn("Skyrim_Native.py", gui_script)


if __name__ == "__main__":
    unittest.main()
