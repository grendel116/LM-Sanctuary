import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import requests

os.environ.setdefault("AUTO_START_LOCAL_LLM", "false")
os.environ.setdefault("SANCTUARY_SKIP_PREWARM", "true")

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "packages"))

from sanctuary.adapters.history_adapters import OsHistoryAdapter  # noqa: E402
from sanctuary.core import program_config, transmission  # noqa: E402
from sanctuary.core.transmission import TransmissionController  # noqa: E402
from sebile import artifacts, output_compaction, worktrees  # noqa: E402
from sebile import runner as sebile_runner  # noqa: E402
from sebile import tools as coding_tools  # noqa: E402
from sebile.runner import BaseProgramRunner, OpenSourceRunner  # noqa: E402
from sebile.types import ProgramPayload, RunResult  # noqa: E402
from shell import v1_client  # noqa: E402


class HarnessGearingTests(unittest.TestCase):
    def test_active_run_accepts_steering_without_starting_new_run(self):
        queue: list[str] = []
        entry = {"steer_queue": queue, "cancel_event": threading.Event()}
        sebile_runner._register_active_run("steer_session", entry)
        try:
            self.assertTrue(
                sebile_runner.steer_active_run(
                    "steer_session",
                    "Continue with the pinned next action.",
                )
            )
            self.assertEqual(queue, ["Continue with the pinned next action."])
        finally:
            sebile_runner._unregister_active_run("steer_session", entry)
            from sanctuary.tools import tools as tools_mod

            with tools_mod.session_tool_calls_lock:
                tools_mod.session_harness_states.pop("steer_session", None)

    def test_terminal_output_compaction_is_lossless_beyond_collapsed_runs(self):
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
        compacted, saved, dropped = output_compaction.compress_terminal_output(raw)
        self.assertNotIn("\x1b[", compacted)
        self.assertGreater(saved, 0)
        self.assertEqual(dropped, 29)
        self.assertIn("⟨×30⟩", compacted)
        self.assertIn("Traceback (most recent call last):", compacted)
        self.assertIn("ConnectionError: refused", compacted)
        self.assertEqual(
            len(output_compaction.expand_compressed_output(compacted).splitlines()),
            34,
        )

    def test_core_coding_modules_have_zero_regex(self):
        for mod in (v1_client, transmission, coding_tools, artifacts, worktrees, output_compaction):
            self.assertNotIn("re", mod.__dict__, f"{mod.__name__} must stay zero-regex")

    def test_planning_shift_selects_coding_readonly(self):
        ctrl = TransmissionController(utterance="code an improvement", is_plan_turn=True)
        decision = ctrl.shift(
            iteration=1,
            estimated_tokens=500,
            local_budget=4096,
            has_vision_attachment=False,
            cloud_available=True,
        )
        self.assertEqual(decision.gear, "deep")
        self.assertEqual(decision.tool_band, "coding")
        self.assertEqual(decision.phase, "planning")
        self.assertTrue(decision.write_disengaged)

    def test_v1_client_streaming_sse_and_loud_errors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = os.path.join(tmpdir, "project_settings.json")
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump({"v1_api_key": "sk-test", "v1_base_url": "https://api.example.com/v1"}, f)

            with patch.object(v1_client, "_SETTINGS_PATH", settings_path):
                v1_client.clear_quota_cooldown()
                models_resp = MagicMock(status_code=200, content=b'{"data":[]}')
                models_resp.json.return_value = {
                    "data": [{"id": "glm-5.3", "context_length": 1000000, "max_output_tokens": 65536}]
                }
                sse_lines = [
                    'data: {"choices":[{"delta":{"content":"Hello "}}]}',
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\":"}}]}}]}',
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"a.js\\"}"}}]},"finish_reason":"tool_calls"}]}',
                    "data: [DONE]",
                ]
                sse_resp = MagicMock(status_code=200, headers={"Content-Type": "text/event-stream; charset=utf-8"})
                sse_resp.iter_lines.return_value = iter(sse_lines)

                with (
                    patch("requests.get", return_value=models_resp),
                    patch("requests.post", return_value=sse_resp),
                ):
                    info = v1_client.get_v1_model_info("glm-5.3")
                    self.assertEqual(info["context_tokens"], 1000000)
                    res = v1_client.chat_completion_step([{"role": "user", "content": "Hi"}], tier="deep")
                    self.assertEqual(res["content"], "Hello")
                    self.assertEqual(res["tool_calls"][0]["name"], "read_file")
                    self.assertEqual(res["tool_calls"][0]["args"], {"path": "a.js"})

                empty_len_resp = MagicMock(status_code=200, headers={"Content-Type": "application/json"}, content=b"{}")
                empty_len_resp.json.return_value = {
                    "choices": [{"finish_reason": "length", "message": {"content": ""}}]
                }
                with (
                    patch("requests.get", return_value=models_resp),
                    patch("requests.post", return_value=empty_len_resp),
                ):
                    with self.assertRaises(RuntimeError):
                        v1_client.chat_completion_step([{"role": "user", "content": "Hi"}], tier="deep")

    def test_v1_client_retries_premature_stream_termination(self):
        cfg = {
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-test",
            "provider": "custom",
            "routing_policy": "auto",
        }
        model_info = {
            "max_output_tokens": 2048,
            "output_uncapped": False,
            "supports_reasoning_effort": False,
        }
        failed = MagicMock(status_code=200, headers={"Content-Type": "text/event-stream"})
        failed.iter_lines.side_effect = requests.exceptions.ChunkedEncodingError(
            "Response ended prematurely"
        )
        recovered = MagicMock(status_code=200, headers={"Content-Type": "text/event-stream"})
        recovered.iter_lines.return_value = iter([
            'data: {"choices":[{"delta":{"content":"Recovered"},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ])

        with (
            patch.object(v1_client, "get_v1_settings", return_value=cfg),
            patch.object(v1_client, "get_v1_model_info", return_value=model_info),
            patch.object(v1_client, "_STREAM_RETRY_DELAYS", (0.0,)),
            patch("requests.post", side_effect=[failed, recovered]) as post,
        ):
            result = v1_client.chat_completion_step(
                [{"role": "user", "content": "Describe this image"}],
                model="vision-model",
                tier="vision",
            )

        self.assertEqual(result["content"], "Recovered")
        self.assertEqual(post.call_count, 2)
        failed.close.assert_called_once()

    def test_runner_single_gear_never_falls_back_to_local_on_cloud_error(self):
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        runner.sessions_history = {"s_nofallback": [{"id": "usr_1", "role": "user", "text": "Fix bug"}]}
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
        runner._post_llm_request = AsyncMock(side_effect=AssertionError("Local LLM must not be called"))

        class _StubAdapter:
            matched_skill_records = []
            has_sensitive_context = False

            def _get_chat_budget(self):
                return 4096

            def estimate_turn_tokens(self):
                return 200

            def get_openai_messages(self, *a, **kw):
                return [{"role": "system", "content": "sys"}, {"role": "user", "content": "Fix bug"}]

            def append_assistant_message(self, text, tool_calls, inv, intermediate=False, speaker_id=None):
                return {"id": "prgm_1", "text": text}

        with (
            patch("shell.v1_client.v1_unavailable_reason", return_value=""),
            patch("shell.v1_client.get_v1_settings", return_value={"base_url": "https://api.example.com/v1", "routing_policy": "auto"}),
            patch.object(
                sebile_runner,
                "run_program",
                return_value=RunResult(status="failed", error="[Sebile] HTTP 502 Bad Gateway", program_id="sebile"),
            ),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"complex_topic": 0.9, "coding_intent": 0.1, "casual": 0.1}),
            patch("sanctuary.core.banned_words.replace_banned_words_async", new=AsyncMock(side_effect=lambda text, **kw: text)),
            patch.object(
                runner,
                "_render_coding_final_response",
                new=AsyncMock(side_effect=lambda **kwargs: kwargs["technical_summary"]),
            ),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_nofallback", _StubAdapter(), "local-llm", "", "", "Compare distributed architectures", "inv_1")
            )
            self.assertIn("[Sebile]", final_text)
            self.assertIn("HTTP 502 Bad Gateway", final_text)
            runner._post_llm_request.assert_not_called()

    def test_single_agents_md_loader_and_in_app_injection(self):
        loaded = program_config.load_agents_md()
        self.assertIn("Material conditions first", loaded)
        self.assertNotIn("<!-- Tip:", loaded)
        self.assertNotIn("argument-hint:", loaded)

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner.program_id = "sebile"
        runner.sessions_history = {
            "s_agents": [{"id": "usr_1", "role": "user", "text": "/plan fix image resize"}]
        }
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}

        with patch("sanctuary.core.program_config.is_story_mode", return_value=False):
            msgs = OsHistoryAdapter(runner, "s_agents", None, None, None).get_openai_messages("sys", "", cloud_gear=True)
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            self.assertNotIn("# WORKSPACE AGENTS.MD", joined)

        runner.sessions_history["s_casual"] = [{"id": "usr_1", "role": "user", "text": "Good morning!"}]
        with patch("sanctuary.core.program_config.is_story_mode", return_value=False):
            casual_msgs = OsHistoryAdapter(runner, "s_casual", None, None, None).get_openai_messages("sys", "", cloud_gear=False)
            casual_joined = "\n".join(str(m.get("content") or "") for m in casual_msgs)
            self.assertNotIn("# WORKSPACE AGENTS.MD", casual_joined)

    def test_greenpt_pricing_catalog_limits_us_region_scope_and_reasoning_recovery(self):
        self.assertNotIn("_known_model_limits", v1_client.__dict__)
        self.assertTrue(v1_client.supports_coop_extensions("https://api.greenpt.ai/v1"))
        self.assertTrue(v1_client.supports_coop_extensions("https://api.eu.greenpt.ai/v1"))
        self.assertFalse(v1_client.supports_coop_extensions("https://api.us.greenpt.ai/v1"))
        self.assertEqual(v1_client.detect_v1_provider("https://api.us.greenpt.ai/v1"), "greenpt")
        self.assertTrue(v1_client.supports_systemone("https://api.us.greenpt.ai/v1"))

        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = os.path.join(tmpdir, "project_settings.json")
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump({"v1_api_key": "sk-test", "v1_base_url": "https://api.us.greenpt.ai/v1"}, f)

            with patch.object(v1_client, "_SETTINGS_PATH", settings_path):
                v1_client.clear_quota_cooldown()
                models_resp = MagicMock(status_code=200, content=b'{"data":[]}')
                models_resp.json.return_value = {
                    "data": [
                        {"id": "glm-5.3", "object": "model"},
                        {"id": "kimi-k3.1-pro", "object": "model"},
                    ]
                }
                pricing_resp = MagicMock(status_code=200, content=b'{"data":[]}')
                pricing_resp.json.return_value = {
                    "data": [
                        {"id": "glm-5.3", "contextWindowTokens": 1000000, "maxOutputTokens": None},
                        {"id": "kimi-k3.1-pro", "contextWindowTokens": 1000000, "maxOutputTokens": 64000},
                        {"id": "gemma4", "contextWindowTokens": 256000, "maxOutputTokens": 32000},
                    ]
                }

                def _fake_get(url, **kwargs):
                    return pricing_resp if str(url).endswith("/pricing") else models_resp

                with patch("requests.get", side_effect=_fake_get):
                    glm_info = v1_client.get_v1_model_info("glm-5.3")
                    self.assertEqual(glm_info["context_tokens"], 1_000_000)
                    self.assertTrue(glm_info["output_uncapped"])

                    kimi_info = v1_client.get_v1_model_info("kimi-k3.1-pro")
                    self.assertEqual(kimi_info["context_tokens"], 1_000_000)
                    self.assertEqual(kimi_info["max_output_tokens"], 64_000)
                    self.assertFalse(kimi_info["output_uncapped"])

                    gemma_info = v1_client.get_v1_model_info("gemma4")
                    self.assertEqual(gemma_info["context_tokens"], 262_144)

                seen_posts = []

                def _fake_post(url, **kwargs):
                    seen_posts.append(kwargs.get("json") or {})
                    resp = MagicMock(
                        status_code=200,
                        headers={"Content-Type": "text/event-stream"},
                    )
                    resp.iter_lines.return_value = iter([
                        'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}',
                        "data: [DONE]",
                    ])
                    return resp

                with (
                    patch("requests.get", side_effect=_fake_get),
                    patch("requests.post", side_effect=_fake_post),
                ):
                    v1_client.chat_completion_step(
                        [{"role": "user", "content": "Hi"}],
                        model="glm-5.3",
                        tier="deep",
                    )
                    v1_client.chat_completion_step(
                        [{"role": "user", "content": "Hi"}],
                        model="kimi-k3.1-pro",
                        tier="deep",
                    )
                self.assertNotIn("max_tokens", seen_posts[0])
                self.assertEqual(seen_posts[1]["max_tokens"], 64000)

                sse_reasoning_len = MagicMock(
                    status_code=200,
                    headers={"Content-Type": "text/event-stream"},
                )
                sse_reasoning_len.iter_lines.return_value = iter([
                    'data: {"choices":[{"delta":{"reasoning_content":"Thinking..."}}]}',
                    'data: {"choices":[{"delta":{},"finish_reason":"length"}]}',
                    "data: [DONE]",
                ])
                with (
                    patch("requests.get", side_effect=_fake_get),
                    patch("requests.post", return_value=sse_reasoning_len),
                ):
                    res = v1_client.chat_completion_step(
                        [{"role": "user", "content": "Hi"}],
                        tier="deep",
                        tools=[{"type": "function", "function": {"name": "list_dir", "parameters": {"type": "object"}}}],
                    )
                    self.assertTrue(res["truncated_tool_call"])
                    self.assertEqual(res["content"], "")

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_history = {"s_rec": [{"id": "usr_1", "role": "user", "text": "Fix bug"}]}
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

        class _RecAdapter:
            matched_skill_records = []
            has_sensitive_context = False

            def _get_chat_budget(self):
                return 4096

            def estimate_turn_tokens(self):
                return 200

            def get_openai_messages(self, *a, **kw):
                return [{"role": "system", "content": "sys"}, {"role": "user", "content": "Fix bug"}]

            def append_assistant_message(self, text, tool_calls, inv, intermediate=False, speaker_id=None):
                return {"id": "prgm_1", "text": text}

            def append_tool_events(self, results, inv):
                pass

        captured: dict = {}

        def _fake_run(payload, task, workdir, **kwargs):
            captured["payload"] = payload
            captured["task"] = task
            return RunResult(status="completed", summary="Fixed cleanly.", program_id=payload.id)

        with (
            patch("shell.v1_client.v1_unavailable_reason", return_value=""),
            patch("shell.v1_client.get_v1_settings", return_value={"base_url": "https://api.greenpt.ai/v1", "routing_policy": "auto"}),
            patch.object(sebile_runner, "run_program", side_effect=_fake_run),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"complex_topic": 0.9, "coding_intent": 0.1, "casual": 0.1}),
            patch("sanctuary.core.banned_words.replace_banned_words_async", new=AsyncMock(side_effect=lambda text, **kw: text)),
            patch.object(
                runner,
                "_render_coding_final_response",
                new=AsyncMock(side_effect=lambda **kwargs: kwargs["technical_summary"]),
            ),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_rec", _RecAdapter(), "local-llm", "", "", "Analyze system architecture", "inv_1")
            )
            self.assertEqual(final_text, "Fixed cleanly.")
            self.assertEqual(captured["payload"].allowed_tools, ["*"])
            self.assertEqual(captured["payload"].id, "sebile")

    def test_system_settings_does_not_stamp_cloud_token_overrides(self):
        from shell.app import app
        from sanctuary.routes import system as system_mod
        import sanctuary.variables.settings as vs

        with tempfile.TemporaryDirectory() as tmpdir:
            vars_dir = Path(tmpdir)
            settings_file = vars_dir / "project_settings.json"
            settings_file.write_text(json.dumps({"cloud_context_tokens": 262144, "cloud_max_output_tokens": 32768}), encoding="utf-8")
            with (
                patch.object(vs, "PROJECT_SETTINGS_PATH", str(settings_file)),
                patch("sebile.runner.get_active_program", return_value="sebile"),
                patch.object(system_mod, "_read_vault_greenpt_key", return_value=("", False, False)),
            ):
                os.environ.pop("CLOUD_CONTEXT_TOKENS", None)
                os.environ.pop("CLOUD_MAX_OUTPUT_TOKENS", None)
                client = app.test_client()
                resp = client.get("/api/project_settings")
                self.assertEqual(resp.status_code, 200)
                saved = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertNotIn("cloud_context_tokens", saved)
                self.assertNotIn("cloud_max_output_tokens", saved)
                self.assertNotIn("CLOUD_CONTEXT_TOKENS", os.environ)
                self.assertNotIn("CLOUD_MAX_OUTPUT_TOKENS", os.environ)

    def test_v1_endpoint_defaults_to_inference_coop_and_preserves_override(self):
        from sanctuary.routes import system as system_mod
        from shell.app import app
        import sanctuary.variables.settings as vs

        self.assertEqual(v1_client.DEFAULT_V1_BASE_URL, "https://gateway.inference.coop/v1")
        with tempfile.TemporaryDirectory() as tmpdir:
            vars_dir = Path(tmpdir)
            settings_file = vars_dir / "project_settings.json"
            settings_file.write_text(
                json.dumps({"v1_base_url": "https://api.greenpt.ai/v1", "greenpt_base_url": "https://api.greenpt.ai/v1"}),
                encoding="utf-8",
            )
            with (
                patch.object(vs, "PROJECT_SETTINGS_PATH", str(settings_file)),
                patch.object(v1_client, "_SETTINGS_PATH", str(settings_file)),
                patch("sebile.runner.get_active_program", return_value="sebile"),
                patch.object(system_mod, "_read_vault_greenpt_key", return_value=("", False, False)),
                patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("GREENPT_BASE_URL", None)
                os.environ.pop("V1_BASE_URL", None)
                client = app.test_client()
                save_res = client.post(
                    "/api/project_settings",
                    json={"greenpt_base_url": "https://gateway.inference.coop/v1"},
                )
                self.assertEqual(save_res.status_code, 200)
                get_res = client.get("/api/project_settings")
                self.assertEqual(get_res.status_code, 200)
                self.assertEqual(get_res.get_json()["greenpt_base_url"], "https://gateway.inference.coop/v1")
                saved = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["greenpt_base_url"], "https://gateway.inference.coop/v1")
                self.assertNotIn("v1_base_url", saved)
                self.assertEqual(v1_client.get_v1_settings(str(settings_file))["base_url"], "https://gateway.inference.coop/v1")

    def test_prompt_static_before_variable_and_shared_webpage_scope(self):
        from sebile.artifacts import activate_plan

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner.generating_sessions = {"s_order"}
        meta = runner._get_memory_meta("s_order")
        activate_plan(meta, "## Step 1\nVerify ordering\n")
        runner.sessions_history = {
            "s_order": [
                {
                    "id": "usr_old_web",
                    "role": "user",
                    "text": "[Shared webpage from docs.example.com (https://docs.example.com/)]\nOlder preview body\n\nFirst question",
                    "user_note": "First question",
                    "timestamp": 1700000000.0,
                },
                {"id": "prgm_1", "role": "program", "text": "Here is the answer."},
                {
                    "id": "usr_curr",
                    "role": "user",
                    "text": "[Shared webpage from docs.new.com (https://docs.new.com/)]\nCurrent preview body\n\nRead this",
                    "user_note": "Read this",
                    "timestamp": 1700000060.0,
                },
                {"id": "itm_1", "role": "program", "text": "", "tool_calls": [{"type": "call", "id": "c1", "name": "read_webpage", "args": {"url": "https://docs.new.com/"}}]},
                {"id": "tool_1", "role": "user", "text": "[Tool Response from read_webpage]:\n# New Page Content"},
            ]
        }

        adapter = OsHistoryAdapter(runner, "s_order", None, None, None)
        with (
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.tools.lorebook.get_active_lore", return_value=(["Lore entry"], [])),
            patch("sanctuary.tools.journals.match_journals", return_value=[{"content": "Journal fact"}]),
            patch("sebile.skill_retriever.retrieve_matched_skill_records", return_value=[]),
        ):
            msgs = adapter.get_openai_messages(
                "STATIC_SYS",
                "RAG_CHUNK",
                memory_context="# CORE CHRONICLE\nSummary",
                turn_directive="TURN_DIRECTIVE_END",
                cloud_gear=True,
            )

        self.assertEqual(msgs[0]["role"], "system")
        self.assertTrue(msgs[0]["content"].startswith("STATIC_SYS"))
        self.assertIn("# CORE CHRONICLE", msgs[0]["content"])
        self.assertIn("Older preview body", msgs[1]["content"])
        curr_user_msg = next(m["content"] for m in msgs if m.get("role") == "user" and "Read this" in str(m.get("content")))
        self.assertNotIn("Current preview body", curr_user_msg)

        idx_plan = curr_user_msg.find("# ACTIVE IMPLEMENTATION PLAN")
        idx_lore = curr_user_msg.find("[WORLD INFO]")
        idx_journal = curr_user_msg.find("<recalled_journals>")
        idx_rag = curr_user_msg.find("<knowledge_base>")
        idx_dyn = curr_user_msg.find("# DYNAMIC RUNTIME CONTEXT")
        idx_dir = curr_user_msg.find("TURN_DIRECTIVE_END")
        self.assertTrue(0 < idx_plan < idx_lore < idx_journal < idx_rag < idx_dyn < idx_dir)

    def test_floor_protected_monotonic_trimming_and_completed_tool_context(self):
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner.generating_sessions = set()

        hist = []
        for i in range(6):
            hist.append({"id": f"usr_{i}", "role": "user", "text": f"User turn {i} " + ("a" * 1000)})
            p_msg = {"id": f"prgm_{i}", "role": "program", "text": f"Program reply {i} " + ("b" * 1000)}
            if i == 5:
                p_msg["tool_calls"] = [
                    {"id": "oh_1", "type": "call", "name": "web_search", "args": {"query": "sanctuary"}},
                    {"id": "oh_1", "type": "response", "name": "web_search", "response": "Found Sanctuary docs"},
                    {"id": "oh_fin", "type": "call", "name": "finish", "args": {"message": "Done"}},
                ]
            hist.append(p_msg)
        hist.append({"id": "usr_6", "role": "user", "text": "What did we just find?"})
        runner.sessions_history = {"s_trim": hist}

        adapter = OsHistoryAdapter(runner, "s_trim", None, None, None)
        with (
            patch.object(adapter, "_get_chat_budget", return_value=2200),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.tools.lorebook.get_active_lore", return_value=([], [])),
            patch("sanctuary.tools.journals.match_journals", return_value=[]),
            patch("sebile.skill_retriever.retrieve_matched_skill_records", return_value=[]),
        ):
            msgs_1 = adapter.get_openai_messages("SYS", "", cloud_gear=False)
            joined_1 = "\n".join(str(m.get("content") or "") for m in msgs_1)
            self.assertIn("User turn 4", joined_1)
            self.assertIn("User turn 5", joined_1)
            self.assertIn("Program reply 5", joined_1)
            self.assertIn("<tool_context>", joined_1)
            self.assertIn("Found Sanctuary docs", joined_1)
            self.assertNotIn("finish", joined_1)
            cut_id_1 = runner._get_memory_meta("s_trim").get("history_cut_msg_id")
            self.assertTrue(cut_id_1)

            adapter2 = OsHistoryAdapter(runner, "s_trim", None, None, None)
            with patch.object(adapter2, "_get_chat_budget", return_value=4096):
                msgs_2 = adapter2.get_openai_messages("SYS", "", cloud_gear=False)
            joined_2 = "\n".join(str(m.get("content") or "") for m in msgs_2)
            self.assertNotIn("User turn 0", joined_2)

    def test_no_duplicate_persona_and_no_false_positive_casual_shifts(self):
        from sebile.skill_retriever import _keyword_match, _get_skill_registry

        payload = ProgramPayload(
            id="sebile-check",
            persona_prompt="UNIQUE_SEBILE_PERSONA_MARKER",
            skills=[],
            allowed_tools=["read_file"],
        )
        compiled = sebile_runner._build_worker_system_prompt(payload, REPO_ROOT)
        self.assertEqual(compiled.count("UNIQUE_SEBILE_PERSONA_MARKER"), 1)

        registry = {r["name"]: r for r in _get_skill_registry()}
        casual_prompts = [
            "What type of tea do you like?",
            "Can you explain why you think that?",
            "I like your outfit today, that's a nice look.",
            "Good news, we are on the same page!",
            "Let's keep track of our evening plans.",
        ]
        for prompt in casual_prompts:
            for sname, rec in registry.items():
                if rec.get("retrieval") == "vector":
                    self.assertFalse(
                        _keyword_match(prompt, rec),
                        f"Casual prompt {prompt!r} falsely matched skill {sname!r}",
                    )

    @staticmethod
    def _article_followup_history():
        hist = []
        for i in range(7):
            hist.append({"id": f"usr_old_{i}", "role": "user", "text": f"Earlier question {i} " + ("x" * 600)})
            hist.append({"id": f"prgm_old_{i}", "role": "program", "text": f"Earlier answer {i} " + ("y" * 600)})

        article_body = (
            "[Tool Response from read_webpage]:\n"
            "[URL: https://rt-english.com/news/649478-pakistan-deploys-troops-saudi-houthis/]\n\n"
            "# Pakistan deploys troops to Saudi Arabia under defense pact\n"
            + ("Pakistani brigades arrived in Riyadh to guard Aramco oil infrastructure amid Red Sea tensions. " * 32)
        )
        hist.extend([
            {
                "id": "usr_article",
                "role": "user",
                "text": "[Shared webpage from rt-english.com (https://rt-english.com/news/649478-pakistan-deploys-troops-saudi-houthis/)]\nPreview with trauma and crisis words",
                "user_note": "",
            },
            {
                "id": "itm_article",
                "role": "program",
                "text": "",
                "tool_calls": [{"id": "cw_1", "type": "call", "name": "read_webpage", "args": {"url": "https://rt-english.com/news/649478-pakistan-deploys-troops-saudi-houthis/"}}],
            },
            {"id": "tool_article", "role": "user", "text": article_body},
            {
                "id": "prgm_article",
                "role": "program",
                "text": (
                    "*I sigh softly, my wings shimmering.*\n\n"
                    "The Islamic NATO is and will always be a coercive apparatus. "
                    "It's the same pattern everywhere under war and the death cult of capitalism."
                ),
            },
            {
                "id": "usr_followup",
                "role": "user",
                "text": "Can you summarize the article in 30 words or less?",
            },
        ])
        return hist

    def test_lorebook_trigger_hygiene_and_budget_caps(self):
        from sanctuary.tools.lorebook import get_active_lore

        hist = self._article_followup_history()
        with tempfile.TemporaryDirectory() as tmpdir:
            lore_dir = Path(tmpdir) / "fixture_prog" / "lorebooks"
            lore_dir.mkdir(parents=True, exist_ok=True)
            book = {
                "entries": {
                    "1": {"uid": 1, "keys": ["always", "believe", "plan", "start", "trauma", "capitalism"], "content": "Clinical/theory guidance " + ("a" * 300), "enabled": True, "order": 10},
                    "2": {"uid": 2, "keys": ["can't breathe", "breathe"], "content": "Breathing grounding: " + ("b" * 900), "enabled": True, "order": 20},
                    "3": {"uid": 3, "keys": ["racing thoughts", "mind won't stop"], "content": "Mindfulness pacing: " + ("c" * 900), "enabled": True, "order": 30},
                    "4": {"uid": 4, "keys": ["panic attack"], "content": "Panic stabilization: " + ("d" * 900), "enabled": True, "order": 40},
                    "5": {"uid": 5, "keys": ["panic attack", "hyperventilating"], "content": "Follow-up grounding: " + ("e" * 900), "enabled": True, "order": 50},
                }
            }
            (lore_dir / "fixture.json").write_text(json.dumps(book), encoding="utf-8")

            with patch("sanctuary.tools.lorebook._codex_lore_entries", return_value=[]):
                b_lore, a_lore = get_active_lore("fixture_prog", hist, programs_dir=tmpdir)
                self.assertEqual(b_lore + a_lore, [])

                distress_hist = [{"id": "u1", "role": "user", "text": "I'm having a panic attack and can't breathe, my racing thoughts won't stop"}]
                b_dist, a_dist = get_active_lore("fixture_prog", distress_hist, programs_dir=tmpdir)
                joined_dist = "\n\n".join(b_dist + a_dist)
                self.assertGreater(len(b_dist + a_dist), 0)
                self.assertLessEqual(len(b_dist + a_dist), 3)
                self.assertLessEqual(len(joined_dist), 2500)

                casual_hist = [{"id": "u2", "role": "user", "text": "Should we always believe this plan will start?"}]
                b_cas, a_cas = get_active_lore("fixture_prog", casual_hist, programs_dir=tmpdir)
                self.assertEqual(b_cas + a_cas, [])

    def test_context_budget_and_vector_query_preserve_followup(self):
        from sanctuary.utils.utils import _build_vector_query

        hist = self._article_followup_history()
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = threading.RLock()
        runner.program_id = "sebile"
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner.generating_sessions = set()
        runner.sessions_history = {"s_article": hist}

        huge_lore = ["LORE_FLOOD " * 1800]
        huge_rag = "RAG_FLOOD " * 1200
        adapter = OsHistoryAdapter(runner, "s_article", None, None, None)
        with (
            patch.object(adapter, "_get_chat_budget", return_value=4096),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.tools.lorebook.get_active_lore", return_value=(huge_lore, [])),
            patch("sanctuary.tools.journals.match_journals", return_value=[]),
            patch("sebile.skill_retriever.retrieve_matched_skill_records", return_value=[]),
        ):
            msgs = adapter.get_openai_messages("STATIC_SYS_PROMPT", huge_rag, cloud_gear=False)

        joined_msgs = "\n".join(str(m.get("content") or "") for m in msgs)
        self.assertIn("Pakistani brigades arrived in Riyadh to guard Aramco oil infrastructure", joined_msgs)
        self.assertIn("The Islamic NATO is and will always be a coercive apparatus.", joined_msgs)
        self.assertIn("Can you summarize the article in 30 words or less?", joined_msgs)
        self.assertIn("<system_turn_context", joined_msgs)

        vq = _build_vector_query(hist)
        self.assertIn("Can you summarize the article in 30 words or less?", vq)
        self.assertNotIn("wings shimmering", vq)
        self.assertNotIn("Preview with trauma", vq)
        self.assertNotIn("Pakistani brigades", vq)

    def test_memory_pipeline_runs_after_generating_sessions_cleared(self):
        os_runner = OpenSourceRunner.__new__(OpenSourceRunner)
        os_runner._lock = threading.RLock()
        os_runner._async_session_locks = {}
        os_runner.program_id = "sebile"
        os_runner.sessions_history = {"s_mem": []}
        os_runner.sessions_program = {"s_mem": "sebile"}
        os_runner.sessions_inversion_state = {}
        os_runner.sessions_memory_state = {}
        os_runner.sessions_group_meta = {}
        os_runner.generating_sessions = set()
        os_runner._generating_counts = {}
        os_runner._memory_pipeline_sessions = set()
        os_runner._loaded_sessions = {"s_mem"}
        os_runner._save_session_to_disk = lambda sid: None
        seen_gen_states = []
        os_runner.trigger_memory_pipeline = lambda **kw: seen_gen_states.append(bool(os_runner.generating_sessions))
        os_runner._run_async_internal = AsyncMock(return_value=("ok", [], "u1", "p1"))
        asyncio.run(os_runner.run_async("s_mem", "Hello"))
        self.assertEqual(seen_gen_states, [False])

    def test_local_agents_context_uses_only_rules_block(self):
        raw = (
            "prefix\n<rules>\n- Fix root causes.\n- Fail loudly.\n</rules>\n"
            "# Repository reference\n" + ("x" * 9000)
        )
        rules = program_config.extract_agents_rules(raw)
        self.assertEqual(
            rules,
            "<rules>\n- Fix root causes.\n- Fail loudly.\n</rules>",
        )
        self.assertNotIn("Repository reference", rules)
        self.assertEqual(program_config.extract_agents_rules("# no rules"), "")

    def test_mid_turn_stop_and_latest_turn_delete_roll_back_workspace_preserving_dirty_files(self):
        tmp = Path(tempfile.mkdtemp(prefix="sanctuary_rollback_e2e_"))
        repo = tmp / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)

        app_py = repo / "app.py"
        victim_py = repo / "victim.py"
        dirty_user_py = repo / "dirty_user.py"
        staged_py = repo / "staged.py"
        app_py.write_text("BASE = 1\n", encoding="utf-8")
        victim_py.write_text("KEEP = True\n", encoding="utf-8")
        dirty_user_py.write_text("USER_WIP = 1\n", encoding="utf-8")
        staged_py.write_text("STAGED = 0\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-m", "baseline"], cwd=str(repo), capture_output=True, check=True)

        dirty_user_py.write_text("USER_WIP = 42\n", encoding="utf-8")
        staged_py.write_text("STAGED = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "staged.py"], cwd=str(repo), capture_output=True, check=True)
        user_notes = repo / "user_notes.md"
        user_notes.write_text("keep my notes\n", encoding="utf-8")
        staging_dir = repo / "packages" / "oasis" / "plugins" / "staging.oesl"
        (staging_dir / "records" / "objects").mkdir(parents=True)
        pre_oasis = staging_dir / "records" / "objects" / "pre.yaml"
        pre_oasis.write_text("editor_id: staging:item_pre\n", encoding="utf-8")
        (repo / ".gitignore").write_text("packages/oasis/plugins/staging.oesl/*\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-m", "gitignore"], cwd=str(repo), capture_output=True, check=True)
        staged_py.write_text("STAGED = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "staged.py"], cwd=str(repo), capture_output=True, check=True)

        scenario = {"mode": "stop_mid_turn", "step": 0}

        class RollbackMockV1(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                body = json.dumps({"data": [{"id": "mock-rb-model", "context_length": 32768, "max_output_tokens": 8192}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                scenario["step"] += 1
                step = scenario["step"]
                if scenario["mode"] == "stop_mid_turn":
                    if step == 1:
                        patch_str = (
                            "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-BASE = 1\n+BASE = 999\n"
                            "--- /dev/null\n+++ b/created_by_turn.py\n@@ -0,0 +1,1 @@\n+NEW = 1\n"
                        )
                        msg = {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"id": "mut_p", "type": "function", "function": {"name": "apply_patch", "arguments": json.dumps({"patch": patch_str})}},
                                {"id": "mut_o", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "packages/oasis/plugins/staging.oesl/records/objects/new.yaml", "content": "editor_id: staging:item_new\n"})}},
                                {"id": "mut_d", "type": "function", "function": {"name": "run_command", "arguments": json.dumps({"command": "python -c \"import pathlib; pathlib.Path('victim.py').unlink()\""})}},
                            ],
                        }
                    else:
                        assert app_py.read_text(encoding="utf-8") == "BASE = 999\n"
                        assert (repo / "created_by_turn.py").is_file()
                        assert not victim_py.exists()
                        assert (staging_dir / "records" / "objects" / "new.yaml").is_file()
                        sebile_runner.cancel_program_session("rb_stop_sess")
                        msg = {"role": "assistant", "content": "cancelled"}
                else:
                    if step == 1:
                        patch_str = (
                            "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-BASE = 1\n+BASE = 77\n"
                            "--- /dev/null\n+++ b/added.py\n@@ -0,0 +1,1 @@\n+ADDED = 1\n"
                        )
                        msg = {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"id": "mut_done", "type": "function", "function": {"name": "apply_patch", "arguments": json.dumps({"patch": patch_str})}},
                            ],
                        }
                    else:
                        msg = {"role": "assistant", "content": "Updated app.py and added.py."}

                raw = json.dumps({
                    "id": f"cmpl-rb-{step}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop", "message": msg}],
                    "usage": {"total_tokens": 30},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RollbackMockV1)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{srv.server_port}/v1"

        try:
            with patch("oasis.routes.oasis.compile_world", return_value={"ok": True}):
                # 1. Mid-turn Stop + rollback_cancelled_session reverts all turn mutations preserving pre-existing dirty/staged/untracked files
                ckpt_box = {"ckpt": worktrees.capture_workspace_checkpoint(str(repo), session_id="rb_stop_sess")}
                payload = ProgramPayload(
                    id="sebile",
                    model_tier="local",
                    allowed_tools=["file_editor", "terminal"],
                    skills=[],
                    max_iterations=5,
                )
                stop_res = sebile_runner.run_program(
                    payload,
                    "Modify app.py, add created_by_turn.py, remove victim.py",
                    repo,
                    session_id="rb_stop_sess",
                    base_url=base_url,
                    scratch_dir=tmp / "scratch",
                    checkpoint_box=ckpt_box,
                )
                self.assertEqual(stop_res.status, "cancelled")
                sebile_runner.cancelled_sessions.discard("rb_stop_sess")

                with sebile_runner._ACTIVE_RUNS_LOCK:
                    sebile_runner._ACTIVE_RUNS.setdefault("rb_stop_sess", []).append({"checkpoint_box": ckpt_box})
                try:
                    rb_summary = sebile_runner.rollback_cancelled_session("rb_stop_sess")
                finally:
                    with sebile_runner._ACTIVE_RUNS_LOCK:
                        sebile_runner._ACTIVE_RUNS.pop("rb_stop_sess", None)

                self.assertIsNotNone(rb_summary)
                self.assertTrue(rb_summary["oasis_restored"])
                self.assertEqual(app_py.read_text(encoding="utf-8"), "BASE = 1\n")
                self.assertEqual(victim_py.read_text(encoding="utf-8"), "KEEP = True\n")
                self.assertFalse((repo / "created_by_turn.py").exists())
                self.assertFalse((staging_dir / "records" / "objects" / "new.yaml").exists())
                self.assertEqual(pre_oasis.read_text(encoding="utf-8"), "editor_id: staging:item_pre\n")
                self.assertEqual(dirty_user_py.read_text(encoding="utf-8"), "USER_WIP = 42\n")
                self.assertEqual(user_notes.read_text(encoding="utf-8"), "keep my notes\n")
                staged_diff = subprocess.run(
                    ["git", "-C", str(repo), "diff", "--cached", "--name-only"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
                self.assertEqual(staged_diff, "staged.py")

                # 2. Completed coding turn persists checkpoint; deleting earlier turn leaves work intact,
                #    deleting latest coding turn rolls back files + coding_meta.
                scenario["mode"] = "complete_turn"
                scenario["step"] = 0
                del_ckpt = worktrees.capture_workspace_checkpoint(str(repo), session_id="rb_del_sess")
                comp_res = sebile_runner.run_program(
                    payload,
                    "Update app.py to 77 and create added.py",
                    repo,
                    session_id="rb_del_sess",
                    base_url=base_url,
                    scratch_dir=tmp / "scratch",
                )
                self.assertEqual(comp_res.status, "completed")
                self.assertIn("Updated app.py", comp_res.summary)
                self.assertEqual(app_py.read_text(encoding="utf-8"), "BASE = 77\n")
                self.assertTrue((repo / "added.py").is_file())

                runner = OpenSourceRunner.__new__(OpenSourceRunner)
                runner._lock = threading.RLock()
                runner.program_id = "sebile"
                runner.sessions_program = {"rb_del_sess": "sebile"}
                runner.sessions_group_meta = {}
                runner._loaded_sessions = {"rb_del_sess"}
                runner.generating_sessions = set()
                runner._save_session_to_disk = lambda sid: None
                runner._count_unsummarized_turns = lambda sid: 0
                runner.sessions_history = {
                    "rb_del_sess": [
                        {"id": "usr_old", "role": "user", "text": "Earlier chat"},
                        {"id": "prgm_old", "role": "program", "text": "Earlier reply"},
                        {"id": "usr_latest", "role": "user", "text": "Update app.py to 77"},
                        {"id": "prgm_latest", "role": "program", "text": comp_res.summary},
                    ]
                }
                ckpt = dict(del_ckpt)
                ckpt["user_msg_id"] = "usr_latest"
                ckpt["program_msg_id"] = "prgm_latest"
                ckpt["pre_coding_meta"] = {"last_coding_turn": {"objective": "Prior objective"}}
                runner.sessions_memory_state = {
                    "rb_del_sess": {
                        "summary": "",
                        "last_coding_turn": {"objective": "Update app.py to 77"},
                        "last_turn_checkpoint": ckpt,
                    }
                }

                self.assertTrue(asyncio.run(runner.delete_message_at("rb_del_sess", "usr_old", save=False)))
                self.assertIsNone(runner.pop_last_delete_rollback("rb_del_sess"))
                self.assertEqual(app_py.read_text(encoding="utf-8"), "BASE = 77\n")
                self.assertTrue((repo / "added.py").is_file())

                self.assertTrue(asyncio.run(runner.delete_message_at("rb_del_sess", "prgm_latest", save=False)))
                del_rb = runner.pop_last_delete_rollback("rb_del_sess")
                self.assertIsNotNone(del_rb)
                self.assertIn("app.py", del_rb["restored"])
                self.assertIn("added.py", del_rb["removed"])
                self.assertEqual(app_py.read_text(encoding="utf-8"), "BASE = 1\n")
                self.assertFalse((repo / "added.py").exists())
                self.assertEqual(dirty_user_py.read_text(encoding="utf-8"), "USER_WIP = 42\n")
                self.assertEqual(
                    runner.sessions_memory_state["rb_del_sess"]["last_coding_turn"]["objective"],
                    "Prior objective",
                )
                self.assertNotIn("last_turn_checkpoint", runner.sessions_memory_state["rb_del_sess"])
        finally:
            v1_client.clear_quota_cooldown()
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
