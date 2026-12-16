import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages"))


class OasisEngineAndBuilderCapabilitiesTests(unittest.TestCase):
    def test_synthetic_plugin_validates_and_compiles_via_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plug = root / "synth.oesm"
            (plug / "records" / "cells").mkdir(parents=True)
            (plug / "plugin.yaml").write_text(
                "schema_version: 1\nid: synth\nkind: master\nversion: 0.1.0\nauthor: Test\ndescription: Synthetic\n",
                encoding="utf-8",
            )
            (plug / "elements.yaml").write_text(
                "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
                encoding="utf-8",
            )
            (plug / "records" / "cells" / "synth_cell_room.yaml").write_text(
                "record_type: Cell\nlocal_id: 256\neditor_id: synth:cell_room\ndata:\n  display_name: Room\n  interior: true\n  ambient_temp_k: 293.15\n  bounds_m: [8.0, 4.0, 8.0]\n  placed_refs: []\n",
                encoding="utf-8",
            )
            lo = root / "loadorder.yaml"
            lo.write_text(
                "schema_version: 1\nactive_plugin: synth.oesm\nplugins:\n  - path: synth.oesm\n    enabled: true\n",
                encoding="utf-8",
            )
            opak = root / "world.opak"
            forge_pack = REPO_ROOT / "packages/oasis/engine/target/release/forge-pack"
            res = subprocess.run([str(forge_pack), "build", str(lo), "--out", str(opak)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            self.assertTrue(opak.is_file())


if __name__ == "__main__":
    unittest.main()
