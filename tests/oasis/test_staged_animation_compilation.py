import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages"))

from oasis.routes.oasis import compile_plugin_animations


class PluginAnimationCompilationTests(unittest.TestCase):
    def test_only_newer_or_missing_animation_overrides_are_compiled(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plugin_dir = Path(temp_dir)
            animations = plugin_dir / "animations"
            records = plugin_dir / "records" / "animations"
            animations.mkdir()
            records.mkdir(parents=True)
            for name in ("older", "equal", "newer", "missing"):
                (animations / f"{name}.blend").touch()
            for name in ("older", "equal", "newer"):
                (records / f"{name}.yaml").touch()
            os.utime(animations / "older.blend", (100, 100))
            os.utime(records / "older.yaml", (200, 200))
            os.utime(animations / "newer.blend", (200, 200))
            os.utime(records / "newer.yaml", (100, 100))
            os.utime(animations / "equal.blend", (100, 100))
            os.utime(records / "equal.yaml", (100, 100))

            with patch("oasis.forge3d.compile_animation_blend_to_yaml") as compile_blend:
                compiled = compile_plugin_animations(plugin_dir)

            self.assertEqual(compiled, ["missing.blend", "newer.blend"])
            self.assertEqual(compile_blend.call_count, 2)


if __name__ == "__main__":
    unittest.main()
