"""End-to-end test: write_activator_script_override emits modern Item records.

Exercises the real production writer (oasis_io.write_activator_script_override)
against the real sanctuary plugin tree and verifies the result with the real
forge-pack build — the same compiler the save pipeline uses. No mocks.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]

spec = importlib.util.spec_from_file_location(
    "oasis_io",
    REPO / "packages" / "oasis" / "blender" / "sanctuary_oasis_tools" / "oasis_io.py",
)
oasis_io = importlib.util.module_from_spec(spec)
sys.modules["oasis_io"] = oasis_io
spec.loader.exec_module(oasis_io)


import unittest


class TestActivatorScriptOverride(unittest.TestCase):
    def test_activator_script_override_writes_modern_item_record(self):
        import tempfile

        target = "core:item_short_sword"
        script = "sanctuary:equip_weapon"
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "test_mod.oesl"
            out = oasis_io.write_activator_script_override(
                REPO, target, script, [0.03, 0.0113, 0.0], [90.00001, 0.0039, -0.0039], plugin_dir=plugin_dir
            )
            assert out.parent.name == "items"
            assert out.is_file()

            rec = yaml.safe_load(out.read_text(encoding="utf-8"))
            assert rec["record_type"] == "Item"
            assert rec["override"] == target
            script_params = next(s for s in rec["data"]["scripts"] if s["id"] == script)["params"]
            assert script_params["attach_offset"] == [0.03, 0.0113, 0.0]
            assert script_params["grip_euler_deg"] == [90.0, 0.0, 0.0]

        forge_exe = REPO / "packages" / "oasis" / "engine" / "target" / "release" / (
            "forge-pack.exe" if os.name == "nt" else "forge-pack"
        )
        res = subprocess.run(
            [
                str(forge_exe),
                "build",
                str(REPO / "packages" / "oasis" / "plugins" / "loadorder.yaml"),
                "--out",
                str(REPO / "data" / "oasis" / "world.opak"),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert res.returncode == 0, res.stdout + res.stderr