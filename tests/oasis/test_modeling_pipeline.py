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
from oasis.routes.oasis import oasis_bp
from sanctuary.adapters import vram_orchestrator
from sanctuary.core import openhands_harness


def _make_minimal_glb(*, omit_byte_offset: bool = False) -> bytes:
    """Build a minimal valid glTF 2.0 binary with 3 vertices (1 triangle)."""
    positions = struct.pack(
        "<9f",
        0.0, 0.0, 0.0,
        4.0, 0.0, 0.0,
        0.0, 3.0, 5.0,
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
                "min": [0.0, 0.0, 0.0],
                "max": [4.0, 3.0, 5.0],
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
    def test_vram_orchestrator_3d_handoff(self):
        vram_orchestrator._current_mode = "LLM"
        with (
            mock.patch("sanctuary.runners.local_server._proc", None),
            mock.patch("sanctuary.runners.local_server.check_local_server_status", return_value=True),
            mock.patch("sanctuary.runners.local_server.stop_local_server", return_value=(True, "stopped")) as stop_llm,
            mock.patch("sanctuary.core.engine_diffusion.unload_diffusion_models") as unload_diff,
        ):
            self.assertTrue(vram_orchestrator.start_3d())
            stop_llm.assert_called_once()
            unload_diff.assert_called_once()
            self.assertEqual(vram_orchestrator.get_current_mode(), "3D")

        with (
            mock.patch.object(vram_orchestrator, "_stop_trellis_if_active") as stop_3d,
            mock.patch("sanctuary.core.engine_diffusion.unload_diffusion_models"),
            mock.patch("sanctuary.runners.local_server.ensure_server_online", return_value=True),
        ):
            self.assertTrue(vram_orchestrator.start_llm("test-model"))
            stop_3d.assert_called_once()
            self.assertEqual(vram_orchestrator.get_current_mode(), "LLM")
        vram_orchestrator._current_mode = None

    def test_modeling_bridge_probes_and_filters_reachable_mcp(self):
        with mock.patch.object(modeling_bridge, "_tcp_reachable", side_effect=lambda h, p, timeout_s=0.15: p == 9191):
            mcp = modeling_bridge.get_active_mcp_servers()
            self.assertEqual(mcp, {"blender_mcp": {"url": "http://127.0.0.1:9191/mcp"}})
            status = modeling_bridge.probe_modeling_services()
            self.assertTrue(status["ok"])
            self.assertTrue(status["services"]["blender_mcp"]["reachable"])
            self.assertFalse(status["services"]["newera_3d"]["reachable"])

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
            staging = Path(tmp) / "staging.oesl"
            staging.mkdir(parents=True)
            counter = iter(range(0x1000, 0x1010))

            res = forge3d.import_cell_glb(
                cell_editor_id="staging:cell_study",
                display_name="Stone Study",
                interior=True,
                glb_bytes=raw,
                existing_records=[],
                ensure_staging_fn=lambda: staging,
                next_local_id_fn=lambda _d: next(counter),
                safe_stem_fn=lambda s: s.replace(":", "_"),
            )
            self.assertEqual(res["cell_editor_id"], "staging:cell_study")
            self.assertEqual(res["shell_editor_id"], "staging:arch_cell_study")
            self.assertTrue((staging / res["mesh_vpath"]).is_file())
            self.assertTrue((staging / "records" / "cells" / "staging_cell_study.yaml").is_file())
            self.assertTrue((staging / "records" / "objects" / "staging_arch_cell_study.yaml").is_file())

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
            staging = Path(tmp) / "staging.oesl"
            staging.mkdir(parents=True)
            counter = iter(range(0x2000, 0x2010))
            with (
                mock.patch("oasis.routes.oasis._read_opak_payload", return_value={"records": []}),
                mock.patch("oasis.routes.oasis._ensure_staging_plugin", return_value=staging),
                mock.patch("oasis.routes.oasis._next_staging_local_id", side_effect=lambda _d: next(counter)),
                mock.patch("oasis.routes.oasis._run_staging_tx", side_effect=lambda fn: fn()),
                mock.patch("oasis.routes.oasis.build_ck_catalog", return_value={"records": []}),
            ):
                resp = client.post(
                    "/api/oasis/ck/forge3d/import_cell_glb",
                    json={
                        "cell_editor_id": "staging:cell_garden",
                        "display_name": "Outdoor Garden",
                        "interior": False,
                        "glb_base64": b64,
                    },
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertTrue(body["ok"])
                self.assertFalse(body["interior"])

    def test_openhands_harness_resolves_mcp_safely(self):
        with mock.patch("oasis.modeling_bridge.get_active_mcp_servers", return_value={"newera_3d": {"url": "http://127.0.0.1:7878/mcp"}}):
            self.assertEqual(
                openhands_harness._resolve_oasis_mcp_config(),
                {"newera_3d": {"url": "http://127.0.0.1:7878/mcp"}},
            )
        with mock.patch("oasis.modeling_bridge.get_active_mcp_servers", side_effect=RuntimeError("boom")):
            self.assertEqual(openhands_harness._resolve_oasis_mcp_config(), {})


if __name__ == "__main__":
    unittest.main()
