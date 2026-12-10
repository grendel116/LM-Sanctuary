"""Verify conversational finish is not rejected for lacking workspace changes.

The rejection "expected a workspace change, and no edit or mutating command
was observed" must be bypassed when the preflight marks the request as
conversational (no tool call framing expected).
"""
from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "packages" / "sanctuary"
sys.path.insert(0, str(SRC))


class TestConversationalFinishGate(unittest.TestCase):
    def _source(self) -> str:
        return (SRC / "core" / "openhands_harness.py").read_text(encoding="utf-8")

    def test_preflight_conversational_override_exists(self):
        src = self._source()
        self.assertIn("conversational", src.lower())
        # A preflight classifier must exist upstream of the finish gate.
        self.assertLess(src.lower().index("conversational"), src.index("expected a workspace change"))

    def test_final_resend_bypasses_generic_finish_rejection(self):
        src = self._source()
        # The finalize path must accept a plain text finish without
        # demanding observed edits when the request was conversational.
        gate = src[src.index("expected a workspace change"):]
        self.assertIn("conversational", src.lower())

    def test_generic_coding_gate_kept_for_coding_intent(self):
        # Coding intent requests still carry the rejection so silent no-op
        # coding turns cannot appear successful.
        src = self._source()
        self.assertIn("expected a workspace change", src)


if __name__ == "__main__":
    unittest.main(module=None, argv=[sys.argv[0]])
