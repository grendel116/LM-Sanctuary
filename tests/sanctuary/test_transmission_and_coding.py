"""Verification suite for TransmissionController gear-shifting, cloud tool history, and in-process OpenHands coding."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ["AUTO_START_LOCAL_LLM"] = "false"
os.environ["SANCTUARY_SKIP_PREWARM"] = "true"
os.environ["OPENHANDS_SUPPRESS_BANNER"] = "1"
os.environ["OH_TELEMETRY_CONSENT"] = "false"
os.environ.pop("AUTH_USER", None)
os.environ.pop("AUTH_PASS", None)

import dotenv

dotenv.load_dotenv = lambda *a, **kw: False

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'packages'))

from sanctuary.adapters.history_adapters import OsHistoryAdapter
from sanctuary.core import openhands_harness, v1_client
from sanctuary.core.transmission import TransmissionController, has_explicit_local_path
from sanctuary.runners.runner import BaseProgramRunner, _has_prior_coding_turn, _has_prior_turn_tool_error
from sanctuary.tools import tools as tools_mod
from sanctuary.utils import utils as utils_mod


class TestTransmissionAndCloudHistory(unittest.TestCase):
    def test_deep_plan_invariant_under_eco_flash(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="trans_cfg_"))
        try:
            ps = tmp / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-test",
                    "greenpt_base_url": "https://api.greenpt.ai/v1",
                    "routing_policy": "eco_flash",
                    "openhands_model": "glm-5.3",
                }),
                encoding="utf-8",
            )
            with mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)):
                self.assertEqual(v1_client.resolve_v1_tier_model("fast"), "glm-5.3-flash")
                self.assertEqual(v1_client.resolve_v1_tier_model("plan"), "glm-5.3")
                self.assertEqual(v1_client.resolve_v1_tier_model("deep_plan"), "glm-5.3")
                self.assertEqual(v1_client.resolve_v1_tier_model("deep_recovery"), "glm-5.3")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_gear_shifts_route_coding_to_openhands_and_casual_to_park(self) -> None:
        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"casual": 0.8, "coding_intent": 0.1}):
            casual_ctrl = TransmissionController(utterance="hey, how are you tonight?", routing_policy="eco_flash")
            d_park = casual_ctrl.shift(
                iteration=1, estimated_tokens=400, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual(d_park.gear, "local")
            self.assertEqual(d_park.tool_band, "none")

            d_load = casual_ctrl.shift(
                iteration=1, estimated_tokens=3200, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual(d_load.gear, "deep")
            self.assertEqual(d_load.tool_band, "none")

        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.85, "casual": 0.1}):
            ctrl = TransmissionController(utterance="Fix the bug in app.js", routing_policy="eco_flash")
            d_code = ctrl.shift(iteration=1, estimated_tokens=1000, local_budget=4096, has_vision_attachment=False, cloud_available=True)
            self.assertEqual(d_code.gear, "deep")
            self.assertEqual(d_code.reason, "eco_flash_diagnose")
            self.assertEqual(d_code.tool_band, "coding")
            self.assertEqual(d_code.phase, "coding")
            self.assertFalse(d_code.write_disengaged)

            plan_ctrl = TransmissionController(utterance="/plan Fix the bug in app.js", is_plan_turn=True)
            d_plan = plan_ctrl.shift(iteration=1, estimated_tokens=1000, local_budget=4096, has_vision_attachment=False, cloud_available=True)
            self.assertEqual(d_plan.gear, "deep")
            self.assertEqual(d_plan.tool_band, "coding")
            self.assertEqual(d_plan.phase, "planning")
            self.assertTrue(d_plan.write_disengaged)

        from sanctuary.core.skill_retriever import retrieve_matched_skill_records
        from sanctuary.adapters.history_adapters import OsHistoryAdapter

        conv_q = "Option 2 then. Can you take a look at the code?"
        matched = [r["name"] for r in retrieve_matched_skill_records(conv_q, story_active=False)]
        self.assertIn("auto_programming", matched)
        conv_ctrl = TransmissionController(utterance=conv_q, matched_skills=matched)
        d_conv = conv_ctrl.shift(iteration=1, estimated_tokens=1000, local_budget=4096, has_vision_attachment=False, cloud_available=True)
        self.assertEqual(d_conv.tool_band, "coding")

        dummy_runner = type(
            "R",
            (),
            {
                "sessions_history": {
                    "s_clean": [
                        {"id": "p1", "role": "program", "text": "Let me check.\n[list_tools(topic=\"in-process coding\")]"},
                        {"id": "u1", "role": "user", "text": conv_q},
                    ]
                },
                "sessions_group_meta": {},
                "_get_memory_meta": lambda _self, _sid: {},
            },
        )()
        msgs = OsHistoryAdapter(dummy_runner, "s_clean", None, None, None).get_openai_messages("SYS", "")
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        self.assertNotIn("[list_tools", joined)

    def test_gears_are_strictly_models_and_vault_locked_fails_closed(self) -> None:
        valid_gears = {"local", "fast", "deep", "vision"}
        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.85, "casual": 0.1}):
            d_proceed = TransmissionController(utterance="Proceed with the implementation plan", is_proceed_turn=True).shift(
                estimated_tokens=500, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual((d_proceed.gear, d_proceed.tool_band), ("fast", "coding"))

            d_active = TransmissionController(utterance="continue", has_active_plan=True).shift(
                estimated_tokens=500, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual((d_active.gear, d_active.tool_band), ("fast", "coding"))

            d_no_cloud = TransmissionController(utterance="Fix bug in app.py").shift(
                estimated_tokens=500, local_budget=4096, has_vision_attachment=False, cloud_available=False, vault_locked=False
            )
            self.assertEqual((d_no_cloud.gear, d_no_cloud.tool_band), ("local", "coding"))

            d_locked = TransmissionController(utterance="Fix bug in app.py").shift(
                estimated_tokens=500, local_budget=4096, has_vision_attachment=False, cloud_available=False, vault_locked=True
            )
            self.assertEqual((d_locked.gear, d_locked.tool_band), ("deep", "coding"))

            for dec in (d_proceed, d_active, d_no_cloud, d_locked):
                self.assertIn(dec.gear, valid_gears)

        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"casual": 0.8, "coding_intent": 0.1}):
            d_quest = TransmissionController(utterance="Remind me tomorrow", matched_skills=("quest_system",)).shift(
                estimated_tokens=300, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual((d_quest.gear, d_quest.tool_band), ("fast", "assistant"))

            d_widget = TransmissionController(utterance="Show me a slider widget", matched_skills=("generative_ui",)).shift(
                estimated_tokens=300, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual((d_widget.gear, d_widget.tool_band), ("local", "none"))

        from sanctuary.tools import coding_tools

        runner_src = (SANCTUARY_DIR / "runners" / "runner.py").read_text(encoding="utf-8")
        self.assertNotIn("_extract_tool_calls", runner_src)
        self.assertNotIn("_execute_emulated_tool", runner_src)
        self.assertFalse(hasattr(coding_tools, "WEB_BAND_SCHEMAS"))

    def test_cloud_gear_history_budget_preserves_large_file_reads(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.generating_sessions = {"s1"}
        runner.sessions_history = {
            "s1": [
                {"id": "usr_1", "role": "user", "text": "Inspect big file"},
                {"id": "itm_1", "role": "program", "text": "", "tool_calls": [{"id": "call_1", "type": "call", "name": "read_file", "args": {"path": "big.py"}}]},
                {"id": "tool_1", "role": "user", "text": "[Tool Response from read_file]:\n" + ("line\n" * 1200)},
                {"id": "itm_2", "role": "program", "text": "", "tool_calls": [{"id": "call_2", "type": "call", "name": "list_dir", "args": {"path": ""}}]},
                {"id": "tool_2", "role": "user", "text": "[Tool Response from list_dir]:\napp.py"},
            ]
        }
        runner._get_memory_meta = lambda sid: {"last_summarized_turn": 0}
        adapter = OsHistoryAdapter(runner, "s1", None, None, None)

        local_msgs = adapter.get_openai_messages("sys", "", cloud_gear=False)
        cloud_msgs = adapter.get_openai_messages("sys", "", cloud_gear=True)
        local_tool1 = next(m["content"] for m in local_msgs if "read_file]:" in str(m.get("content")))
        self.assertIn("Earlier tool output compacted", local_tool1)

        asst_tcs = [m for m in cloud_msgs if m.get("role") == "assistant" and m.get("tool_calls")]
        tool_msgs = [m for m in cloud_msgs if m.get("role") == "tool"]
        self.assertEqual(len(asst_tcs), 2)
        self.assertEqual(len(tool_msgs), 2)
        self.assertEqual(asst_tcs[0]["tool_calls"][0]["id"], "call_1")
        self.assertEqual(tool_msgs[0]["tool_call_id"], "call_1")
        self.assertNotIn("Earlier tool output compacted", tool_msgs[0]["content"])
        self.assertEqual(tool_msgs[1]["tool_call_id"], "call_2")
        self.assertEqual(tool_msgs[1]["content"], "app.py")

    def test_turn_directive_updates_across_iterations_without_stale_cache(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.sessions_history = {"s_dir": [{"id": "usr_1", "role": "user", "text": "Fix the bug"}]}
        runner._get_memory_meta = lambda sid: {"last_summarized_turn": 0}
        adapter = OsHistoryAdapter(runner, "s_dir", None, None, None)

        msgs_a = adapter.get_openai_messages("sys", "", turn_directive="DIRECTIVE-A", cloud_gear=True)
        msgs_b = adapter.get_openai_messages("sys", "", turn_directive="DIRECTIVE-B", cloud_gear=True)
        last_user_b = next(m["content"] for m in reversed(msgs_b) if m.get("role") == "user")
        self.assertIn("DIRECTIVE-B", str(last_user_b))
        self.assertNotIn("DIRECTIVE-A", str(last_user_b))
        self.assertIn("DIRECTIVE-A", str(msgs_a[-1]["content"]))

    def test_xml_tool_call_extraction_truncation_and_prior_turn_recovery(self) -> None:
        raw_ok = (
            "I will update the CSS now."
            "<tool_call>edit_file<arg_key>path</arg_key><arg_value>web/assets/css/shell.css</arg_value>"
            "<arg_key>target</arg_key><arg_value>a</arg_value>"
            "<arg_key>replacement</arg_key><arg_value>b</arg_value></tool_call>"
        )
        clean_ok, tcs_ok, trunc_ok = v1_client._extract_xml_tool_calls(raw_ok)
        self.assertEqual(clean_ok, "I will update the CSS now.")
        self.assertFalse(trunc_ok)
        self.assertEqual(len(tcs_ok), 1)

        recovered_hist = [
            {"id": "usr_1", "role": "user", "text": "Fix paste"},
            {"id": "itm_1", "role": "program", "text": ""},
            {"id": "tool_1", "role": "user", "text": "[Tool Response from run_command]:\nError: Command exited with code 1"},
            {"id": "prgm_1", "role": "program", "text": "Fixed and verified."},
            {"id": "usr_2", "role": "user", "text": "Can you constrain the preview size?"},
        ]
        self.assertFalse(_has_prior_turn_tool_error(recovered_hist))

        malformed = '[edit_file(path="a.js", target="x", replacement="y"]'
        extracted = utils_mod._extract_tool_calls(malformed)
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0].group(1), "edit_file")

    def test_explicit_local_path_engages_coding_and_followup(self) -> None:
        u_readme = r'Can you add a link and brief explanation of https://inference.coop/ to the readme "C:\LLM\LM-Sanctuary\README.md"?'
        self.assertTrue(has_explicit_local_path(u_readme))
        self.assertTrue(has_explicit_local_path("Update README.md with the new link"))
        self.assertTrue(has_explicit_local_path("Check packages/sanctuary/core/transmission.py"))
        self.assertTrue(has_explicit_local_path("Run ./scripts/build.sh"))
        self.assertFalse(has_explicit_local_path("Check https://inference.coop/README.md"))
        self.assertFalse(has_explicit_local_path("Visit www.example.com/app.py or inference.coop"))
        self.assertFalse(has_explicit_local_path("See example.com/docs/guide.md"))
        self.assertFalse(has_explicit_local_path("/help"))
        self.assertFalse(has_explicit_local_path("I'm going to the store/park tonight"))

        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.13, "casual": 0.12}):
            ctrl = TransmissionController(
                utterance=u_readme,
                matched_skills=("web_browsing",),
                has_active_research=True,
            )
            dec = ctrl.shift(
                estimated_tokens=1000,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(dec.tool_band, "coding")
            self.assertEqual(dec.gear, "deep")
            self.assertEqual(ctrl.throttle_reason, "explicit_file_path")

        hist = [
            {"id": "usr_1", "role": "user", "text": u_readme},
            {
                "id": "prgm_1",
                "role": "program",
                "text": "Ready to help with the README edit.",
                "tool_calls": [{"id": "c1", "type": "call", "name": "read_webpage", "args": {"url": "https://inference.coop/"}}],
            },
            {"id": "usr_2", "role": "user", "text": "Go ahead."},
        ]
        self.assertTrue(_has_prior_coding_turn(hist))
        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.10, "casual": 0.20}):
            ctrl_f = TransmissionController(utterance="Go ahead.", prior_coding_turn=True)
            dec_f = ctrl_f.shift(
                estimated_tokens=1000,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(dec_f.tool_band, "coding")


class TestRunnerEndToEndInProcessOpenHands(unittest.TestCase):
    def test_in_process_openhands_coding_loop_via_mock_v1(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="runner_oh_e2e_"))
        target = tmp / "hello.py"
        target.write_text("GREETING = 'old'\n", encoding="utf-8")
        seen_payloads: list[dict] = []

        class MockCloudHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_payloads.append(body)
                step = len(seen_payloads)
                if step == 1:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({"command": "view", "path": str(target)}),
                            },
                        }],
                    }
                elif step == 2:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_2",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({
                                    "command": "str_replace",
                                    "path": str(target),
                                    "old_str": "GREETING = 'old'",
                                    "new_str": "GREETING = 'new'",
                                }),
                            },
                        }],
                    }
                elif step == 3:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_3",
                            "type": "function",
                            "function": {
                                "name": "terminal",
                                "arguments": json.dumps({"command": "python -c \"import hello; assert hello.GREETING == 'new'\""}),
                            },
                        }],
                    }
                else:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_4",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Updated hello.py and verified GREETING == 'new'."}),
                            },
                        }],
                    }

                raw = json.dumps({
                    "id": f"cmpl-{step}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockCloudHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ps = tmp / "project_settings.json"
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-e2e",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "security_preset": "auto",
            }),
            encoding="utf-8",
        )

        class StubAdapter:
            def __init__(self, runner_obj, sid):
                self.runner_obj = runner_obj
                self.session_id = sid
                self.matched_skill_records = []
                self.has_sensitive_context = False

            def _get_chat_budget(self):
                return 4096

            def estimate_turn_tokens(self):
                return 200

            def get_latest_image_data_url(self):
                return ""

            def get_openai_messages(self, sys_inst, rag_context, memory_context="", turn_directive="", cloud_gear=False):
                return [{"role": "system", "content": sys_inst}, {"role": "user", "content": "Fix GREETING in hello.py"}]

            def append_assistant_message(self, text, tool_calls, invocation_id, intermediate=False, speaker_id=None):
                msg = {"id": f"{'itm' if intermediate else 'prgm'}_{len(self.runner_obj.sessions_history[self.session_id])}", "role": "program", "text": text, "tool_calls": tool_calls}
                self.runner_obj.sessions_history[self.session_id].append(msg)
                return msg

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_history = {"e2e": [{"id": "usr_1", "role": "user", "text": "Fix GREETING in hello.py"}]}
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner._memory_pipeline_sessions = set()
        runner.trigger_memory_pipeline = lambda **kw: None
        runner._get_system_instructions = lambda sid, speaker_id=None: "You are Sebile."
        runner._get_memory_block = lambda sid: ""
        runner._get_turn_inversion_directive = lambda sid, inv: ""
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._filter_story_mode_matches = lambda m, t, sp: (m, t)
        runner._ensure_images_are_embedded = lambda t: t

        try:
            with (
                mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(tmp), "", "")),
                mock.patch.object(tools_mod, "get_project_folders", return_value=[str(tmp)]),
                mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
                mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.9, "casual": 0.1}),
                mock.patch("sanctuary.core.banned_words.replace_banned_words_async", new=mock.AsyncMock(side_effect=lambda text, **kw: text)),
                mock.patch.object(runner, "_voice_handoff_coding_summary", new=mock.AsyncMock(side_effect=lambda **kw: kw["technical_summary"])),
            ):
                adapter = StubAdapter(runner, "e2e")
                final_text, all_tcs, _ = asyncio.run(
                    runner._execute_local_llm_loop(
                        "e2e",
                        adapter,
                        "llm/Gemma-4-31B-Abliterated-Uncensored.i1-Q4_K_M.gguf",
                        "",
                        "",
                        "Fix GREETING in hello.py",
                        "inv_1",
                    )
                )
                self.assertIn("Updated hello.py", final_text)
                self.assertEqual(target.read_text(encoding="utf-8"), "GREETING = 'new'\n")
                self.assertEqual(openhands_harness.GitBashTerminalTool.name, "terminal")
                self.assertEqual(seen_payloads[0]["model"], "glm-5.3")
                self.assertEqual(seen_payloads[0].get("reasoning_effort"), "medium")
                tool_names = [tc["name"] for tc in all_tcs if tc.get("type") == "call"]
                self.assertEqual(tool_names, ["file_editor", "file_editor", "terminal", "finish"])
                term_resp = next(tc["response"] for tc in all_tcs if tc.get("type") == "response" and tc.get("name") == "terminal")
                self.assertNotIn("not found", term_resp.lower())
                user_msgs = [str(m.get("content") or "") for m in seen_payloads[0]["messages"] if m.get("role") == "user"]
                self.assertFalse(any("# WORKSPACE AGENTS.MD" in u for u in user_msgs))
                sys_msgs = "\n".join(str(m.get("content") or "") for m in seen_payloads[0]["messages"] if m.get("role") == "system")
                self.assertIn("# WORKSPACE AGENTS.MD", sys_msgs)
                self.assertIn("No pathetic building", sys_msgs)
                self.assertNotIn("<REPO_CONTEXT>", sys_msgs)
                disabled_for_upload = openhands_harness.compute_disabled_project_skills(
                    str(REPO_ROOT),
                    "Hi Sebile. Can you code an improvement on uploading images to posts for cross-posting?",
                )
                for unrelated in ("browser-extensions", "modern-web-guidance", "multi-agent-workflow"):
                    self.assertIn(unrelated, disabled_for_upload)
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_prior_coding_turn_keeps_followup_in_openhands_until_casual_pivot(self):
        from sanctuary.runners.runner import _collect_prior_coding_files, _has_prior_coding_turn

        history = [
            {"id": "first_mes_1", "role": "program", "text": "Hello!"},
            {"id": "usr_1", "role": "user", "text": "Can you improve image resizing?"},
            {
                "id": "prgm_1",
                "role": "program",
                "text": "Should I go ahead with that?",
                "tool_calls": [
                    {
                        "type": "call",
                        "id": "c1",
                        "name": "openhands:file_editor",
                        "args": {"command": "view", "path": "web/app/composeModal.js"},
                    }
                ],
            },
            {"id": "usr_2", "role": "user", "text": "Yes, let's resize for Bluesky and use that for everything."},
        ]
        self.assertTrue(_has_prior_coding_turn(history))
        self.assertEqual(_collect_prior_coding_files(history), ["web/app/composeModal.js"])

        # Even if a failed plain-text turn landed after the coding turn, the 2nd-most-recent program turn is detected.
        recovered_history = [
            *history,
            {"id": "prgm_2", "role": "program", "text": "Sorry, I had a hiccup.", "tool_calls": []},
            {"id": "usr_3", "role": "user", "text": "Try again please"},
        ]
        self.assertTrue(_has_prior_coding_turn(recovered_history))

        with mock.patch(
            "sanctuary.core.transmission.score_utterance_pedals",
            return_value={"coding_intent": 0.083, "urgency_or_correction": 0.131, "casual": 0.049},
        ):
            ctrl = TransmissionController(
                utterance="Yes, let's resize for Bluesky and use that for everything.",
                prior_coding_turn=True,
            )
            decision = ctrl.shift(
                iteration=1,
                estimated_tokens=600,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(decision.gear, "deep")
            self.assertEqual(decision.tool_band, "coding")
            self.assertEqual(decision.phase, "coding")
            self.assertFalse(decision.write_disengaged)

        with mock.patch(
            "sanctuary.core.transmission.score_utterance_pedals",
            return_value={"coding_intent": 0.25, "urgency_or_correction": 0.72, "casual": 0.05},
        ):
            fix_ctrl = TransmissionController(
                utterance="That broke the test, fix it",
                prior_coding_turn=True,
            )
            fix_decision = fix_ctrl.shift(
                iteration=1,
                estimated_tokens=600,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(fix_decision.gear, "deep")
            self.assertEqual(fix_decision.tool_band, "coding")

        with mock.patch(
            "sanctuary.core.transmission.score_utterance_pedals",
            return_value={"coding_intent": -0.02, "casual": 0.90},
        ):
            casual_ctrl = TransmissionController(
                utterance="Hey, how was your evening? How are you feeling tonight?",
                prior_coding_turn=True,
            )
            casual_decision = casual_ctrl.shift(
                iteration=1,
                estimated_tokens=300,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(casual_decision.gear, "local")
            self.assertEqual(casual_decision.tool_band, "none")

    def test_orchestrator_baton_fast_to_deep_kickdown_and_deep_to_fast_handoff(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="baton_e2e_"))
        target = tmp / "calc.py"
        target.write_text("VAL = 1\n", encoding="utf-8")
        mode = {"name": "kickdown"}
        seen_models: list[str] = []

        class MockBatonHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_models.append(str(body.get("model") or ""))
                step = len(seen_models)
                if mode["name"] == "kickdown":
                    if step in (1, 2):
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": f"err_{step}",
                                "type": "function",
                                "function": {"name": "terminal", "arguments": json.dumps({"command": "exit 1"})},
                            }],
                        }
                    else:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": f"fin_{step}",
                                "type": "function",
                                "function": {"name": "finish", "arguments": json.dumps({"message": "Recovered on deep model."})},
                            }],
                        }
                else:
                    if step == 1:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "ed_1",
                                "type": "function",
                                "function": {
                                    "name": "file_editor",
                                    "arguments": json.dumps({
                                        "command": "str_replace",
                                        "path": str(target),
                                        "old_str": "VAL = 1",
                                        "new_str": "VAL = 2",
                                    }),
                                },
                            }],
                        }
                    else:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "fin_handoff",
                                "type": "function",
                                "function": {"name": "finish", "arguments": json.dumps({"message": "Finished on fast executor."})},
                            }],
                        }

                raw = json.dumps({
                    "id": f"cmpl-{step}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockBatonHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ps = tmp / "project_settings.json"
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-baton",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "cloud_fast_model": "glm-5.3-flash",
                "security_preset": "auto",
            }),
            encoding="utf-8",
        )
        try:
            with (
                mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(tmp), "", "")),
                mock.patch.object(tools_mod, "get_project_folders", return_value=[str(tmp)]),
            ):
                out1, _ = openhands_harness.run_turn(
                    "Run tests and fix",
                    session_id="baton_kick",
                    gear="fast",
                    tool_band="coding",
                    has_active_plan=True,
                    settings_path=str(ps),
                )
                self.assertIn("Recovered on deep model", out1)
                self.assertEqual(seen_models[:3], ["glm-5.3-flash", "glm-5.3-flash", "glm-5.3"])

                seen_models.clear()
                mode["name"] = "handoff"
                out_auto, _ = openhands_harness.run_turn(
                    "Update VAL to 2",
                    session_id="baton_auto_stay",
                    gear="deep",
                    tool_band="coding",
                    has_active_plan=False,
                    settings_path=str(ps),
                )
                self.assertIn("Finished on fast executor", out_auto)
                self.assertEqual(seen_models[:2], ["glm-5.3", "glm-5.3"])

                seen_models.clear()
                target.write_text("VAL = 1\n", encoding="utf-8")
                ps.write_text(
                    json.dumps({
                        "greenpt_api_key": "sk-baton",
                        "greenpt_base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
                        "routing_policy": "eco_flash",
                        "openhands_model": "glm-5.3",
                        "cloud_fast_model": "glm-5.3-flash",
                        "security_preset": "auto",
                    }),
                    encoding="utf-8",
                )
                out2, _ = openhands_harness.run_turn(
                    "Update VAL to 2",
                    session_id="baton_hand",
                    gear="deep",
                    tool_band="coding",
                    has_active_plan=False,
                    settings_path=str(ps),
                )
                self.assertIn("Finished on fast executor", out2)
                self.assertEqual(seen_models[:2], ["glm-5.3", "glm-5.3-flash"])
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_vault_locked_coding_fails_closed_without_calling_local_llm(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_history = {"s_vlock": [{"id": "usr_1", "role": "user", "text": "Fix bug in app.py"}]}
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner._memory_pipeline_sessions = set()
        runner.trigger_memory_pipeline = lambda **kw: None
        runner._get_system_instructions = lambda sid, speaker_id=None: "You are Sebile."
        runner._get_memory_block = lambda sid: ""
        runner._get_turn_inversion_directive = lambda sid, inv: ""
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._ensure_images_are_embedded = lambda t: t
        runner._post_llm_request = mock.AsyncMock(side_effect=AssertionError("Local LLM must not run when vault is locked"))

        class _StubAdapter:
            matched_skill_records = []
            _skills_retrieved = True
            has_sensitive_context = False

            def _get_chat_budget(self):
                return 4096

            def estimate_turn_tokens(self):
                return 200

            def get_latest_image_data_url(self):
                return ""

            def append_assistant_message(self, text, tool_calls, inv, intermediate=False, speaker_id=None):
                return {"id": "prgm_1", "text": text}

        with (
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value="vault locked: unlock the Sanctuary Vault to use Cloud /v1"),
            mock.patch("sanctuary.core.v1_client.get_v1_settings", return_value={
                "api_key": "",
                "key_unavailable_reason": "vault locked: unlock the Sanctuary Vault to use Cloud /v1",
                "base_url": "https://api.greenpt.ai/v1",
                "provider": "greenpt",
                "routing_policy": "auto",
                "fast_model": "",
                "private_model": "",
                "vision_model": "",
            }),
            mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.9, "casual": 0.1}),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_vlock", _StubAdapter(), "local-llm", "", "", "Fix bug in app.py", "inv_1")
            )
            self.assertTrue(final_text.startswith("Error:"))
            self.assertIn("vault locked", final_text)
            runner._post_llm_request.assert_not_called()

    def _make_stub_runner(self, session_id: str, user_text: str):
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_history = {session_id: [{"id": "usr_1", "role": "user", "text": user_text}]}
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner._memory_pipeline_sessions = set()
        runner.trigger_memory_pipeline = lambda **kw: None
        runner._get_system_instructions = lambda sid, speaker_id=None: "You are Sebile."
        runner._get_memory_block = lambda sid: ""
        runner._get_turn_inversion_directive = lambda sid, inv: ""
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._ensure_images_are_embedded = lambda t: t

        class _StubAdapter:
            matched_skill_records = []
            _skills_retrieved = True
            has_sensitive_context = False

            def _get_chat_budget(self):
                return 4096

            def estimate_turn_tokens(self):
                return 200

            def get_latest_image_data_url(self):
                return ""

            def get_openai_messages(self, sys_inst, rag_ctx, memory_context="", turn_directive="", cloud_gear=False):
                return [
                    {"role": "system", "content": sys_inst},
                    {"role": "user", "content": user_text},
                ]

            def append_assistant_message(self, text, tool_calls, inv, intermediate=False, speaker_id=None):
                return {"id": "prgm_1", "text": text}

        return runner, _StubAdapter()

    def test_cloud_to_local_downshift_on_402_coding(self) -> None:
        runner, adapter = self._make_stub_runner("s_downshift_oh", "Fix bug in app.py")
        seen_gears: list[str] = []

        def _fake_run_turn(*args, **kwargs):
            seen_gears.append(kwargs.get("gear", ""))
            if kwargs.get("gear") != "local":
                return "Error: [OpenHands] APIError status_code=402: out of credits", []
            return "*taps the console* Done.", []

        with (
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch("sanctuary.core.v1_client.get_v1_settings", return_value={
                "api_key": "sk-test-402",
                "key_unavailable_reason": "",
                "base_url": "https://api.greenpt.ai/v1",
                "provider": "greenpt",
                "routing_policy": "auto",
                "fast_model": "gpt-oss-120b",
                "private_model": "gpt-oss-120b",
                "vision_model": "",
            }),
            mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.9, "casual": 0.1}),
            mock.patch.object(openhands_harness, "run_turn", side_effect=_fake_run_turn),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_downshift_oh", adapter, "local-llm", "", "", "Fix bug in app.py", "inv_1")
            )
            self.assertEqual(len(seen_gears), 2)
            self.assertIn(seen_gears[0], ("fast", "deep"))
            self.assertEqual(seen_gears[1], "local")
            self.assertEqual(final_text, "*taps the console* Done.")

    def test_cloud_to_local_downshift_on_402_zero_tool(self) -> None:
        from sanctuary.core.transmission import ShiftDecision

        runner, adapter = self._make_stub_runner("s_downshift_zt", "Hey Sebile")
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"choices": [{"message": {"content": "*smiles* Back on local."}}]}
        runner._post_llm_request = mock.AsyncMock(return_value=fake_resp)

        fake_shift = ShiftDecision(
            gear="fast",
            tool_band="none",
            phase="direct",
            reason="test_cloud",
            engine_load=0.4,
        )
        with (
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch("sanctuary.core.v1_client.get_v1_settings", return_value={
                "api_key": "sk-test-402",
                "key_unavailable_reason": "",
                "base_url": "https://api.greenpt.ai/v1",
                "provider": "greenpt",
                "routing_policy": "auto",
                "fast_model": "gpt-oss-120b",
                "private_model": "gpt-oss-120b",
                "vision_model": "",
            }),
            mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            mock.patch.object(TransmissionController, "shift", return_value=fake_shift),
            mock.patch("sanctuary.core.v1_client.chat_completion_step", side_effect=RuntimeError("HTTP 402 Payment Required")),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_downshift_zt", adapter, "local-llm", "", "", "Hey Sebile", "inv_2")
            )
            runner._post_llm_request.assert_awaited_once()
            self.assertEqual(final_text, "*smiles* Back on local.")

    def test_local_coding_prompt_preserves_sebile_persona_and_strips_openhands_boilerplate(self) -> None:
        from sanctuary.core import program_config

        persona = program_config.compile_coding_voice_instructions("sebile")
        self.assertIn("# IDENTITY: Sebile", persona)
        self.assertIn("<mood", persona)
        self.assertIn("# CODING ASSISTANT DIRECTIVE", persona)

        captured_messages: list[list[dict]] = []

        class _MockLocalHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *a):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_messages.append(body.get("messages", []))
                reply = (
                    "<function=finish>\n"
                    "<parameter=message>*tilts head* Still here.</parameter>\n"
                    "</function>"
                )
                resp = json.dumps({
                    "id": "chatcmpl-local-1",
                    "object": "chat.completion",
                    "model": "local-test",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockLocalHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        tmp = Path(tempfile.mkdtemp(prefix="sebile_prompt_"))
        ps = tmp / "project_settings.json"
        ps.write_text(json.dumps({"routing_policy": "local_only"}), encoding="utf-8")
        try:
            with (
                mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                mock.patch.object(openhands_harness, "_local_openai_base_url", return_value=f"http://127.0.0.1:{srv.server_port}/v1"),
                mock.patch("sanctuary.adapters.vram_orchestrator.start_llm", return_value=True),
                mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(tmp), "", "")),
                mock.patch.object(tools_mod, "get_project_folders", return_value=[str(tmp)]),
                mock.patch.dict(os.environ, {"LOCAL_CONTEXT": "16384"}),
            ):
                out, _ = openhands_harness.run_turn(
                    "Check my workspace",
                    session_id="sebile_voice_test",
                    persona=persona,
                    gear="local",
                    tool_band="coding",
                    settings_path=str(ps),
                )
                self.assertIn("Still here", out)
                self.assertTrue(captured_messages)
                first_msgs = captured_messages[0]
                sys_text = "\n".join(
                    m.get("content", "") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
                    for m in first_msgs if m.get("role") == "system"
                )
                user_text = "\n".join(
                    m.get("content", "") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
                    for m in first_msgs if m.get("role") == "user"
                )
                self.assertIn("# IDENTITY: Sebile", sys_text)
                self.assertIn("# CODING ASSISTANT DIRECTIVE", sys_text)
                self.assertNotIn("<SOUL>You are OpenHands agent", sys_text)
                self.assertNotIn("--------------------- START OF EXAMPLE ---------------------", user_text)
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


    def test_prior_tool_error_keeps_coding_engaged_for_oasis_and_prior_coding(self) -> None:
        from sanctuary.core.transmission import TransmissionController

        s1 = TransmissionController(
            utterance="Rename this preset",
            prior_tool_error=True,
            has_oasis_attachment=True,
        ).shift(estimated_tokens=500, local_budget=8192, has_vision_attachment=False, cloud_available=True)
        self.assertEqual(s1.tool_band, "coding")
        self.assertEqual(s1.gear, "deep")

        s2 = TransmissionController(
            utterance="Try again",
            prior_tool_error=True,
            prior_coding_turn=True,
        ).shift(estimated_tokens=500, local_budget=8192, has_vision_attachment=False, cloud_available=True)
        self.assertEqual(s2.tool_band, "coding")
        self.assertEqual(s2.gear, "deep")

    def test_coding_summary_local_voice_handoff_and_fallback(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        captured: list[dict] = []

        class _Resp:
            status_code = 200

            def json(self):
                return {
                    "choices": [
                        {
                            "message": {
                                "content": "I renamed the male preset to Toned - Heroic and rebuilt world.opak cleanly."
                            }
                        }
                    ]
                }

        async def _fake_post(url, payload, headers, timeout=45.0, session_id=None):
            captured.append(payload)
            return _Resp()

        runner._post_llm_request = _fake_post
        out = asyncio.run(
            runner._voice_handoff_coding_summary(
                session_id="s_voice_handoff",
                sys_instructions="You are Sebile. Speak in first person.",
                memory_block="Memory: pool sanctuary.",
                user_request="Rename the male preset.",
                technical_summary="Sebile updated body_presets.yaml and compiled world.opak.",
                target_model="local-sebile",
                url="http://127.0.0.1:1234/v1/chat/completions",
                headers={},
                temperature=0.3,
                logit_bias={},
            )
        )
        self.assertIn("I renamed the male preset", out)
        self.assertEqual(len(captured), 1)
        self.assertIn("You are Sebile.", captured[0]["messages"][0]["content"])
        self.assertIn("Sebile updated body_presets.yaml", captured[0]["messages"][1]["content"])

        async def _fail_post(*args, **kwargs):
            raise ConnectionError("local llm offline")

        runner._post_llm_request = _fail_post
        fallback = asyncio.run(
            runner._voice_handoff_coding_summary(
                session_id="s_voice_handoff",
                sys_instructions="You are Sebile.",
                memory_block="",
                user_request="Rename the male preset.",
                technical_summary="Original cloud summary.",
                target_model="local-sebile",
                url="http://127.0.0.1:1234/v1/chat/completions",
                headers={},
                temperature=0.3,
                logit_bias={},
            )
        )
        self.assertEqual(fallback, "Original cloud summary.")

    def test_continuation_retains_coding_gear_over_metis_local(self) -> None:
        with (
            mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"casual": 0.6, "coding_intent": 0.1}),
            mock.patch("sanctuary.core.v1_client.is_v1_enabled", return_value=True),
            mock.patch("sanctuary.core.v1_client.supports_systemone", return_value=True),
            mock.patch(
                "sanctuary.core.v1_client.systemone_decide",
                return_value={"engage_coding": {"true": 0.1}, "tier": {"local": 0.9, "fast": 0.05, "deep": 0.05}},
            ),
        ):
            ctrl = TransmissionController(
                utterance="[System: Continue your last message. Do NOT repeat or summarize your last message.]",
                prior_coding_turn=True,
                is_continuation=True,
            )
            decision = ctrl.shift(
                iteration=1,
                estimated_tokens=500,
                local_budget=8192,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(decision.tool_band, "coding")
            self.assertEqual(decision.gear, "deep")
            self.assertEqual(ctrl.throttle_reason, "coding_continuation")

    def test_run_coding_turn_nudges_unfinished_exit_until_finish(self) -> None:
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent, ObservationEvent
        from openhands.tools.grep.definition import GrepObservation

        sent_messages: list[str] = []
        run_calls = 0

        class _FakeState:
            def __init__(self) -> None:
                self.execution_status = ConversationExecutionStatus.FINISHED
                self.events: list = []

            def walk_back(self):
                return reversed(self.events)

        class _FakeConv:
            def __init__(self, **kwargs) -> None:
                self._callbacks = kwargs.get("callbacks") or []
                self.state = _FakeState()
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 50)

            def set_confirmation_policy(self, policy) -> None:
                pass

            def send_message(self, msg: str) -> None:
                sent_messages.append(msg)

            def close(self) -> None:
                pass

            def run(self) -> None:
                nonlocal run_calls
                run_calls += 1
                cb = self._callbacks[0]
                if run_calls == 1:
                    ev = mock.MagicMock(spec=ActionEvent)
                    ev.action = {"pattern": "candle"}
                    ev.tool_call_id = "tc_1"
                    ev.id = "ev_1"
                    ev.tool_name = "grep"
                    ev.llm_response_id = "llm_1"
                    cb(ev)
                    obs = mock.MagicMock(spec=ObservationEvent)
                    obs.tool_call_id = "tc_1"
                    obs.action_id = "tc_1"
                    obs.id = "obs_1"
                    obs.tool_name = "grep"
                    obs.observation = GrepObservation.from_text(
                        "match",
                        matches=[],
                        pattern="candle",
                        search_path=".",
                    )
                    cb(obs)
                    self.state.execution_status = ConversationExecutionStatus.FINISHED
                else:
                    ev = mock.MagicMock(spec=ActionEvent)
                    ev.action = {"message": "Restored the candles to the Menorah and verified world.opak."}
                    ev.tool_call_id = "tc_2"
                    ev.id = "ev_2"
                    ev.tool_name = "finish"
                    ev.llm_response_id = "llm_2"
                    cb(ev)
                    self.state.execution_status = ConversationExecutionStatus.FINISHED

        fake_responses = iter([
            "Now let me check how the engine renders parts —",
            "Restored the candles to the Menorah and verified world.opak.",
        ])
        with (
            mock.patch.object(
                openhands_harness,
                "resolve_v1_config",
                return_value={
                    "is_local": False,
                    "api_key": "sk-test",
                    "base_url": "https://api.example.com/v1",
                    "raw_model": "glm-5.3",
                    "litellm_model": "openai/glm-5.3",
                    "fast_litellm_model": "openai/glm-5.3-flash",
                    "routing_policy": "auto",
                    "security_preset": "auto",
                },
            ),
            mock.patch.object(openhands_harness, "register_sanctuary_openhands_tools"),
            mock.patch.object(openhands_harness, "register_sanctuary_subagents"),
            mock.patch.object(openhands_harness, "Conversation", _FakeConv),
            mock.patch.object(openhands_harness, "get_agent_final_response", side_effect=lambda _ev: next(fake_responses)),
        ):
            final_text, pairs = openhands_harness.run_coding_turn(
                "Restore candles to the Menorah",
                tool_band="coding",
                max_iterations=20,
            )

        self.assertEqual(run_calls, 2)
        self.assertEqual(len(sent_messages), 2)
        self.assertIn("without calling `finish`", sent_messages[1])
        self.assertEqual(final_text, "Restored the candles to the Menorah and verified world.opak.")
        self.assertEqual(len(pairs), 2)

    def test_runner_continuation_preserves_menorah_context_and_six_tool_calls(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        tool_calls_6 = []
        for idx in range(1, 7):
            cid = f"tc_{idx}"
            tool_calls_6.append({"id": cid, "type": "call", "name": "grep", "args": {"pattern": f"candle_{idx}", "path": "packages/oasis"}})
            tool_calls_6.append({"id": cid, "type": "response", "name": "grep", "response": f"hit_{idx}"})

        runner.sessions_history = {
            "s_cont": [
                {"id": "usr_old", "role": "user", "text": "Earlier unrelated scene chat"},
                {"id": "prgm_old", "role": "program", "text": "What scene are you thinking of?"},
                {
                    "id": "usr_menorah",
                    "role": "user",
                    "text": "Can we restore the candles to the Menorah?",
                    "shared_post": {"network": "oasis", "oasisForm": {"editor_id": "item_candle_menorah"}},
                },
                {
                    "id": "prgm_partial",
                    "role": "program",
                    "text": "Now let me check how the engine renders parts —",
                    "tool_calls": tool_calls_6,
                },
                {
                    "id": "sys_123",
                    "role": "user",
                    "text": "[System: Continue your last message. Do NOT repeat or summarize your last message.]",
                },
            ]
        }
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner._memory_pipeline_sessions = set()
        runner.trigger_memory_pipeline = lambda **kw: None
        runner._get_system_instructions = lambda sid, speaker_id=None: "You are Sebile."
        runner._get_memory_block = lambda sid: ""
        runner._get_turn_inversion_directive = lambda sid, inv: ""
        runner._get_coding_voice_instructions = lambda speaker_id=None: "You are Sebile."
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._filter_story_mode_matches = lambda m, t, sp: (m, t)
        runner._ensure_images_are_embedded = lambda t: t
        runner._voice_handoff_coding_summary = mock.AsyncMock(side_effect=lambda **kw: kw["technical_summary"])

        captured_oh: list[dict] = []

        def _fake_run_turn(instruction: str, **kwargs):
            captured_oh.append({"instruction": instruction, **kwargs})
            return "Fixed the Menorah candles.", [{"id": "c_new", "type": "call", "name": "file_editor", "args": {"path": "a.yaml"}}]

        class _StubAdapter:
            matched_skill_records = []
            has_sensitive_context = False

            def _get_chat_budget(self):
                return 8192

            def estimate_turn_tokens(self):
                return 400

            def get_latest_image_data_url(self):
                return ""

            def append_assistant_message(self, text, tc, inv, intermediate=False, speaker_id=None):
                return {"id": "prgm_cont", "text": text}

        with (
            mock.patch("sanctuary.core.v1_client.get_v1_settings", return_value={"routing_policy": "auto", "api_key": "sk-test"}),
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch("sanctuary.core.openhands_harness.run_turn", side_effect=_fake_run_turn),
        ):
            asyncio.run(
                runner._execute_local_llm_loop(
                    session_id="s_cont",
                    adapter=_StubAdapter(),
                    model="",
                    inversion_directive="",
                    rag_context="",
                    new_message_text="[System: Continue your last message. Do NOT repeat or summarize your last message.]",
                    invocation_id="inv_1",
                )
            )

        self.assertEqual(len(captured_oh), 1)
        inst = captured_oh[0]["instruction"]
        self.assertEqual(captured_oh[0]["tool_band"], "coding")
        self.assertIn("Can we restore the candles to the Menorah?", inst)
        self.assertIn("pattern=candle_6", inst)
        self.assertIn("hit_6", inst)
        self.assertIn("pick up where you left off", inst)

    def test_update_message_text_appends_tool_calls(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner._ensure_session_loaded = lambda sid: None
        runner._save_session_to_disk = lambda sid: None
        runner.sessions_history = {
            "s_upd": [
                {
                    "id": "prgm_1",
                    "role": "program",
                    "text": "Partial —",
                    "tool_calls": [{"id": "c1", "type": "call", "name": "grep"}],
                }
            ]
        }
        ok = asyncio.run(
            runner.update_message_text(
                "s_upd",
                "prgm_1",
                "Done.",
                append_tool_calls=[{"id": "c2", "type": "call", "name": "file_editor"}],
            )
        )
        self.assertTrue(ok)
        msg = runner.sessions_history["s_upd"][0]
        self.assertEqual(msg["text"], "Done.")
        self.assertEqual([tc["id"] for tc in msg["tool_calls"]], ["c1", "c2"])

    def test_run_coding_turn_reuses_in_memory_conversation_and_evicts_on_clear(self) -> None:
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent

        constructed: list[object] = []
        sent_per_conv: list[str] = []
        closed_count = 0

        class _FakeState:
            def __init__(self) -> None:
                self.execution_status = ConversationExecutionStatus.FINISHED
                self.events: list = []

            def walk_back(self):
                return reversed(self.events)

        class _FakeConv:
            def __init__(self, **kwargs) -> None:
                constructed.append(self)
                self._callbacks = kwargs.get("callbacks") or []
                self.state = _FakeState()
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 50)

            def set_confirmation_policy(self, policy) -> None:
                pass

            def switch_llm(self, llm) -> None:
                pass

            def send_message(self, msg: str) -> None:
                sent_per_conv.append(msg)

            def close(self) -> None:
                nonlocal closed_count
                closed_count += 1

            def run(self) -> None:
                ev = mock.MagicMock(spec=ActionEvent)
                ev.action = {"message": "Done."}
                ev.tool_call_id = f"fin_{len(sent_per_conv)}"
                ev.id = f"ev_{len(sent_per_conv)}"
                ev.tool_name = "finish"
                ev.llm_response_id = f"llm_{len(sent_per_conv)}"
                self._callbacks[0](ev)
                self.state.execution_status = ConversationExecutionStatus.FINISHED

        openhands_harness.clear_cached_conversations()
        with (
            mock.patch.object(
                openhands_harness,
                "resolve_v1_config",
                return_value={
                    "is_local": False,
                    "api_key": "sk-test",
                    "base_url": "https://api.example.com/v1",
                    "raw_model": "glm-5.3",
                    "litellm_model": "openai/glm-5.3",
                    "fast_litellm_model": "openai/glm-5.3-flash",
                    "routing_policy": "auto",
                    "security_preset": "auto",
                },
            ),
            mock.patch.object(openhands_harness, "register_sanctuary_openhands_tools"),
            mock.patch.object(openhands_harness, "register_sanctuary_subagents"),
            mock.patch.object(openhands_harness, "Conversation", _FakeConv),
            mock.patch.object(openhands_harness, "get_agent_final_response", return_value="Done."),
        ):
            t1, _ = openhands_harness.run_coding_turn(
                "BIG_INITIAL_PROMPT",
                session_id="s_reuse",
                tool_band="coding",
                followup_instruction="FOLLOWUP_1",
            )
            t2, _ = openhands_harness.run_coding_turn(
                "BIG_SECOND_PROMPT_WITH_DUP_HISTORY",
                session_id="s_reuse",
                tool_band="coding",
                followup_instruction="REVISION_ONLY",
                is_revision_turn=True,
            )
            self.assertEqual(t1, "Done.")
            self.assertEqual(t2, "Done.")
            self.assertEqual(len(constructed), 1)
            self.assertEqual(sent_per_conv, ["BIG_INITIAL_PROMPT", "REVISION_ONLY"])
            self.assertEqual(closed_count, 0)
            self.assertEqual(openhands_harness.clear_cached_conversations(), 1)
            self.assertEqual(closed_count, 1)

    def test_record_last_coding_turn_and_runner_technical_summary_handoff(self) -> None:
        from sanctuary.core.plan_state import format_last_coding_turn_block, record_last_coding_turn

        meta: dict = {}
        record_last_coding_turn(
            meta,
            technical_summary="Updated sculpt_menorah.py line 135 and compiled world.opak.",
            edited_files=["data/oasis/dcc_staging/objects/sculpt_menorah.py"],
            read_files=["packages/oasis/forge3d.py"],
            oasis_forms=["core:item_candle_menorah"],
            git_diff_stat=" sculpt_menorah.py | 2 +-",
        )
        blk = format_last_coding_turn_block(meta)
        self.assertIn("[Prior Coding Turn Handoff]", blk)
        self.assertIn("Edited files: data/oasis/dcc_staging/objects/sculpt_menorah.py", blk)
        self.assertIn("Oasis forms: core:item_candle_menorah", blk)
        self.assertIn("Updated sculpt_menorah.py line 135", blk)

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_history = {
            "s_tech": [
                {"id": "usr_1", "role": "user", "text": "Fix the menorah."},
                {
                    "id": "prgm_1",
                    "role": "program",
                    "text": "*My wings glow amber.* All fixed!",
                    "technical_summary": "Edited sculpt_menorah.py L135 and ran compile_world.",
                    "tool_calls": [
                        {"id": "c1", "type": "call", "name": "file_editor", "args": {"command": "str_replace", "path": "data/oasis/dcc_staging/objects/sculpt_menorah.py"}},
                        {"id": "c1", "type": "response", "name": "file_editor", "response": "ok"},
                    ],
                },
                {"id": "usr_2", "role": "user", "text": "Make the base slightly wider."},
            ]
        }
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {"s_tech": meta}
        runner._memory_pipeline_sessions = set()
        runner.trigger_memory_pipeline = lambda **kw: None
        runner._save_session_to_disk = lambda sid: None
        runner._get_system_instructions = lambda sid, speaker_id=None: "You are Sebile."
        runner._get_memory_block = lambda sid: ""
        runner._get_turn_inversion_directive = lambda sid, inv: ""
        runner._get_coding_voice_instructions = lambda speaker_id=None: "You are Sebile."
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._filter_story_mode_matches = lambda m, t, sp: (m, t)
        runner._ensure_images_are_embedded = lambda t: t
        runner._voice_handoff_coding_summary = mock.AsyncMock(side_effect=lambda **kw: kw["technical_summary"])

        captured_oh: list[dict] = []

        def _fake_run_turn(instruction: str, **kwargs):
            captured_oh.append({"instruction": instruction, **kwargs})
            return "Widened base in sculpt_menorah.py.", []

        class _StubAdapter:
            matched_skill_records = []
            has_sensitive_context = False

            def _get_chat_budget(self):
                return 8192

            def estimate_turn_tokens(self):
                return 400

            def get_latest_image_data_url(self):
                return ""

            def append_assistant_message(self, text, tc, inv, intermediate=False, speaker_id=None):
                return {"id": "prgm_2", "text": text}

        with (
            mock.patch("sanctuary.core.v1_client.get_v1_settings", return_value={"routing_policy": "auto", "api_key": "sk-test"}),
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch("sanctuary.core.openhands_harness.run_turn", side_effect=_fake_run_turn),
        ):
            asyncio.run(
                runner._execute_local_llm_loop(
                    session_id="s_tech",
                    adapter=_StubAdapter(),
                    model="",
                    inversion_directive="",
                    rag_context="",
                    new_message_text="Make the base slightly wider.",
                    invocation_id="inv_tech",
                )
            )

        self.assertEqual(len(captured_oh), 1)
        self.assertTrue(captured_oh[0]["is_revision_turn"])
        self.assertIn("Edited sculpt_menorah.py L135 and ran compile_world.", captured_oh[0]["instruction"])
        self.assertIn("[Prior Coding Turn Handoff]", captured_oh[0]["instruction"])
        self.assertEqual(captured_oh[0]["followup_instruction"].strip().splitlines()[-1], "Make the base slightly wider.")

    def test_sanctuary_grep_returns_ten_snippets_and_searches_dot_agents(self) -> None:
        from openhands.tools.grep.definition import GrepAction

        tmp = Path(tempfile.mkdtemp(prefix="grep_up_"))
        try:
            agents_dir = tmp / ".agents" / "skills" / "demo"
            agents_dir.mkdir(parents=True)
            (agents_dir / "SKILL.md").write_text("target_symbol in skill\n", encoding="utf-8")
            big_file = tmp / "big.py"
            big_file.write_text("\n".join(f"line_{i} = target_symbol" for i in range(1, 10)), encoding="utf-8")

            executor = openhands_harness.SanctuaryGrepExecutor(str(tmp))
            obs = executor(GrepAction(pattern="target_symbol"))
            self.assertFalse(obs.is_error)
            self.assertIn("SKILL.md", obs.text)
            for idx in range(1, 9):
                self.assertIn(f"L{idx}:", obs.text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
