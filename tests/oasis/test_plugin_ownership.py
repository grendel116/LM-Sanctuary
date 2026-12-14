import unittest
from pathlib import Path

import yaml

PLUGINS = Path(__file__).resolve().parents[2] / "packages" / "oasis" / "plugins"


class PluginOwnershipTests(unittest.TestCase):
    def test_record_and_mesh_ownership(self):
        cases = (
            ("core.oesm", "actors", "core:actor_visitor", None),
            ("sanctuary.oesp", "items", "core:item_short_sword", "meshes/weapons/sanctuary_short_sword.glb"),
            ("sanctuary.oesp", "items", "core:item_recurve_bow", "meshes/weapons/sanctuary_recurve_bow.glb"),
            ("sanctuary.oesp", "items", "core:item_aegis_shield", "meshes/weapons/sanctuary_aegis_shield.glb"),
            ("sanctuary.oesp", "actors", "sanctuary:actor_sebile", None),
            ("sanctuary.oesp", "cells", "sanctuary:cell_sanctuary_pool", None),
            ("sanctuary.oesp", "prefabs", "sanctuary:object_stone_chamber_floor", "meshes/forged/object_stone_chamber_floor_cf33d302.glb"),
            ("sanctuary.oesp", "objects", "sanctuary:object_lounge", "meshes/furniture/lounge.glb"),
            ("sanctuary.oesp", "items", "sanctuary:item_plush_cushion", "meshes/furniture/plush_cushion.glb"),
        )
        for plugin, folder, editor_id, mesh in cases:
            with self.subTest(editor_id=editor_id):
                root = PLUGINS / plugin
                record = root / "records" / folder / f"{editor_id.replace(':', '_')}.yaml"
                data = yaml.safe_load(record.read_text(encoding="utf-8"))
                self.assertEqual(data["editor_id"], editor_id)
                if mesh:
                    self.assertEqual(data["data"]["mesh_path"], mesh)
                    self.assertTrue((root / mesh).is_file())


if __name__ == "__main__":
    unittest.main()
