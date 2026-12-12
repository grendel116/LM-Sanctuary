import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("AUTO_START_LOCAL_LLM", "false")
os.environ.setdefault("SANCTUARY_SKIP_PREWARM", "true")

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from sebile import tools as sebile_tools  # noqa: E402


class RunCommandShellTests(unittest.TestCase):
    def test_resolve_shell_honors_override_and_falls_back_cleanly(self):
        kind, argv, _ = sebile_tools.resolve_shell()
        self.assertIn(kind, ("bash", "sh", "powershell"))
        self.assertTrue(argv)

        with patch.dict(os.environ, {"SANCTUARY_SHELL": argv[0]}):
            with patch.object(sebile_tools, "_CACHED_SHELL", None):
                resolved_kind, resolved_argv, _ = sebile_tools.resolve_shell()
                self.assertIn(resolved_kind, ("bash", "sh", "powershell"))
                self.assertTrue(resolved_argv)
        with patch.dict(os.environ, {"SANCTUARY_SHELL": "/nonexistent/path/to/shell"}):
            with patch.object(sebile_tools, "_CACHED_SHELL", None):
                fb_kind, fb_argv, _ = sebile_tools.resolve_shell()
                self.assertIn(fb_kind, ("bash", "sh", "powershell"))
                self.assertTrue(fb_argv)

    def test_run_command_executes_inside_workdir_and_subdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir(parents=True, exist_ok=True)
            out1 = sebile_tools.run_command(
                'python -c "print(\'line1\'); print(\'target_hit\')"',
                workdir=root,
            )
            self.assertIn("[exit=0]", out1)
            self.assertIn("target_hit", out1)

            out2 = sebile_tools.run_command(
                'python -c "import pathlib; print(pathlib.Path.cwd().name)"',
                workdir=root,
                cwd="sub",
            )
            self.assertIn("[exit=0]", out2)
            self.assertIn("sub", out2)

    def test_timeout_kills_sleeping_command_promptly(self):
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.monotonic()
            out = sebile_tools.run_command(
                'python -c "import time; time.sleep(30)"',
                workdir=tmp,
                timeout=1.5,
            )
            elapsed = time.monotonic() - t0
            self.assertIn("[timeout after", out)
            self.assertLess(elapsed, 12.0)

    @unittest.skipUnless(
        os.name == "nt" and os.path.isfile(os.path.join(str(REPO_ROOT), ".venv", "Scripts", "python.exe")),
        "Windows .venv python not present",
    )
    def test_workspace_python_uses_forward_slashes(self):
        self.assertEqual(sebile_tools.workspace_python(str(REPO_ROOT)), ".venv/Scripts/python.exe")


if __name__ == "__main__":
    unittest.main()
