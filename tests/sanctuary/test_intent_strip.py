import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("AUTO_START_LOCAL_LLM", "false")
os.environ.setdefault("SANCTUARY_SKIP_PREWARM", "true")

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from sanctuary.core import openhands_harness as harness  # noqa: E402


class IntentMarkerStripTests(unittest.TestCase):
    """The final response Davy reads must not carry intent bookkeeping lines."""

    def test_strips_start_and_complete_marker_lines(self):
        raw = (
            "Intent A: Wire the live intent label.\n"
            "*fixes the harness file*\n"
            "Intent complete: Wire the live intent label.\n"
            "All 50 gearing tests pass."
        )
        cleaned = harness._strip_intent_lines(raw)
        self.assertNotIn("Intent A:", cleaned)
        self.assertNotIn("Intent complete:", cleaned)
        self.assertNotIn("Wire the live intent label", cleaned)
        self.assertIn("*fixes the harness file*", cleaned)
        self.assertIn("All 50 gearing tests pass.", cleaned)

    def test_strips_markers_case_insensitive(self):
        raw = "INTENT B: ship the fix.\nIntents Complete: ship the fix.\nDone."
        self.assertEqual(harness._strip_intent_lines(raw), "Done.")

    def test_keeps_plain_prose_about_intent(self):
        raw = "My intent was to fix the bug.\nIntent matters more than polish."
        self.assertEqual(harness._strip_intent_lines(raw), raw)

    def test_all_marker_text_falls_back_to_original(self):
        only = "Intent A: only bookkeeping here."
        self.assertEqual(harness._strip_intent_lines(only), only)

    def test_empty_text_passthrough(self):
        self.assertEqual(harness._strip_intent_lines(""), "")


if __name__ == "__main__":
    unittest.main()
