import subprocess
import sys
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'packages'))

from shell.utils import lifecycle  # noqa: E402


class LifecycleKillTreeTests(unittest.TestCase):
    def test_kill_process_tree_terminates_sleeping_child(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **lifecycle.group_popen_kwargs(),
        )
        try:
            self.assertIsNone(proc.poll())
            lifecycle.kill_process_tree(proc, grace=1.0)
            deadline = time.monotonic() + 5.0
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()

    def test_terminate_processes_on_port_and_shutdown_no_cold_import(self):
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                f"import socket, time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('127.0.0.1', {port})); s.listen(1); time.sleep(30)",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **lifecycle.group_popen_kwargs(),
        )
        try:
            # Wait until socket is actually listening
            listening = False
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        listening = True
                        break
                except OSError:
                    time.sleep(0.05)
            self.assertTrue(listening, f"Test TCP listener never bound port {port}")

            stopped = lifecycle.terminate_processes_on_port(port, grace=1.5)
            self.assertGreaterEqual(stopped, 1)

            wait_deadline = time.monotonic() + 5.0
            while proc.poll() is None and time.monotonic() < wait_deadline:
                time.sleep(0.05)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()

        # Verify shutdown does not cold-import sebile.scheduler / sebile.runner / sebile.worktrees
        for mod_name in ("sebile.scheduler", "sebile.runner", "sebile.worktrees"):
            sys.modules.pop(mod_name, None)
        orig_done = lifecycle._shutdown_done
        lifecycle._shutdown_done = False
        try:
            lifecycle.shutdown()
            for mod_name in ("sebile.scheduler", "sebile.runner", "sebile.worktrees"):
                self.assertNotIn(mod_name, sys.modules)
        finally:
            lifecycle._shutdown_done = orig_done


if __name__ == "__main__":
    unittest.main()
