import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'packages'))

from sanctuary.adapters.history_adapters import OsHistoryAdapter  # noqa: E402
from sebile.artifacts import (  # noqa: E402
    activate_plan,
    extract_plan_steps,
    format_coding_state_block,
    has_active_plan,
    stage_plan,
)
from sanctuary.core.transmission import TransmissionController  # noqa: E402
import sebile.runner as runner_mod  # noqa: E402
from sebile.runner import OpenSourceRunner  # noqa: E402
from sebile import tools as coding_tools  # noqa: E402
import sanctuary.tools.tools as tools_mod  # noqa: E402


class _TestRunner(OpenSourceRunner):
    def __init__(self, tmp_dir: str):
        self._lock = threading.RLock()
        self._async_session_locks = {}
        self.sessions_history = {}
        self.sessions_program = {}
        self.sessions_inversion_state = {}
        self.sessions_memory_state = {}
        self.sessions_group_meta = {}
        self.generating_sessions = set()
        self._memory_pipeline_sessions = set()
        self.program_id = "sebile"
        self.tmp_dir = tmp_dir
        self._loaded_sessions = set()

    def _get_session_path(self, session_id: str, program_id: str = None) -> str:
        prog_dir = os.path.join(self.tmp_dir, "core", "programs", program_id or self.program_id)
        os.makedirs(os.path.join(prog_dir, "sessions"), exist_ok=True)
        card = os.path.join(prog_dir, f"{os.path.basename(prog_dir)}.json")
        if not os.path.exists(card):
            with open(card, "w", encoding="utf-8") as f:
                json.dump({"name": "Sebile"}, f)
        return os.path.join(prog_dir, "sessions", f"{session_id}.json")


class PlanPersistenceTests(unittest.TestCase):
    def setUp(self):
        self._orig_read = runner_mod.read_session_data
        self._orig_write = runner_mod.write_session_data

        def _plain_read(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)

        def _plain_write(path, data):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)

        runner_mod.read_session_data = _plain_read
        runner_mod.write_session_data = _plain_write

    def tearDown(self):
        runner_mod.read_session_data = self._orig_read
        runner_mod.write_session_data = self._orig_write

    def test_extract_plan_steps_skips_generic_headings_and_supports_numbered_fallback(self):
        md = (
            "# Implementation Plan\n"
            "## Goal\nFix DMs.\n"
            "## Task 4: Fix Suggestion Search Bug\nDetails...\n"
            "## Task 1 & 2: Badges and Conversation Opening\nDetails...\n"
            "## Verification\nRun tests.\n"
        )
        steps = extract_plan_steps(md)
        self.assertEqual(
            [s["title"] for s in steps],
            ["Task 4: Fix Suggestion Search Bug", "Task 1 & 2: Badges and Conversation Opening"],
        )

        numbered = extract_plan_steps("## Goal\nClean up.\n1. First step\n2. Second step\n")
        self.assertEqual([s["title"] for s in numbered], ["First step", "Second step"])

    def test_active_plan_survives_history_trimming(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = _TestRunner(tmp)
            sid = "s1"
            runner._loaded_sessions.add(sid)
            runner.sessions_program[sid] = "sebile"
            plan_md = (
                "## Task 4: Fix Suggestion Search Bug\nFix handle fields.\n"
                "## Task 1 & 2: Badges and Conversation Opening\nAdd unread badge.\n"
            )
            meta = runner._get_memory_meta(sid)
            stage_plan(meta, plan_md)
            activate_plan(meta, meta["coding_state"]["staged_plan_markdown"])

            filler = []
            for i in range(80):
                filler.append({"id": f"u_{i}", "role": "user", "text": f"Turn {i} " + ("x" * 900)})
                filler.append({"id": f"p_{i}", "role": "program", "text": f"Reply {i} " + ("y" * 900)})
            filler.append({"id": "u_last", "role": "user", "text": "continue"})
            runner.sessions_history[sid] = filler

            msgs = OsHistoryAdapter(runner, sid, None, None, None).get_openai_messages("System", "", cloud_gear=True)
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            self.assertIn("# ACTIVE IMPLEMENTATION PLAN", joined)
            self.assertIn("Task 4: Fix Suggestion Search Bug", joined)
            self.assertIn("Task 1 & 2: Badges and Conversation Opening", joined)

    def test_update_plan_step_persists_to_disk_and_clears_on_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = _TestRunner(tmp)
            sid = "s2"
            runner._loaded_sessions.add(sid)
            runner.sessions_program[sid] = "sebile"
            runner.sessions_history[sid] = [
                {"id": "first_mes_1", "role": "program", "text": "Ready."},
                {"id": "u_1", "role": "user", "text": "Proceed with the implementation plan above."},
            ]
            meta = runner._get_memory_meta(sid)
            activate_plan(meta, "## Step One\nDo A.\n## Step Two\nDo B.\n")

            r_tok = tools_mod.current_runner.set(runner)
            s_tok = tools_mod.current_session_id.set(sid)
            try:
                out1 = coding_tools.update_plan_step(1, "in_progress")
                self.assertIn("[~] Step One", out1)
                out2 = coding_tools.update_plan_step(1, "done", "Fixed handle lookup")
                self.assertIn("[x] Step One", out2)
                self.assertTrue(has_active_plan(meta))

                saved = json.loads(Path(runner._get_session_path(sid)).read_text(encoding="utf-8"))
                self.assertEqual(saved["memory_state"]["coding_state"]["steps"][0]["status"], "done")

                coding_tools.update_plan_step(2, "done", "Verified")
                self.assertFalse(has_active_plan(meta))
            finally:
                tools_mod.current_session_id.reset(s_tok)
                tools_mod.current_runner.reset(r_tok)

            msgs = OsHistoryAdapter(runner, sid, None, None, None).get_openai_messages("System", "", cloud_gear=True)
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            self.assertNotIn("# ACTIVE IMPLEMENTATION PLAN (Persisted Across Turns)", joined)
            self.assertEqual(format_coding_state_block({}), "")

    def test_transmission_shifts_active_plan_continue_to_coding(self):
        ctrl = TransmissionController(utterance="continue", has_active_plan=True)
        self.assertTrue(ctrl.coding_engaged)
        decision = ctrl.shift(
            iteration=1,
            estimated_tokens=500,
            local_budget=4096,
            has_vision_attachment=False,
            cloud_available=True,
        )
        self.assertEqual(decision.gear, "fast")
        self.assertEqual(decision.tool_band, "coding")
        self.assertEqual(decision.phase, "coding")
        self.assertFalse(decision.write_disengaged)

    def test_coding_notes_unified_with_plan_whiteboard_and_intent_chain(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            runner = _TestRunner(tmp)
            sid = "s_unified"
            runner._loaded_sessions.add(sid)
            runner.sessions_program[sid] = "sebile"
            runner.sessions_history[sid] = [
                {"id": "first_mes_1", "role": "program", "text": "Ready."},
                {"id": "u_1", "role": "user", "text": "Fix oasis headless-smoke"},
            ]
            meta = runner._get_memory_meta(sid)
            activate_plan(meta, "## Step Alpha\nFix oasis headless-smoke.\n## Step Beta\nVerify tests.\n")

            saved_notes = []

            def _fake_add_note(kps, content, program_id=None, session_id=None):
                item = {
                    "id": "n_1",
                    "session_id": session_id,
                    "keyphrases": [k.strip() for k in kps.split(",") if k.strip()],
                    "content": content,
                }
                saved_notes.append(item)
                return item

            ctx = coding_tools.ToolContext(
                workdir=Path(tmp),
                program_id="sebile",
                session_id=sid,
                coding_gated=True,
                allowed_tools=("*",),
            )
            r_tok = tools_mod.current_runner.set(runner)
            s_tok = tools_mod.current_session_id.set(sid)
            try:
                with (
                    mock.patch("sanctuary.tools.journals.add_coding_note", side_effect=_fake_add_note),
                    mock.patch("sanctuary.tools.journals.match_coding_notes", side_effect=lambda *a, **kw: list(saved_notes)),
                ):
                    # start_coding without explicit goal defaults intent to active /plan step 1
                    start_res = json.loads(coding_tools.execute_tool("start_coding", {}, ctx, allowed_tools=["*"]))
                    self.assertEqual(start_res["intent"], "Step 1: Step Alpha")
                    self.assertEqual(start_res["active_plan"]["current_step"], 1)
                    self.assertEqual(meta["coding_state"]["intent"], "Step 1: Step Alpha")
                    self.assertEqual(meta["intent_chain"]["current"], "Step 1: Step Alpha")

                    # add_coding_note stamps active plan step + intent and appends to coding_state.ledger
                    coding_tools.execute_tool(
                        "add_coding_note",
                        {"keyphrases": "oasis_engine", "content": "Subprocess bounds headless-smoke timeout"},
                        ctx,
                        allowed_tools=["*"],
                    )
                    self.assertEqual(len(saved_notes), 1)
                    self.assertTrue(any("plan_step_1" in k for k in saved_notes[0]["keyphrases"]))
                    self.assertTrue(any("Subprocess bounds headless-smoke timeout" in x for x in meta["coding_state"]["ledger"]))

                    # Advancing plan step updates active intent trail
                    coding_tools.update_plan_step(1, "done", "Isolated oasis_engine")
                    coding_tools.update_plan_step(2, "in_progress")
                    self.assertEqual(meta["intent_chain"]["current"], "Step 2: Step Beta")
                    self.assertIn("Step 1: Step Alpha", meta["intent_chain"]["history"])

                    # Whiteboard renders unified Plan + Active Intent + Coding Notes & Ledger without duplicate XML tag
                    msgs = OsHistoryAdapter(runner, sid, None, None, None).get_openai_messages(
                        "System",
                        "",
                        cloud_gear=True,
                        coding_mode=True,
                    )
                    joined = "\n".join(str(m.get("content") or "") for m in msgs)
                    self.assertIn("# CODING WHITEBOARD", joined)
                    self.assertIn("## Active Implementation Plan", joined)
                    self.assertIn("## Active Intent", joined)
                    self.assertIn("Step 2: Step Beta", joined)
                    self.assertIn("## Coding Whiteboard (Bounded Context)", joined)
                    self.assertIn("Subprocess bounds headless-smoke timeout", joined)
                    self.assertNotIn("<recalled_coding_notes>", joined)
            finally:
                tools_mod.current_session_id.reset(s_tok)
                tools_mod.current_runner.reset(r_tok)



    def test_conversational_plan_staging_and_natural_approval(self) -> None:
        from sebile.artifacts import activate_plan, has_active_plan, has_staged_plan, stage_plan
        from sebile.runner import _is_conversational_plan_approval

        self.assertTrue(_is_conversational_plan_approval("Let's go, babe."))
        self.assertTrue(_is_conversational_plan_approval("Alright, knock it out."))
        self.assertTrue(_is_conversational_plan_approval("go ahead"))
        self.assertTrue(_is_conversational_plan_approval("Looks good, do it!"))
        self.assertTrue(_is_conversational_plan_approval("proceed"))
        self.assertFalse(_is_conversational_plan_approval("/plan audit assets"))
        self.assertFalse(_is_conversational_plan_approval("should we go ahead?"))

        meta: dict = {}
        self.assertFalse(has_staged_plan(meta))
        stage_plan(meta, "Findings look solid.\n1. Audit sanctuary.oesp assets\n2. Validate loadorder.yaml")
        self.assertTrue(has_staged_plan(meta))
        activate_plan(meta, meta["coding_state"]["staged_plan_markdown"])
        self.assertTrue(has_active_plan(meta))
        self.assertEqual(len(meta["coding_state"]["steps"]), 2)



    def test_surgical_write_file_guard_and_traceback_slice_injection(self) -> None:
        import tempfile
        from sebile.tools import run_command, write_file

        with tempfile.TemporaryDirectory() as tmp:
            big = "\n".join(f"line_{i} = {i}" for i in range(1, 121)) + "\n"
            res = write_file("big_module.py", big, workdir=tmp)
            self.assertIn("120 lines", res)

            # Overwriting an existing >100-line file must raise ValueError pointing to apply_patch
            with self.assertRaises(ValueError) as ctx:
                write_file("big_module.py", "rewritten = True\n", workdir=tmp)
            self.assertIn("apply_patch", str(ctx.exception))

            # Failing command with Python traceback auto-injects source slice around failure
            write_file("boom.py", "x = 1\ny = 0\nz = x / y\n", workdir=tmp)
            out = run_command("python3 boom.py", workdir=tmp)
            self.assertIn("[Auto-injected source around failure: boom.py:3]", out)
            self.assertIn(">>> 3: z = x / y", out)

    def test_clear_coding_whiteboard_summary(self):
        from sanctuary.tools import journals as journals_mod
        import sanctuary.tools.journals as journals_module
        from shell.archive import vault_store

        fake_vault = {}

        with mock.patch.object(
            vault_store, "get_entry", side_effect=lambda key, **kw: fake_vault.get(key)
        ), mock.patch.object(
            vault_store, "delete_entry", side_effect=lambda key, **kw: fake_vault.pop(key, None)
        ), mock.patch.object(
            vault_store, "require_unlocked", side_effect=lambda: None
        ), mock.patch.object(
            journals_module, "vault_store", vault_store
        ):
            # Seed a wb_summary entry for the known program/session.
            fake_vault["wb_summary_sebile_sess-1"] = {"text": "stale summary"}

            self.assertTrue(journals_mod.clear_coding_whiteboard_summary("sebile", "sess-1"))
            self.assertNotIn("wb_summary_sebile_sess-1", fake_vault)

            # Second call with no entry present must return False.
            self.assertFalse(journals_mod.clear_coding_whiteboard_summary("sebile", "sess-1"))

if __name__ == "__main__":
    unittest.main()
