"""Verification suite for TransmissionController gear-shifting, cloud tool history, and clean-room Sebile coding."""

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
os.environ.pop("AUTH_USER", None)
os.environ.pop("AUTH_PASS", None)

import dotenv

dotenv.load_dotenv = lambda *a, **kw: False

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "packages"))

from sanctuary.adapters.history_adapters import OsHistoryAdapter  # noqa: E402
from sanctuary.core.transmission import TransmissionController, has_explicit_local_path  # noqa: E402
from sanctuary.tools import tools as tools_mod  # noqa: E402
from sanctuary.utils import utils as utils_mod  # noqa: E402
from sebile import runner as sebile_runner  # noqa: E402
from sebile.runner import BaseProgramRunner, _has_prior_coding_turn, _has_prior_turn_tool_error  # noqa: E402
from sebile.types import ProgramPayload, RunResult  # noqa: E402
from shell import v1_client  # noqa: E402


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
                    "sebile_model": "glm-5.3",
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

    def test_gear_shifts_keep_coding_primary_for_coding_and_casual(self) -> None:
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

        from sebile.skill_retriever import retrieve_matched_skill_records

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
                        {"id": "p1", "role": "program", "text": 'Let me check.\n[list_tools(topic="in-process coding")]'},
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

        from sebile import tools as coding_tools

        runner_src = (SANCTUARY_DIR.parent / "sebile" / "runner.py").read_text(encoding="utf-8")
        self.assertNotIn("_extract_tool_calls", runner_src)
        self.assertNotIn("_execute_emulated_tool", runner_src)
        self.assertFalse(hasattr(coding_tools, "WEB_BAND_SCHEMAS"))

    def test_cloud_gear_history_budget_preserves_large_file_reads(self):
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

    def test_turn_directive_updates_across_iterations_without_stale_cache(self):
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

    def test_xml_tool_call_extraction_truncation_and_prior_turn_recovery(self):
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

    def test_explicit_local_path_engages_coding_and_followup(self):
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


class TestRunnerEndToEndInProcessSebile(unittest.TestCase):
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
        sebile_runner._set_session_harness_state(session_id, "starting", phase="preflight", model="")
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
                mock.patch("sebile.runner.get_http_client", return_value=client),
            ):
                asyncio.run(runner._post_llm_request("http://local", {}, {}, session_id=session_id))
            self.assertEqual(seen, ["loaded-model"])
        finally:
            with tools_mod.session_tool_calls_lock:
                tools_mod.session_harness_states.pop(session_id, None)

    def test_in_process_sebile_coding_loop_via_mock_v1(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="runner_sb_e2e_"))
        target = tmp / "hello.py"
        target.write_text("GREETING = 'old'\n", encoding="utf-8")
        seen_payloads: list[dict] = []

        class MockCloudHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                if self.path == "/v1/models":
                    raw = json.dumps({"data": [{"id": "glm-5.3", "context_length": 1000000, "max_output_tokens": 65536, "supported_parameters": ["reasoning_effort"]}]}).encode("utf-8")
                    self.send_response(200)
                else:
                    raw = b"{}"
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_payloads.append(body)
                step = len(seen_payloads)
                if step == 1:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call_0",
                            "type": "function",
                            "function": {"name": "start_coding", "arguments": json.dumps({"goal": "Fix GREETING in hello.py"})},
                        }],
                    }
                    finish_reason = "tool_calls"
                elif step == 2:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": json.dumps({"path": str(target)})},
                        }],
                    }
                    finish_reason = "tool_calls"
                elif step == 3:
                    patch_str = "--- a/hello.py\n+++ b/hello.py\n@@ -1,1 +1,1 @@\n-GREETING = 'old'\n+GREETING = 'new'\n"
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call_2",
                            "type": "function",
                            "function": {"name": "apply_patch", "arguments": json.dumps({"patch": patch_str})},
                        }],
                    }
                    finish_reason = "tool_calls"
                elif step == 4:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call_3",
                            "type": "function",
                            "function": {"name": "run_command", "arguments": json.dumps({"command": "python -c \"import hello; assert hello.GREETING == 'new'\""})},
                        }],
                    }
                    finish_reason = "tool_calls"
                elif step == 5:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call_4",
                            "type": "function",
                            "function": {"name": "end_coding", "arguments": json.dumps({"summary": "Updated hello.py and verified GREETING == 'new'."})},
                        }],
                    }
                    finish_reason = "tool_calls"
                else:
                    msg = {
                        "role": "assistant",
                        "content": "Updated hello.py and verified GREETING == 'new'.",
                    }
                    finish_reason = "stop"

                raw = json.dumps({
                    "id": f"cmpl-{step}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": finish_reason, "message": msg}],
                    "usage": {"total_tokens": 50},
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
                "sebile_model": "glm-5.3",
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

            def get_openai_messages(self, sys_inst, rag_context, memory_context="", turn_directive="", cloud_gear=False, coding_mode=False):
                return [{"role": "system", "content": sys_inst}, {"role": "user", "content": f"{turn_directive}\n\nFix GREETING in hello.py".strip()}]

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
                mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(tmp), "", "")),
                mock.patch.object(tools_mod, "get_project_folders", return_value=[str(tmp)]),
                mock.patch.object(v1_client, "list_v1_models", return_value={"ok": True, "models": ["glm-5.3"]}),
                mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
                mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.9, "casual": 0.1}),
                mock.patch("sanctuary.core.banned_words.replace_banned_words_async", new=mock.AsyncMock(side_effect=lambda text, **kw: text)),
            ):
                v1_client.clear_quota_cooldown()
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
                self.assertEqual(seen_payloads[0]["model"], "glm-5.3")
                self.assertEqual(seen_payloads[0].get("reasoning_effort"), "medium")
                tool_names = [tc["name"] for tc in all_tcs if tc.get("type") == "call"]
                self.assertEqual(
                    tool_names,
                    [
                        "sebile:start_coding",
                        "sebile:read_file",
                        "sebile:apply_patch",
                        "sebile:run_command",
                        "sebile:end_coding",
                    ],
                )
                step1_tools = {t["function"]["name"] for t in (seen_payloads[0].get("tools") or [])}
                step2_tools = {t["function"]["name"] for t in (seen_payloads[1].get("tools") or [])}
                step6_tools = {t["function"]["name"] for t in (seen_payloads[5].get("tools") or [])}
                self.assertIn("start_coding", step1_tools)
                self.assertNotIn("read_file", step1_tools)
                self.assertIn("read_file", step2_tools)
                self.assertIn("end_coding", step2_tools)
                self.assertNotIn("start_coding", step2_tools)
                self.assertNotIn("read_file", step6_tools)
                start_resp = json.loads(
                    next(tc["response"] for tc in all_tcs if tc.get("type") == "response" and tc.get("name") == "sebile:start_coding")
                )
                self.assertEqual(start_resp["context_window_tokens"], 1_000_000)
                cmd_resp = next(tc["response"] for tc in all_tcs if tc.get("type") == "response" and tc.get("name") == "sebile:run_command")
                self.assertIn("[exit=0]", cmd_resp)
                user_msgs = [str(m.get("content") or "") for m in seen_payloads[0]["messages"] if m.get("role") == "user"]
                self.assertFalse(any("# WORKSPACE AGENTS.MD" in u for u in user_msgs))
                sys_msgs = "\n".join(str(m.get("content") or "") for m in seen_payloads[0]["messages"] if m.get("role") == "system")
                self.assertIn("You are Sebile.", sys_msgs)
                self.assertIn("# CODING MODE", "\n".join(user_msgs))
        finally:
            v1_client.clear_quota_cooldown()
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_prior_coding_turn_keeps_followup_in_coding_until_casual_pivot(self):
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
                        "name": "sebile:read_file",
                        "args": {"path": "web/app/composeModal.js"},
                    }
                ],
            },
            {"id": "usr_2", "role": "user", "text": "Yes, let's resize for Bluesky and use that for everything."},
        ]
        self.assertTrue(_has_prior_coding_turn(history))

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

    def test_vault_locked_coding_fails_closed_without_calling_local_llm(self):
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
            mock.patch("shell.v1_client.v1_unavailable_reason", return_value="vault locked: unlock the Sanctuary Vault to use Cloud /v1"),
            mock.patch("shell.v1_client.get_v1_settings", return_value={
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

    def test_cloud_to_local_downshift_on_500_coding(self):
        runner, adapter = self._make_stub_runner("s_downshift_sb", "Fix bug in app.py")
        seen_tiers: list[str] = []

        def _fake_run(payload, task, workdir, **kwargs):
            seen_tiers.append(payload.model_tier)
            if payload.model_tier != "local":
                return RunResult(
                    status="failed",
                    error="HTTP 500 Connection error.",
                    program_id=payload.id,
                )
            return RunResult(status="completed", summary="*taps the console* Done.", program_id=payload.id)

        with (
            mock.patch("shell.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch("shell.v1_client.list_v1_models", return_value={"ok": True, "models": ["glm-5.3"]}),
            mock.patch("shell.v1_client.get_v1_settings", return_value={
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
            mock.patch.object(sebile_runner, "run_program", side_effect=_fake_run),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_downshift_sb", adapter, "local-llm", "", "", "Fix bug in app.py", "inv_1")
            )
            self.assertEqual(len(seen_tiers), 2)
            self.assertIn(seen_tiers[0], ("fast", "deep"))
            self.assertEqual(seen_tiers[1], "local")
            self.assertEqual(final_text, "*taps the console* Done.")

    def test_cloud_to_local_shift_on_422_budget_exceeded_mid_run(self):
        import requests

        resp = requests.Response()
        resp.status_code = 422
        resp._content = (
            b'{"error":{"message":"Budget has been exceeded! Team=6c5aaba6 '
            b'Current cost: 100.05, Max budget: 100.0.","type":"budget_exceeded","code":"422"}}'
        )
        v1_client.clear_quota_cooldown()
        try:
            with self.assertRaises(v1_client.V1QuotaError):
                v1_client._check_quota_or_budget(resp, "sk-test-422")
            self.assertTrue(v1_client.is_quota_exhausted("sk-test-422"))
        finally:
            v1_client.clear_quota_cooldown()

        runner, adapter = self._make_stub_runner("s_422_shift", "Fix bug in app.py")
        seen_tiers: list[str] = []

        def _fake_run(payload, task, workdir, **kwargs):
            seen_tiers.append(payload.model_tier)
            if payload.model_tier != "local":
                return RunResult(
                    status="failed",
                    error=(
                        'RuntimeError: POST https://inference.coop HTTP 422 '
                        '(model=greenpt/kimi-k3.1-pro): {"error":{"message":"Budget has been exceeded! '
                        'You can add credit packs at https://opencollective.com",'
                        '"type":"budget_exceeded","code":"422"}}'
                    ),
                    tool_calls=[{"id": "tc_1", "name": "read_file", "args": {"path": "app.py"}, "output": "ok"}],
                    program_id=payload.id,
                )
            return RunResult(status="completed", summary="*nods* Switched to local and fixed it.", program_id=payload.id)

        v1_client.clear_quota_cooldown()
        try:
            with (
                mock.patch("shell.v1_client.list_v1_models", return_value={"ok": True, "models": ["glm-5.3"]}),
                mock.patch("shell.v1_client.get_v1_settings", return_value={
                    "api_key": "sk-test-422",
                    "key_unavailable_reason": "",
                    "base_url": "https://inference.coop",
                    "provider": "greenpt",
                    "routing_policy": "auto",
                    "fast_model": "gpt-oss-120b",
                    "private_model": "gpt-oss-120b",
                    "vision_model": "",
                }),
                mock.patch("sanctuary.core.program_config.is_story_mode", return_value=False),
                mock.patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"coding_intent": 0.9, "casual": 0.1}),
                mock.patch.object(sebile_runner, "run_program", side_effect=_fake_run),
            ):
                final_text, all_tcs, _ = asyncio.run(
                    runner._execute_local_llm_loop("s_422_shift", adapter, "local-llm", "", "", "Fix bug in app.py", "inv_1")
                )
                self.assertEqual(seen_tiers[0], "deep")
                self.assertEqual(seen_tiers[1], "local")
                self.assertEqual(final_text, "*nods* Switched to local and fixed it.")
                self.assertTrue(any(tc.get("name") == "sebile:read_file" for tc in all_tcs))
                self.assertIn("402", v1_client.v1_unavailable_reason())
        finally:
            v1_client.clear_quota_cooldown()

    def test_local_context_compaction_and_exceed_context_recovery(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx_recover_"))
        try:
            calls: list[int] = []

            def _fake_step(messages, **kwargs):
                total_chars = sum(len(str(m.get("content") or "")) for m in messages)
                calls.append(total_chars)
                if len(calls) == 1:
                    return {
                        "content": "",
                        "tool_calls": [{"id": "tc_big", "name": "read_file", "args": {"path": "big.rs"}}],
                        "usage": {"prompt_tokens": 2000, "total_tokens": 2100},
                    }
                if len(calls) == 2:
                    raise RuntimeError(
                        'POST http://127.0.0 HTTP 400: '
                        '{"error":{"code":400,"message":"request (19154 tokens) exceeds the available context size (16384 tokens)",'
                        '"type":"exceed_context_size_error","n_prompt_tokens":19154,"n_ctx":16384}}'
                    )
                return {
                    "content": "Recovered after compacting local context.",
                    "tool_calls": [],
                    "usage": {"prompt_tokens": 6000, "total_tokens": 6100},
                }

            payload = ProgramPayload(
                id="sebile",
                persona_prompt="You are Sebile.",
                model_tier="local",
                allowed_tools=["read_file"],
                max_iterations=4,
            )
            with (
                mock.patch("shell.v1_client.chat_completion_step", side_effect=_fake_step),
                mock.patch.object(sebile_runner, "_resolve_working_model_and_context", return_value=("local-qwen", 16384)),
                mock.patch.object(sebile_runner, "execute_tool", return_value={"ok": True, "output": "fn main() {}\n" * 1800}),
            ):
                res = sebile_runner.run_program(
                    payload,
                    "Inspect big.rs",
                    tmp,
                    session_id="ctx_recover_sess",
                    base_url="http://127.0.0",
                    scratch_dir=tmp / "scratch",
                )
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.summary, "Recovered after compacting local context.")
            self.assertEqual(len(calls), 3)
            self.assertLess(calls[2], calls[1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_casual_turns_are_governed_by_harness_offline(self):
        from sanctuary.core.transmission import ShiftDecision

        runner, adapter = self._make_stub_runner("s_casual_harness", "Hey Sebile")
        captured: dict = {}

        def _fake_run(payload, task, workdir, **kwargs):
            captured["payload"] = payload
            return RunResult(status="completed", summary="*smiles* I am here.", program_id=payload.id)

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
            mock.patch("shell.v1_client.v1_unavailable_reason", return_value="routing_policy=local_only"),
            mock.patch("shell.v1_client.get_v1_settings", return_value={"routing_policy": "local_only", "api_key": "", "base_url": ""}),
            mock.patch.object(sebile_runner, "run_program", side_effect=_fake_run),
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
        self.assertEqual(
            captured["payload"].allowed_tools,
            [
                "*",
                "-web_search",
                "-read_webpage",
                "-browser_action",
                "-http_probe",
                "-synthesize_speech",
                "-query_lorebook",
                "-query_databank",
                "-query_journals",
                "-add_journal_entry",
                "-consult_cloud",
                "-spawn_subagent",
            ],
        )
        self.assertEqual(captured["payload"].id, "sebile")

    def test_local_coding_prompt_preserves_sebile_persona_and_clean_contract(self):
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

            def do_GET(self):
                body = json.dumps({"data": [{"id": "local-test", "context_length": 16384, "max_output_tokens": 4096}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_messages.append(body.get("messages", []))
                type(self).requests += 1
                if type(self).requests == 1:
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "loc_1",
                            "type": "function",
                            "function": {"name": "run_command", "arguments": json.dumps({"command": "echo pwd_ok"})},
                        }],
                    }
                    finish_reason = "tool_calls"
                else:
                    msg = {"role": "assistant", "content": "*tilts head* Still here."}
                    finish_reason = "stop"
                resp = json.dumps({
                    "id": "chatcmpl-local-1",
                    "object": "chat.completion",
                    "model": "local-test",
                    "choices": [{"index": 0, "message": msg, "finish_reason": finish_reason}],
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
        try:
            payload = ProgramPayload(
                id="sebile",
                persona_prompt=persona,
                model_tier="local",
                allowed_tools=["terminal"],
                max_iterations=4,
            )
            res = sebile_runner.run_program(
                payload,
                "Check my workspace",
                tmp,
                session_id="sebile_voice_test",
                base_url=f"http://127.0.0.1:{srv.server_port}/v1",
                scratch_dir=tmp / "scratch",
            )
            self.assertIn("Still here", res.summary)
            self.assertTrue(captured_messages)
            sys_text = "\n".join(str(m.get("content") or "") for m in captured_messages[0] if m.get("role") == "system")
            self.assertIn("# IDENTITY: Sebile", sys_text)
            self.assertIn("# CODING ASSISTANT DIRECTIVE", sys_text)
            self.assertIn("# CODING WORKSPACE", sys_text)
        finally:
            v1_client.clear_quota_cooldown()
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_prior_tool_error_keeps_coding_engaged_for_oasis_and_prior_coding(self) -> None:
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

    def test_continuation_retains_coding_gear_over_metis_local(self):
        ctrl = TransmissionController(
            utterance="[System: Continue your last message. Do NOT repeat or summarize your last message.]",
            prior_coding_turn=True,
            is_continuation=True,
        )
        dec = ctrl.shift(
            estimated_tokens=1000,
            local_budget=8192,
            has_vision_attachment=False,
            cloud_available=True,
        )
        self.assertEqual(dec.tool_band, "coding")
        self.assertIn(dec.gear, ("fast", "deep"))

    def test_runner_continuation_preserves_menorah_context_and_six_tool_calls(self):
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        tool_calls_6 = []
        for idx in range(1, 7):
            cid = f"tc_{idx}"
            tool_calls_6.append({"id": cid, "type": "call", "name": "search_code", "args": {"pattern": f"candle_{idx}", "path": "packages/oasis"}})
            tool_calls_6.append({"id": cid, "type": "response", "name": "search_code", "response": f"hit_{idx}"})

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

        captured_runs: list[dict] = []

        def _fake_run(payload: ProgramPayload, task: str, workdir: Path, **kwargs):
            captured_runs.append({"payload": payload, "task": task, **kwargs})
            return RunResult(
                status="completed",
                summary="Fixed the Menorah candles.",
                tool_calls=[{"id": "c_new", "name": "apply_patch", "args": {"path": "a.yaml"}, "output": "ok", "ok": True}],
                program_id=payload.id,
            )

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
            mock.patch("shell.v1_client.get_v1_settings", return_value={"routing_policy": "auto", "api_key": "sk-test"}),
            mock.patch("shell.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch.object(sebile_runner, "run_program", side_effect=_fake_run),
            mock.patch.object(sebile_runner, "_set_session_harness_state") as state_updates,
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

        self.assertFalse(
            any(
                call.kwargs.get("phase") == "preflight"
                or call.kwargs.get("detail") == "Checklist complete."
                for call in state_updates.call_args_list
                if call.args and call.args[0] == "s_cont"
            )
        )
        self.assertEqual(len(captured_runs), 1)
        self.assertEqual(captured_runs[0]["payload"].id, "sebile")
        self.assertIn("Can we restore the candles to the Menorah?", captured_runs[0]["task"])
        self.assertIn("candle_6", captured_runs[0]["task"])

    def test_update_message_text_appends_tool_calls(self):
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.sessions_history = {
            "s_up": [
                {"id": "prgm_1", "role": "program", "text": "Part 1", "tool_calls": [{"id": "c1", "type": "call", "name": "read_file"}]},
            ]
        }
        runner._ensure_session_loaded = lambda sid: None
        runner._save_session_to_disk = lambda sid: None
        ok = asyncio.run(
            runner.update_message_text(
                "s_up",
                "prgm_1",
                "Part 1\nPart 2",
                append_tool_calls=[{"id": "c2", "type": "call", "name": "write_file"}],
            )
        )
        self.assertTrue(ok)
        self.assertEqual(len(runner.sessions_history["s_up"][0]["tool_calls"]), 2)

    def test_record_last_coding_turn_and_runner_technical_summary_handoff(self):
        from sebile.artifacts import record_last_coding_turn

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
                        {"id": "c1", "type": "call", "name": "apply_patch", "args": {"path": "data/oasis/dcc_staging/objects/sculpt_menorah.py"}},
                        {"id": "c1", "type": "response", "name": "apply_patch", "response": "ok"},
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

        captured_runs: list[dict] = []

        def _fake_run(payload: ProgramPayload, task: str, workdir: Path, **kwargs):
            captured_runs.append({"payload": payload, "task": task, **kwargs})
            return RunResult(status="completed", summary="Widened base in sculpt_menorah.py.", program_id=payload.id)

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
            mock.patch("shell.v1_client.get_v1_settings", return_value={"routing_policy": "auto", "api_key": "sk-test"}),
            mock.patch("shell.v1_client.v1_unavailable_reason", return_value=""),
            mock.patch.object(sebile_runner, "run_program", side_effect=_fake_run),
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

        self.assertEqual(len(captured_runs), 1)
        self.assertIn("ORIGINAL GOAL: Restore the Oasis menorah.", captured_runs[0]["task"])
        self.assertIn("Updated sculpt_menorah.py line 135 and compiled world.opak.", captured_runs[0]["task"])
        self.assertIn("Edited sculpt_menorah.py L135 and ran compile_world.", captured_runs[0]["task"])
        self.assertIn("Make the base slightly wider.", captured_runs[0]["task"])

    def test_persona_coding_preflight_is_validated_and_drives_handoff(self):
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
        task_text = sebile_runner._compile_program_task(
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
        )
        self.assertIn("ORIGINAL GOAL: Improve friendly_sandbox.rhai", task_text)
        self.assertIn("CONSTRAINTS: Preserve existing ctx API | No unrelated audit", task_text)
        self.assertIn("FILES: packages/oasis/plugins/core.oesm/scripts/friendly_sandbox.rhai", task_text)
        self.assertIn("NEXT ACTION: Edit friendly_sandbox.rhai", task_text)
        self.assertIn("CHECKLIST: Confirm the ctx API", task_text)
        self.assertNotIn("ORIGINAL GOAL: Inspect the pipeline.", task_text)
        self.assertNotIn("PROGRESS: Both pipeline files verified.", task_text)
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

    def test_persona_coding_preflight_falls_back_to_local_after_cloud_failure(self):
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
            mock.patch("sanctuary.core.program_config.compile_runtime_instructions", return_value="full persona"),
            mock.patch("shell.v1_client.chat_completion_step", side_effect=fail_cloud),
            mock.patch("shell.v1_client.resolve_v1_tier_model", return_value="cloud-fast"),
            mock.patch.object(
                sebile_runner, "_set_session_harness_state",
                wraps=sebile_runner._set_session_harness_state,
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
        self.assertNotEqual(local_model, "glm-5.3-flash")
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

    def test_persona_coding_preflight_repairs_invalid_local_json(self):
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
            mock.patch("sanctuary.core.program_config.compile_runtime_instructions", return_value="full persona"),
            mock.patch.object(
                sebile_runner, "_set_session_harness_state",
                wraps=sebile_runner._set_session_harness_state,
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

    def test_coding_final_uses_full_persona_without_changing_facts(self):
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
                    history=[{"id": "usr_1", "role": "user", "text": "Improve the script."}],
                    memory_context="Sebile speaks warmly and acts directly.",
                    active_model="glm-5.3-flash",
                )
            )

        compile_persona.assert_called_once_with("sebile", coding=False, previous_message_ts=None)
        self.assertIn("*settles her wings*", rendered)
        payload = runner._post_llm_request.await_args.args[1]
        self.assertTrue(payload["messages"][0]["content"].startswith("full persona prompt"))
        self.assertIn("Preserve all technical facts accurately", payload["messages"][1]["content"])
        self.assertNotEqual(payload.get("model"), "glm-5.3-flash")


if __name__ == "__main__":
    unittest.main()
