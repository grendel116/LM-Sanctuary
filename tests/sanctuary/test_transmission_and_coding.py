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
from unittest.mock import AsyncMock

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

    def test_gear_shifts_keep_openhands_primary_for_coding_and_casual(self) -> None:
        with mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"casual": 0.8, "coding_intent": 0.1}):
            casual_ctrl = TransmissionController(utterance="hey, how are you tonight?", routing_policy="eco_flash")
            d_park = casual_ctrl.shift(
                iteration=1, estimated_tokens=400, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual(d_park.gear, "local")
            self.assertEqual(d_park.tool_band, "coding")

            d_load = casual_ctrl.shift(
                iteration=1, estimated_tokens=3200, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual(d_load.gear, "deep")
            self.assertEqual(d_load.tool_band, "coding")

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
        self.assertNotIn("auto_programming", matched)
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
            self.assertEqual((d_quest.gear, d_quest.tool_band), ("local", "coding"))

            d_widget = TransmissionController(utterance="Show me a slider widget", matched_skills=("generative_ui",)).shift(
                estimated_tokens=300, local_budget=4096, has_vision_attachment=False, cloud_available=True
            )
            self.assertEqual((d_widget.gear, d_widget.tool_band), ("local", "coding"))

            commit_ctrl = TransmissionController(
                utterance="Commit the AGENTS.md update and push it to main",
            )
            with mock.patch(
                "sanctuary.core.transmission.score_utterance_pedals",
                return_value={"casual": 0.8, "coding_intent": 0.1},
            ):
                commit_decision = commit_ctrl.shift(
                    estimated_tokens=300,
                    local_budget=4096,
                    has_vision_attachment=False,
                    cloud_available=True,
                )
            self.assertEqual(commit_decision.tool_band, "coding")

            harness_decision = TransmissionController(
                utterance="I don't think coding worked in the harness.",
            ).shift(
                estimated_tokens=300,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(harness_decision.tool_band, "coding")

            story_decision = TransmissionController(
                utterance="Describe the moonlit courtyard.",
                active_story_mode=True,
            ).shift(
                estimated_tokens=300,
                local_budget=4096,
                has_vision_attachment=False,
                cloud_available=True,
            )
            self.assertEqual(
                (story_decision.gear, story_decision.tool_band),
                ("local", "assistant"),
            )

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
    def setUp(self) -> None:
        self._preflight_patcher = mock.patch.object(
            BaseProgramRunner,
            "_build_coding_preflight",
            new=AsyncMock(return_value={
                "objective": "Complete the requested coding task.",
                "latest_direction": "Continue with the next action.",
                "completed": "",
                "next_action": "Inspect the workspace and apply the required change.",
                "checklist": [
                    "Inspect the workspace",
                    "Apply the required change",
                    "Verify the focused behavior",
                ],
                "constraints": [],
                "files": [],
                "implementation_required": True,
            }),
        )
        self._preflight_mock = self._preflight_patcher.start()
        self._final_patcher = mock.patch.object(
            BaseProgramRunner,
            "_render_coding_final_response",
            new=AsyncMock(side_effect=lambda **kwargs: kwargs["technical_summary"]),
        )
        self._final_mock = self._final_patcher.start()

    def tearDown(self) -> None:
        self._final_patcher.stop()
        self._preflight_patcher.stop()

    def test_local_request_reports_loaded_model(self) -> None:
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        session_id = "local_model_status"
        openhands_harness._set_session_harness_state(session_id, "starting", phase="preflight", model="")
        seen = []

        async def post(*args, **kwargs):
            with tools_mod.session_tool_calls_lock:
                seen.append(tools_mod.session_harness_states[session_id]["model"])
            return mock.Mock(status_code=200)

        client = mock.Mock()
        client.post = post
        try:
            with (
                mock.patch("sanctuary.adapters.vram_orchestrator.start_llm_async", new=AsyncMock(return_value=True)),
                mock.patch("sanctuary.runners.local_server.get_loaded_model_name", return_value="loaded-model.gguf"),
                mock.patch("sanctuary.runners.runner.get_http_client", return_value=client),
            ):
                asyncio.run(runner._post_llm_request("http://local", {}, {}, session_id=session_id))
            self.assertEqual(seen, ["loaded-model.gguf"])
        finally:
            with tools_mod.session_tool_calls_lock:
                tools_mod.session_harness_states.pop(session_id, None)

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
                mock.patch.object(
                    v1_client,
                    "list_v1_models",
                    return_value={"ok": True, "models": ["glm-5.3"]},
                ),
                mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
                mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.9, "casual": 0.1}),
                mock.patch("sanctuary.core.banned_words.replace_banned_words_async", new=mock.AsyncMock(side_effect=lambda text, **kw: text)),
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
                self.assertNotIn("No financial building", sys_msgs)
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
        from sanctuary.runners.runner import _has_prior_coding_turn
        from sanctuary.core.openhands_harness import _prior_coding_files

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
        self.assertEqual(_prior_coding_files(history), ["web/app/composeModal.js"])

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
            self.assertEqual(casual_decision.tool_band, "coding")

    def test_orchestrator_baton_fast_to_deep_kickdown_and_deep_to_fast_handoff(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="baton_e2e_"))
        target = tmp / "calc.py"
        target.write_text("VAL = 1\n", encoding="utf-8")
        mode = {"name": "kickdown", "session": "baton_kick"}
        seen_models: list[str] = []
        seen_active_models: list[str] = []

        class MockBatonHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_models.append(str(body.get("model") or ""))
                with tools_mod.session_tool_calls_lock:
                    seen_active_models.append(tools_mod.session_harness_states[mode["session"]]["model"])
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
                self.assertEqual(seen_active_models[:3], seen_models[:3])

                seen_models.clear()
                seen_active_models.clear()
                mode["name"] = "handoff"
                mode["session"] = "baton_auto_stay"
                out_auto, _ = openhands_harness.run_turn(
                    "Update VAL to 2",
                    session_id="baton_auto_stay",
                    gear="deep",
                    tool_band="coding",
                    has_active_plan=False,
                    settings_path=str(ps),
                )
                self.assertIn("Finished on fast executor", out_auto)
                self.assertEqual(seen_models[:2], ["glm-5.3", "glm-5.3-flash"])
                self.assertEqual(seen_active_models[:2], seen_models[:2])

                seen_models.clear()
                seen_active_models.clear()
                mode["session"] = "baton_hand"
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
                self.assertEqual(seen_active_models[:2], seen_models[:2])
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

    def test_cloud_to_local_downshift_on_500_coding(self) -> None:
        runner, adapter = self._make_stub_runner("s_downshift_oh", "Fix bug in app.py")
        seen_gears: list[str] = []

        def _fake_run_turn(*args, **kwargs):
            seen_gears.append(kwargs.get("gear", ""))
            if kwargs.get("gear") != "local":
                return (
                    "Error: [OpenHands] ConversationRunError: litellm.InternalServerError: "
                    "InternalServerError: OpenAIException - Connection error.",
                    [],
                )
            return "*taps the console* Done.", []

        with (
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch(
                "sanctuary.core.v1_client.list_v1_models",
                return_value={"ok": True, "models": ["glm-5.3"]},
            ),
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

    def test_casual_turns_are_governed_by_openhands_offline(self) -> None:
        from sanctuary.core.transmission import ShiftDecision

        runner, adapter = self._make_stub_runner("s_casual_harness", "Hey Sebile")
        with (
            mock.patch.object(
                TransmissionController,
                "shift",
                return_value=ShiftDecision(
                    gear="local",
                    tool_band="coding",
                    phase="idle",
                    reason="local_only_or_cloud_unavailable",
                    engine_load=0.1,
                ),
            ),
            mock.patch(
                "sanctuary.core.v1_client.v1_unavailable_reason",
                return_value="routing_policy=local_only",
            ),
            mock.patch(
                "sanctuary.core.v1_client.get_v1_settings",
                return_value={"routing_policy": "local_only", "api_key": "", "base_url": ""},
            ),
            mock.patch.object(
                openhands_harness,
                "run_turn",
                return_value=("*smiles* I am here.", []),
            ) as run_turn,
        ):
            final_text, tool_calls, _ = asyncio.run(
                runner._execute_local_llm_loop(
                    "s_casual_harness",
                    adapter,
                    "local-llm",
                    "",
                    "",
                    "Hey Sebile",
                    "inv_casual",
                )
            )
        self.assertEqual(final_text, "*smiles* I am here.")
        self.assertEqual(tool_calls, [])
        self.assertEqual(run_turn.call_args.kwargs["tool_band"], "coding")
        self.assertEqual(run_turn.call_args.kwargs["program_id"], "sebile")

    def test_local_coding_prompt_preserves_sebile_persona_and_strips_openhands_boilerplate(self) -> None:
        from sanctuary.core import program_config

        persona = program_config.compile_coding_voice_instructions("sebile")
        self.assertIn("# IDENTITY: Sebile", persona)
        self.assertIn("<mood", persona)
        self.assertIn("# CODING ASSISTANT DIRECTIVE", persona)

        captured_messages: list[list[dict]] = []

        class _MockLocalHandler(BaseHTTPRequestHandler):
            requests = 0

            def log_message(self, fmt, *a):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_messages.append(body.get("messages", []))
                type(self).requests += 1
                if type(self).requests == 1:
                    reply = (
                        "<function=terminal>\n"
                        "<parameter=command>pwd</parameter>\n"
                        "</function>"
                    )
                else:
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
                self.assertIn("<function=terminal>", user_text)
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
                    for index in range(5):
                        ev = mock.MagicMock(spec=ActionEvent)
                        ev.action = {"pattern": f"candle_{index}"}
                        ev.tool_call_id = f"tc_{index}"
                        ev.id = f"ev_{index}"
                        ev.tool_name = "grep"
                        ev.llm_response_id = f"llm_{index}"
                        cb(ev)
                        obs = mock.MagicMock(spec=ObservationEvent)
                        obs.tool_call_id = f"tc_{index}"
                        obs.action_id = f"tc_{index}"
                        obs.id = f"obs_{index}"
                        obs.tool_name = "grep"
                        obs.observation = GrepObservation.from_text(
                            "match",
                            matches=[],
                            pattern=f"candle_{index}",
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
            # The intent chain replaced step limits: with an unlimited budget
            # (max_iterations <= 0) no wrap-up fires, so the nudge alone drives
            # the re-run and `finish` ends the turn with its own message.
            final_text, pairs = openhands_harness.run_coding_turn(
                "Inspect candles in the Menorah",
                tool_band="coding",
                max_iterations=0,
            )

        self.assertEqual(run_calls, 2)
        self.assertEqual(len(sent_messages), 2)
        self.assertIn("without calling `finish`", sent_messages[1])
        self.assertNotIn("Hard step limit reached", "\n".join(sent_messages))
        self.assertEqual(final_text, "Restored the candles to the Menorah and verified world.opak.")
        self.assertEqual(len(pairs), 10)

    def test_run_coding_turn_recovers_context_overflow_once(self) -> None:
        from openhands.sdk.conversation.state import ConversationExecutionStatus

        sent_messages: list[str] = []
        condensed = 0

        class _FakeState:
            def __init__(self) -> None:
                self.execution_status = ConversationExecutionStatus.IDLE
                self.events: list = []

            def walk_back(self):
                return reversed(self.events)

        class _FakeConv:
            def __init__(self, **kwargs) -> None:
                self.state = _FakeState()
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 20)
                self.run_calls = 0

            def set_confirmation_policy(self, _policy) -> None:
                pass

            def send_message(self, message: str) -> None:
                sent_messages.append(message)

            def condense(self) -> None:
                nonlocal condensed
                condensed += 1

            def close(self) -> None:
                pass

            def run(self) -> None:
                self.run_calls += 1
                if self.run_calls == 1:
                    self.state.execution_status = ConversationExecutionStatus.ERROR
                    raise RuntimeError("prompt is too long for the maximum input context length")
                self.state.execution_status = ConversationExecutionStatus.FINISHED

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
            mock.patch.object(openhands_harness, "get_agent_final_response", return_value="Context recovered."),
        ):
            final_text, pairs = openhands_harness.run_coding_turn(
                "Summarize the current parser design",
                tool_band="coding",
                max_iterations=10,
            )

        self.assertEqual(final_text, "Context recovered.")
        self.assertEqual(pairs, [])
        self.assertEqual(condensed, 1)
        self.assertTrue(
            any("Context overflow recovery completed" in message for message in sent_messages)
        )

    def test_implementation_objective_cannot_finish_without_workspace_change(self) -> None:
        from openhands.sdk.conversation.state import ConversationExecutionStatus

        sent_messages: list[str] = []

        class _FakeState:
            def __init__(self) -> None:
                self.execution_status = ConversationExecutionStatus.IDLE
                self.events: list = []

            def walk_back(self):
                return reversed(self.events)

        class _FakeConv:
            def __init__(self, **kwargs) -> None:
                self.state = _FakeState()
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 20)
                self.run_calls = 0

            def set_confirmation_policy(self, _policy) -> None:
                pass

            def send_message(self, message: str) -> None:
                sent_messages.append(message)

            def close(self) -> None:
                pass

            def run(self) -> None:
                self.run_calls += 1
                self.state.execution_status = ConversationExecutionStatus.FINISHED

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
            mock.patch.object(
                openhands_harness,
                "get_agent_final_response",
                return_value="Everything is already correct.",
            ),
        ):
            final_text, pairs = openhands_harness.run_coding_turn(
                "Continue",
                coding_meta={
                    "last_coding_turn": {
                        "objective": "Improve friendly_sandbox.rhai",
                        "technical_summary": "Inspected the script and identified the next edit.",
                    }
                },
                prior_coding_turn=True,
                is_revision_turn=True,
                tool_band="coding",
                max_iterations=10,
            )

        self.assertEqual(pairs, [])
        self.assertIn("without a required workspace change", final_text)
        self.assertTrue(
            any("no edit or mutating command was observed" in message for message in sent_messages)
        )
    def test_preflight_conversational_verdict_overrides_mutation_keywords(self) -> None:
        from openhands.sdk.conversation.state import ConversationExecutionStatus

        sent_messages: list[str] = []

        class _FakeState:
            def __init__(self) -> None:
                self.execution_status = ConversationExecutionStatus.IDLE
                self.events: list = []

            def walk_back(self):
                return reversed(self.events)

        class _FakeConv:
            def __init__(self, **kwargs) -> None:
                self.state = _FakeState()
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 20)
                self.run_calls = 0

            def set_confirmation_policy(self, _policy) -> None:
                pass

            def send_message(self, message: str) -> None:
                sent_messages.append(message)

            def close(self) -> None:
                pass

            def run(self) -> None:
                self.run_calls += 1
                self.state.execution_status = ConversationExecutionStatus.FINISHED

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
            mock.patch.object(
                openhands_harness,
                "get_agent_final_response",
                return_value="That fix landed last turn — the workspace is already correct.",
            ),
        ):
            final_text, pairs = openhands_harness.run_coding_turn(
                "Fix the bug in friendly_sandbox.rhai and update the tests, please",
                coding_meta={
                    "last_coding_turn": {
                        "objective": "Improve friendly_sandbox.rhai",
                        "technical_summary": "Inspected the script and identified the next edit.",
                    },
                    "coding_preflight": {"implementation_required": False},
                },
                prior_coding_turn=True,
                is_revision_turn=True,
                tool_band="coding",
                max_iterations=10,
            )

        self.assertEqual(pairs, [])
        self.assertIn("already correct", final_text)
        self.assertFalse(
            any("no edit or mutating command was observed" in message for message in sent_messages)
        )

    def test_run_coding_turn_interrupts_repeated_no_tool_model_turns(self) -> None:
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent, MessageEvent, ObservationEvent
        from openhands.tools.grep.definition import GrepObservation

        sent_messages: list[str] = []
        run_calls = 0

        class _FakeState:
            def __init__(self) -> None:
                self.execution_status = ConversationExecutionStatus.IDLE
                self.events: list = []

            def walk_back(self):
                return reversed(self.events)

        class _FakeConv:
            def __init__(self, **kwargs) -> None:
                self._callback = kwargs["callbacks"][0]
                self.state = _FakeState()
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 20)

            def set_confirmation_policy(self, _policy) -> None:
                pass

            def send_message(self, msg: str) -> None:
                sent_messages.append(msg)

            def pause(self) -> None:
                self.state.execution_status = ConversationExecutionStatus.PAUSED

            def close(self) -> None:
                pass

            def run(self) -> None:
                nonlocal run_calls
                run_calls += 1
                if run_calls == 1:
                    action = mock.MagicMock(spec=ActionEvent)
                    action.action = {"pattern": "candle"}
                    action.tool_call_id = "grep_1"
                    action.id = "action_1"
                    action.tool_name = "grep"
                    action.llm_response_id = "tool_turn"
                    self._callback(action)
                    observation = mock.MagicMock(spec=ObservationEvent)
                    observation.tool_call_id = "grep_1"
                    observation.action_id = "action_1"
                    observation.id = "observation_1"
                    observation.tool_name = "grep"
                    observation.observation = GrepObservation.from_text(
                        "match",
                        matches=[],
                        pattern="candle",
                        search_path=".",
                    )
                    self._callback(observation)
                    replacement = mock.MagicMock(spec=ActionEvent)
                    replacement.action = {"pattern": "new_candle_path"}
                    replacement.tool_call_id = "grep_1"
                    replacement.id = "action_2"
                    replacement.tool_name = "grep"
                    replacement.llm_response_id = "tool_turn_2"
                    self._callback(replacement)
                    replacement_observation = mock.MagicMock(spec=ObservationEvent)
                    replacement_observation.tool_call_id = "grep_1"
                    replacement_observation.action_id = "action_2"
                    replacement_observation.id = "observation_2"
                    replacement_observation.tool_name = "grep"
                    replacement_observation.observation = GrepObservation.from_text(
                        "new match",
                        matches=[],
                        pattern="new_candle_path",
                        search_path=".",
                    )
                    self._callback(replacement_observation)
                    for index in range(4):
                        message = mock.MagicMock(spec=MessageEvent)
                        message.source = "agent"
                        message.id = f"message_{index}"
                        message.llm_response_id = f"text_turn_{index}"
                        self._callback(message)
                    return
                finish = mock.MagicMock(spec=ActionEvent)
                finish.action = {"message": "Done."}
                finish.tool_call_id = "finish_1"
                finish.id = "finish_action"
                finish.tool_name = "finish"
                finish.llm_response_id = "finish_turn"
                self._callback(finish)
                self.state.execution_status = ConversationExecutionStatus.FINISHED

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
            final_text, pairs = openhands_harness.run_coding_turn(
                "Find and inspect candle code",
                tool_band="coding",
                max_iterations=20,
            )

        self.assertEqual(run_calls, 2)
        self.assertTrue(
            any("four model turns without a tool call" in message for message in sent_messages)
        )
        self.assertEqual(final_text, "Done.")
        self.assertEqual(len(pairs), 4)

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
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._filter_story_mode_matches = lambda m, t, sp: (m, t)
        runner._ensure_images_are_embedded = lambda t: t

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
            mock.patch("sanctuary.core.openhands_harness._set_session_harness_state") as state_updates,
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

        # Continuation path runs above the preflight builder, so it must not
        # re-emit any preflight-phase states for this session.
        self.assertFalse(
            any(
                call.kwargs.get("phase") == "preflight"
                or call.kwargs.get("detail") == "Checklist complete."
                for call in state_updates.call_args_list
                if call.args and call.args[0] == "s_cont"
            )
        )
        self.assertEqual(len(captured_oh), 1)
        inst = captured_oh[0]["instruction"]
        self.assertEqual(captured_oh[0]["tool_band"], "coding")
        self.assertEqual(captured_oh[0]["program_id"], "sebile")
        self.assertTrue(captured_oh[0]["is_continuation"])
        self.assertIn("Can we restore the candles to the Menorah?", captured_oh[0]["conversation_history"][-3]["text"])
        self.assertIn("pattern", captured_oh[0]["conversation_history"][-2]["tool_calls"][0]["args"])
        patterns = [
            str(call.get("args", {}).get("pattern", ""))
            for call in captured_oh[0]["conversation_history"][-2]["tool_calls"]
            if isinstance(call, dict)
        ]
        self.assertIn("candle_6", patterns)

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
                is_plan_turn=True,
                followup_instruction="FOLLOWUP_1",
            )
            t2, _ = openhands_harness.run_coding_turn(
                "BIG_SECOND_PROMPT_WITH_DUP_HISTORY",
                session_id="s_reuse",
                tool_band="coding",
                is_plan_turn=True,
                followup_instruction="REVISION_ONLY",
                is_revision_turn=True,
            )
            self.assertEqual(t1, "Done.")
            self.assertEqual(t2, "Done.")
            self.assertEqual(len(constructed), 1)
            self.assertEqual(
                sent_per_conv,
                [
                    "=== WORKING HANDOFF ===\n"
                    "ORIGINAL GOAL: BIG_INITIAL_PROMPT\n\n"
                    "Current request:\n"
                    "BIG_INITIAL_PROMPT",
                    "REVISION_ONLY",
                ],
            )
            self.assertEqual(closed_count, 0)
            self.assertEqual(openhands_harness.clear_cached_conversations(), 1)
            self.assertEqual(closed_count, 1)

    def test_record_last_coding_turn_and_runner_technical_summary_handoff(self) -> None:
        from sanctuary.core.plan_state import record_last_coding_turn

        meta: dict = {}
        record_last_coding_turn(
            meta,
            objective="Restore the Oasis menorah.",
            latest_direction="Widen the base.",
            technical_summary="Updated sculpt_menorah.py line 135 and compiled world.opak.",
            edited_files=["data/oasis/dcc_staging/objects/sculpt_menorah.py"],
            read_files=["packages/oasis/forge3d.py"],
        )
        lct = meta["last_coding_turn"]
        self.assertEqual(lct["objective"], "Restore the Oasis menorah.")
        self.assertEqual(lct["latest_direction"], "Widen the base.")
        self.assertIn("data/oasis/dcc_staging/objects/sculpt_menorah.py", lct["edited_files"])
        self.assertIn("Updated sculpt_menorah.py line 135", lct["technical_summary"])

        cumulative_meta = {
            "last_coding_turn": {
                **meta["last_coding_turn"],
                "edited_files": list(meta["last_coding_turn"]["edited_files"]),
                "read_files": list(meta["last_coding_turn"]["read_files"]),
            }
        }
        record_last_coding_turn(
            cumulative_meta,
            objective="Restore the Oasis menorah.",
            latest_direction="Verify the wider base.",
            technical_summary="Verified the widened base.",
            edited_files=["data/oasis/dcc_staging/objects/sculpt_base.py"],
            read_files=["packages/oasis/game_state.rs"],
        )
        cum_lct = cumulative_meta["last_coding_turn"]
        self.assertIn("data/oasis/dcc_staging/objects/sculpt_menorah.py", cum_lct["edited_files"])
        self.assertIn("data/oasis/dcc_staging/objects/sculpt_base.py", cum_lct["edited_files"])
        self.assertIn("packages/oasis/forge3d.py", cum_lct["read_files"])
        self.assertIn("packages/oasis/game_state.rs", cum_lct["read_files"])
        self.assertIn("Verified the widened base.", cum_lct["technical_summary"])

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
        runner._load_temperature_setting = lambda: 0.2
        runner._sanitize_thinking_tags = lambda t: t or ""
        runner._filter_story_mode_matches = lambda m, t, sp: (m, t)
        runner._ensure_images_are_embedded = lambda t: t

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
        self.assertEqual(captured_oh[0]["instruction"], "Make the base slightly wider.")
        self.assertIn(
            "Edited sculpt_menorah.py L135 and ran compile_world.",
            captured_oh[0]["conversation_history"][-2]["technical_summary"],
        )
        self.assertIn(
            "Updated sculpt_menorah.py line 135 and compiled world.opak.",
            captured_oh[0]["coding_meta"]["last_coding_turn"]["technical_summary"],
        )

        report = "I had to stop after reaching the step limit. I did not complete a workspace edit."

        def _interrupted_run(instruction: str, **kwargs):
            kwargs["checkpoint_sink"]["run_report"] = {"user_report": report}
            return report, []

        self._final_mock.reset_mock()
        with (
            mock.patch("sanctuary.core.v1_client.get_v1_settings", return_value={"routing_policy": "auto", "api_key": "sk-test"}),
            mock.patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch("sanctuary.core.openhands_harness.run_turn", side_effect=_interrupted_run),
        ):
            result, _, _ = asyncio.run(
                runner._execute_local_llm_loop(
                    session_id="s_tech", adapter=_StubAdapter(), model="",
                    inversion_directive="", rag_context="",
                    new_message_text="Make the base slightly wider.", invocation_id="inv_stop",
                )
            )
        self.assertEqual(result, report)
        self._final_mock.assert_not_awaited()

    def test_persona_coding_preflight_is_validated_and_drives_handoff(self) -> None:
        parsed = BaseProgramRunner._parse_coding_preflight(
            json.dumps({
                "objective": "Improve friendly_sandbox.rhai",
                "latest_direction": "Continue with the implementation plan.",
                "completed": "Mapped script_vm.rs and reviewed sebile_mind.rhai.",
                "next_action": "Edit friendly_sandbox.rhai to support dynamic roaming.",
                "checklist": [
                    "Confirm the ctx API",
                    "Edit friendly_sandbox.rhai",
                    "Run the focused tests",
                ],
                "constraints": ["Preserve existing ctx API", "No unrelated audit"],
                "files": ["packages/oasis/plugins/core.oesm/scripts/friendly_sandbox.rhai"],
                "implementation_required": True,
            })
        )
        self.assertIsNotNone(parsed)
        initial, followup = openhands_harness._compile_turn_input(
            "Continue.",
            history=[],
            coding=True,
            continuation=True,
            memory_context="Sebile prefers direct action.",
            turn_directive="",
            prior_coding_turn=True,
            coding_meta={
                "coding_preflight": parsed,
                "last_coding_turn": {
                    "objective": "Inspect the pipeline.",
                    "latest_direction": "Continue.",
                    "technical_summary": "Both pipeline files verified.",
                },
            },
            prefetched_results=[],
            visual_context="",
            matched_skill_context="",
        )
        self.assertIn("ORIGINAL GOAL: Improve friendly_sandbox.rhai", initial)
        self.assertIn("CONSTRAINTS: Preserve existing ctx API | No unrelated audit", initial)
        self.assertIn("FILES: packages/oasis/plugins/core.oesm/scripts/friendly_sandbox.rhai", initial)
        self.assertIn("NEXT ACTION: Edit friendly_sandbox.rhai", initial)
        self.assertIn("CHECKLIST: Confirm the ctx API", initial)
        self.assertIn("RESUME:", followup)
        self.assertNotIn("ORIGINAL GOAL: Inspect the pipeline.", initial)
        self.assertNotIn("PROGRESS: Both pipeline files verified.", initial)
        self.assertIsNone(
            BaseProgramRunner._parse_coding_preflight('{"objective":"missing fields"}')
        )
        self.assertEqual(
            BaseProgramRunner._parse_coding_preflight(
                "<think>I should preserve the goal.</think>\n"
                + json.dumps(parsed)
            ),
            parsed,
        )
        with_list = json.loads(json.dumps(parsed))
        with_list["completed"] = ["Mapped script_vm.rs", "Reviewed sebile_mind.rhai"]
        self.assertEqual(
            BaseProgramRunner._parse_coding_preflight(json.dumps(with_list))[
                "completed"
            ],
            "Mapped script_vm.rs; Reviewed sebile_mind.rhai",
        )

    def test_persona_coding_preflight_falls_back_to_local_after_cloud_failure(self) -> None:
        build_preflight = self._preflight_patcher.temp_original
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        runner._post_llm_request = AsyncMock()
        payload = {
            "objective": "Improve friendly_sandbox.rhai",
            "latest_direction": "Continue with implementation.",
            "completed": "Mapped the script context.",
            "next_action": "Edit friendly_sandbox.rhai.",
            "checklist": ["Edit the script", "Run the focused test"],
            "constraints": ["No unrelated audit"],
            "files": ["packages/oasis/plugins/core.oesm/scripts/friendly_sandbox.rhai"],
            "implementation_required": True,
        }
        response = mock.Mock(
            status_code=200,
            json=mock.Mock(return_value={
                "choices": [{"message": {"content": json.dumps(payload)}}],
            }),
        )
        runner._post_llm_request.return_value = response

        def fail_cloud(*args, **kwargs):
            self.assertEqual(kwargs["model"], "cloud-fast")
            with tools_mod.session_tool_calls_lock:
                self.assertEqual(tools_mod.session_harness_states["fallback_preflight"]["model"], "cloud-fast")
            raise RuntimeError("HTTP 401 Unauthorized")

        with (
            mock.patch(
                "sanctuary.core.program_config.compile_runtime_instructions",
                return_value="full persona",
            ),
            mock.patch(
                "sanctuary.core.v1_client.chat_completion_step",
                side_effect=fail_cloud,
            ),
            mock.patch("sanctuary.core.v1_client.resolve_v1_tier_model", return_value="cloud-fast"),
            mock.patch.object(
                openhands_harness, "_set_session_harness_state",
                wraps=openhands_harness._set_session_harness_state,
            ) as state_updates,
        ):
            result = asyncio.run(
                build_preflight(
                    runner,
                    session_id="fallback_preflight",
                    history=[
                        {"role": "user", "text": "Improve friendly_sandbox.rhai."},
                        {"role": "program", "text": "I have a plan."},
                        {"role": "user", "text": "Continue."},
                    ],
                    memory_context="Sebile acts directly.",
                    active_model="glm-5.3-flash",
                    use_local=False,
                )
            )

        self.assertEqual(result, payload)
        self.assertTrue(runner._post_llm_request.awaited)
        self.assertEqual(
            runner._post_llm_request.await_args.kwargs["session_id"],
            "fallback_preflight",
        )
        local_model = runner._post_llm_request.await_args.args[1].get("model")
        self.assertNotEqual(
            local_model,
            "glm-5.3-flash",
        )
        self.assertEqual(
            runner._post_llm_request.await_args.args[1]["response_format"],
            {"type": "json_object"},
        )
        state = tools_mod.session_harness_states["fallback_preflight"]
        self.assertEqual(state["state"], "starting")
        self.assertEqual(state["phase"], "preflight")
        self.assertEqual(state["detail"], "Checklist complete.")
        self.assertEqual(
            [call.kwargs["detail"] for call in state_updates.call_args_list],
            ["Planning on cloud.", "Cloud unavailable. Planning locally.", "Checklist complete."],
        )

    def test_persona_coding_preflight_repairs_invalid_local_json(self) -> None:
        build_preflight = self._preflight_patcher.temp_original
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        payload = {
            "objective": "Improve friendly_sandbox.rhai",
            "latest_direction": "Continue with implementation.",
            "completed": "",
            "next_action": "Edit friendly_sandbox.rhai.",
            "checklist": ["Edit the script", "Run tests"],
            "constraints": [],
            "files": [],
            "implementation_required": True,
        }
        runner._post_llm_request = AsyncMock(side_effect=[
            mock.Mock(
                status_code=200,
                json=mock.Mock(return_value={
                    "choices": [{"message": {"content": "I will improve the script."}}],
                }),
            ),
            mock.Mock(
                status_code=200,
                json=mock.Mock(return_value={
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                }),
            ),
        ])

        with (
            mock.patch(
                "sanctuary.core.program_config.compile_runtime_instructions",
                return_value="full persona",
            ),
            mock.patch.object(
                openhands_harness, "_set_session_harness_state",
                wraps=openhands_harness._set_session_harness_state,
            ) as state_updates,
        ):
            result = asyncio.run(
                build_preflight(
                    runner,
                    session_id="repair_preflight",
                    history=[{"role": "user", "text": "Continue."}],
                    memory_context="Continue the script implementation.",
                    active_model="local-llm",
                    use_local=True,
                )
            )

        self.assertEqual(result, payload)
        self.assertEqual(runner._post_llm_request.await_count, 2)
        self.assertEqual(
            [call.kwargs["detail"] for call in state_updates.call_args_list],
            ["Planning locally.", "Formatting checklist.", "Checklist complete."],
        )

    def test_coding_final_uses_full_persona_without_changing_facts(self) -> None:
        build_final = self._final_patcher.temp_original
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        runner._sanitize_thinking_tags = lambda text: text
        runner._post_llm_request = AsyncMock()
        runner._post_llm_request.return_value = mock.Mock(
            status_code=200,
            json=mock.Mock(return_value={
                "choices": [{
                    "message": {
                        "content": (
                            "*settles her wings* I updated friendly_sandbox.rhai "
                            "and all 17 Oasis tests passed."
                        )
                    }
                }]
            }),
        )
        with mock.patch(
            "sanctuary.core.program_config.compile_runtime_instructions",
            return_value="full persona prompt",
        ) as compile_persona:
            rendered = asyncio.run(
                build_final(
                    runner,
                    session_id="persona_final",
                    technical_summary=(
                        "Updated friendly_sandbox.rhai. "
                        "Verification: 17 Oasis tests passed."
                    ),
                    history=[
                        {"id": "usr_1", "role": "user", "text": "Improve the script."},
                    ],
                    memory_context="Sebile speaks warmly and acts directly.",
                    active_model="glm-5.3-flash",
                )
            )

        compile_persona.assert_called_once_with("sebile", coding=False)
        self.assertIn("*settles her wings*", rendered)
        payload = runner._post_llm_request.await_args.args[1]
        self.assertEqual(payload["messages"][0]["content"], "full persona prompt")
        self.assertIn("Do not invent work or claim success", payload["messages"][1]["content"])
        self.assertNotEqual(payload.get("model"), "glm-5.3-flash")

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
