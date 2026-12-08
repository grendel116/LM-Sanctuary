"""Unit and integration tests for Honey (Green-PT/honey-for-devs) in LM-Sanctuary's coding harness."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["AUTO_START_LOCAL_LLM"] = "false"
os.environ["SANCTUARY_SKIP_PREWARM"] = "true"
os.environ["OPENHANDS_SUPPRESS_BANNER"] = "1"
os.environ["OH_TELEMETRY_CONSENT"] = "false"

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from openhands.tools.terminal.definition import TerminalAction
from sanctuary.core import honey, openhands_harness


class HoneyHarnessTests(unittest.TestCase):
    def test_zero_regex_invariant(self) -> None:
        self.assertNotIn("re", honey.__dict__)
        self.assertNotIn("re", openhands_harness.__dict__)

    def test_mode_resolution_precedence(self) -> None:
        with mock.patch.dict(os.environ, {"SANCTUARY_HONEY_MODE": "lite"}, clear=False):
            self.assertEqual(honey.resolve_honey_mode("fix bug", settings={}), "lite")
            self.assertEqual(
                honey.resolve_honey_mode("fix bug", settings={"honey_mode": "ultra"}),
                "ultra",
            )
            self.assertEqual(
                honey.resolve_honey_mode("honey off — explain everything", settings={"honey_mode": "ultra"}),
                "off",
            )
            self.assertEqual(
                honey.resolve_honey_mode("Please /honey lite explain the architecture", settings={"honey_mode": "full"}),
                "lite",
            )
        with mock.patch.dict(os.environ, {"SANCTUARY_HONEY_MODE": ""}, clear=False):
            self.assertEqual(honey.resolve_honey_mode("fix bug", settings={"honey_mode": "bogus"}), "full")

    def test_build_honey_prompt_modes(self) -> None:
        self.assertEqual(honey.build_honey_prompt("off"), "")
        for mode in ("lite", "full", "ultra"):
            prompt = honey.build_honey_prompt(mode)
            self.assertIn(f"Mode `{mode}`", prompt)
            self.assertIn("Lever 1", prompt)
            self.assertIn("Lever 3", prompt)
            self.assertIn("Never cut", prompt)

    def test_build_repo_map_and_opt_out(self) -> None:
        honey._REPO_MAP_CACHE.clear()
        with mock.patch.dict(os.environ, {"HONEY_MAP": "1", "SANCTUARY_HONEY_MAP": "1"}, clear=False):
            rmap = honey.build_repo_map(str(REPO_ROOT), mode="full")
        self.assertIn("Repo map (reuse before writing):", rmap)
        self.assertIn("packages/", rmap)
        self.assertIn("Shared code:", rmap)

        self.assertEqual(honey.build_repo_map(str(REPO_ROOT), mode="off"), "")
        with mock.patch.dict(os.environ, {"HONEY_MAP": "0"}, clear=False):
            self.assertEqual(honey.build_repo_map(str(REPO_ROOT), mode="full"), "")

    def test_log_compression_ansi_and_volatile_repeats(self) -> None:
        lines = [
            f"\x1b[32m2026-12-04T12:00:{i:02d}.123Z\x1b[0m worker 0x{0x1000 + i:x} "
            f"req 12345678-1234-1234-1234-{i:012x} retrying at 12:00:{i:02d}"
            for i in range(30)
        ]
        lines.extend([
            "Traceback (most recent call last):",
            '  File "app.py", line 10, in main',
            '  File "db.py", line 42, in connect',
            "ConnectionError: refused",
        ])
        raw = "\n".join(lines)

        untouched, saved_off, dropped_off = honey.compress_terminal_output(raw, mode="off")
        self.assertEqual(untouched, raw)
        self.assertEqual((saved_off, dropped_off), (0, 0))

        lite_view, saved_lite, dropped_lite = honey.compress_terminal_output(raw, mode="lite")
        self.assertNotIn("\x1b[", lite_view)
        self.assertGreater(saved_lite, 0)
        self.assertEqual(dropped_lite, 0)

        full_view, saved_full, dropped_full = honey.compress_terminal_output(raw, mode="full")
        self.assertNotIn("\x1b[", full_view)
        self.assertEqual(dropped_full, 29)
        self.assertGreater(saved_full, saved_lite)
        self.assertIn("⟨×30⟩", full_view)
        self.assertIn("Traceback (most recent call last):", full_view)
        self.assertIn("ConnectionError: refused", full_view)

        expanded = honey.expand_compressed_output(full_view)
        self.assertEqual(len(expanded.splitlines()), 34)

    def test_terminal_observation_applies_honey_at_llm_boundary(self) -> None:
        executor = openhands_harness.GitBashTerminalExecutor(working_dir=str(REPO_ROOT))
        py_cmd = (
            f'"{openhands_harness.workspace_python(str(REPO_ROOT))}" -c '
            '"for i in range(80): print(f\'\\x1b[33m12:00:{i:02d} ok item\\x1b[0m\')"'
        )
        tok = honey.set_active_honey_mode("full")
        try:
            obs = executor(TerminalAction(command=py_cmd))
            from openhands.sdk.event import ObservationEvent

            event = ObservationEvent(
                id="event-honey-terminal",
                observation=obs,
                action_id="action-honey-terminal",
                tool_name="terminal",
                tool_call_id="call-honey-terminal",
            )
            message = openhands_harness._compact_observation_event(event).to_llm_message()
        finally:
            honey.reset_active_honey_mode(tok)
        self.assertFalse(obs.is_error)
        inline = "".join(item.text for item in message.content if hasattr(item, "text"))
        self.assertIn("⟨×80⟩", inline)
        self.assertNotIn("\x1b[", inline)
        self.assertIn("event-honey-terminal", inline)

    def test_builtin_subagents_have_lever3_contracts(self) -> None:
        by_name = {spec["name"]: spec["system_prompt"] for spec in openhands_harness._SANCTUARY_BUILTIN_SUBAGENTS}
        for name in ("researcher", "implementer", "verifier"):
            self.assertIn(name, by_name)
            self.assertIn("JSON", by_name[name])
            self.assertIn('"n":', by_name[name])

    def test_run_coding_turn_injects_honey_and_resets_contextvar(self) -> None:
        captured_contexts: list[str] = []
        captured_personas: list[str | None] = []

        class _FakeConversation:
            def __init__(self, **kwargs):
                captured_contexts.append(kwargs["agent"].agent_context.system_message_suffix or "")
                self.state = SimpleNamespace(
                    execution_status=openhands_harness.ConversationExecutionStatus.FINISHED,
                    events=[],
                    walk_back=lambda: [],
                )

            def set_confirmation_policy(self, _policy):
                pass

            def send_message(self, _msg):
                pass

            def run(self):
                pass

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmpdir:
            ps = Path(tmpdir) / "project_settings.json"
            ps.write_text(json.dumps({"routing_policy": "auto", "honey_mode": "full"}), encoding="utf-8")

            fake_cfg = {
                "is_local": False,
                "api_key": "test-key",
                "base_url": "https://api.greenpt.ai/v1",
                "raw_model": "glm-5.3",
                "litellm_model": "openai/glm-5.3",
                "fast_litellm_model": "openai/glm-5.3-flash",
                "security_preset": "auto",
            }
            fake_llm = SimpleNamespace(model="openai/glm-5.3")

            with (
                mock.patch.object(openhands_harness, "resolve_v1_config", return_value=fake_cfg),
                mock.patch.object(openhands_harness, "build_openhands_llms", return_value=(fake_llm, fake_llm, fake_llm)),
                mock.patch.object(openhands_harness, "register_sanctuary_openhands_tools"),
                mock.patch.object(openhands_harness, "register_sanctuary_subagents"),
                mock.patch.object(
                    openhands_harness,
                    "Agent",
                    side_effect=lambda **kw: (
                        captured_personas.append(kw.get("persona")) or SimpleNamespace(**kw)
                    ),
                ),
                mock.patch.object(
                    openhands_harness.program_config,
                    "compile_coding_voice_instructions",
                    return_value="# NATIVE PROGRAM PERSONA",
                ),
                mock.patch.object(openhands_harness, "_build_compaction_pipeline", return_value=None),
                mock.patch.object(openhands_harness, "Conversation", _FakeConversation),
                mock.patch.object(openhands_harness, "get_agent_final_response", return_value="done"),
            ):
                txt, _ = openhands_harness.run_coding_turn(
                    "Fix the parser",
                    path=str(REPO_ROOT),
                    settings_path=str(ps),
                    is_plan_turn=True,
                )
                self.assertEqual(txt, "done")
                self.assertTrue(captured_personas[-1].startswith("# NATIVE PROGRAM PERSONA"))
                self.assertIn("HONEY DISCIPLINE", captured_contexts[-1])
                self.assertIn("Repo map (reuse before writing):", captured_contexts[-1])

                txt_off, _ = openhands_harness.run_coding_turn(
                    "honey off — Fix the parser",
                    path=str(REPO_ROOT),
                    settings_path=str(ps),
                    is_plan_turn=True,
                )
                self.assertEqual(txt_off, "done")
                self.assertNotIn("HONEY DISCIPLINE", captured_contexts[-1])
                self.assertNotIn("Repo map (reuse before writing):", captured_contexts[-1])
                self.assertEqual(honey.get_active_honey_mode(), honey.DEFAULT_HONEY_MODE)

    def test_coding_turn_rejects_unverified_plain_text(self) -> None:
        from openhands.sdk import LLM

        sent_messages: list[str] = []

        class _FakeConversation:
            def __init__(self, **_kwargs):
                self.state = SimpleNamespace(
                    execution_status=openhands_harness.ConversationExecutionStatus.FINISHED,
                    events=[],
                    walk_back=lambda: [],
                )

            def set_confirmation_policy(self, _policy):
                pass

            def send_message(self, message):
                sent_messages.append(message)
                self.state.execution_status = (
                    openhands_harness.ConversationExecutionStatus.FINISHED
                )

            def run(self):
                pass

            def close(self):
                pass

        fake_cfg = {
            "is_local": True,
            "api_key": "local",
            "base_url": "http://127.0.0.1:1234/v1",
            "raw_model": "local-llm",
            "litellm_model": "openai/local-llm",
            "fast_litellm_model": "",
            "security_preset": "auto",
            "routing_policy": "local_only",
        }
        fake_llm = LLM(
            model="openai/local-llm",
            api_key="local",
            base_url="http://127.0.0.1:1234/v1",
            native_tool_calling=False,
            stream=False,
            max_input_tokens=16384,
        )
        with (
            mock.patch.object(openhands_harness, "resolve_v1_config", return_value=fake_cfg),
            mock.patch.object(
                openhands_harness,
                "build_openhands_llms",
                return_value=(fake_llm, fake_llm, fake_llm),
            ),
            mock.patch.object(
                openhands_harness.program_config,
                "compile_coding_voice_instructions",
                return_value="# PERSONA",
            ),
            mock.patch.object(openhands_harness, "register_sanctuary_openhands_tools"),
            mock.patch.object(openhands_harness, "register_sanctuary_subagents"),
            mock.patch.object(openhands_harness, "Agent", side_effect=lambda **kw: SimpleNamespace(**kw)),
            mock.patch.object(openhands_harness, "Conversation", _FakeConversation),
            mock.patch.object(openhands_harness, "_write_trajectory_log"),
            mock.patch.object(
                openhands_harness,
                "get_agent_final_response",
                return_value="I ran git status and committed everything.",
            ),
            mock.patch.object(
                __import__(
                    "sanctuary.adapters.vram_orchestrator",
                    fromlist=["vram_orchestrator"],
                ),
                "start_llm",
                return_value=True,
            ),
        ):
            text, pairs = openhands_harness.run_coding_turn(
                "Commit the AGENTS.md change",
                path=str(REPO_ROOT),
                gear="local",
                settings_path=str(REPO_ROOT / "packages/sanctuary/variables/project_settings.json"),
            )
        self.assertEqual(pairs, [])
        self.assertIn("produced no tool calls", text)
        self.assertEqual(sum("No workspace tool" in msg for msg in sent_messages), 2)


if __name__ == "__main__":
    unittest.main()
