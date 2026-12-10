import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import requests

os.environ.setdefault("AUTO_START_LOCAL_LLM", "false")
os.environ.setdefault("SANCTUARY_SKIP_PREWARM", "true")

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'packages'))

from sanctuary.adapters.history_adapters import OsHistoryAdapter  # noqa: E402
from sanctuary.core import openhands_harness, output_compaction, plan_state, program_config, transmission, v1_client  # noqa: E402
from sanctuary.core.transmission import TransmissionController  # noqa: E402
from sanctuary.runners.runner import BaseProgramRunner  # noqa: E402
from sanctuary.tools import coding_tools  # noqa: E402


class HarnessGearingTests(unittest.TestCase):
    def test_terminal_normalizes_absolute_windows_paths_for_bash(self):
        raw = (
            r'cat -n C:\LLM\LM-Sanctuary\packages\oasis\plugins'
            r'\sanctuary.oesp\scripts\sebile_mind.rhai'
        )
        self.assertEqual(
            openhands_harness._normalize_bash_windows_paths(raw),
            "cat -n C:/LLM/LM-Sanctuary/packages/oasis/plugins"
            "/sanctuary.oesp/scripts/sebile_mind.rhai",
        )
        self.assertEqual(
            openhands_harness._normalize_bash_windows_paths(
                r'cat "C:\Program Files\Oasis\mind.rhai" && echo \keep'
            ),
            'cat "C:/Program Files/Oasis/mind.rhai" && echo \\keep',
        )
        self.assertEqual(
            openhands_harness._normalize_bash_windows_paths("cd C:/repo && pwd"),
            "cd C:/repo && pwd",
        )

    def test_sanctuary_security_analyzer_gates_mutations_and_duplicates(self):
        from types import SimpleNamespace
        from openhands.sdk.security.risk import SecurityRisk

        seen: set[str] = set()
        analyzer = openhands_harness.SanctuarySecurityAnalyzer(
            predicate=lambda ev: (
                openhands_harness._action_signature(ev.tool_name, {"command": ev.action.command}) in seen
                or not openhands_harness.is_readonly_action(ev)
            )
        )
        ro_ev = SimpleNamespace(tool_name="terminal", action=SimpleNamespace(command="git status --short"))
        mut_ev = SimpleNamespace(tool_name="terminal", action=SimpleNamespace(command="rm -f app.py"))
        self.assertEqual(analyzer.security_risk(ro_ev), SecurityRisk.LOW)
        self.assertEqual(analyzer.security_risk(mut_ev), SecurityRisk.HIGH)
        seen.add(openhands_harness._action_signature("terminal", {"command": "git status --short"}))
        self.assertEqual(analyzer.security_risk(ro_ev), SecurityRisk.HIGH)

    def test_active_run_accepts_steering_without_starting_new_run(self):
        class Conv:
            def __init__(self):
                self.messages: list[str] = []

            def send_message(self, text):
                self.messages.append(text)

        conv = Conv()
        entry = {"conv": conv}
        openhands_harness._register_run("steer_session", entry)
        try:
            self.assertTrue(
                openhands_harness.steer_active_run(
                    "steer_session",
                    "Continue with the pinned next action.",
                )
            )
            self.assertEqual(
                conv.messages,
                ["Continue with the pinned next action."],
            )
        finally:
            openhands_harness._unregister_run("steer_session", entry)
            from sanctuary.tools import tools as tools_mod

            with tools_mod.session_tool_calls_lock:
                tools_mod.session_harness_states.pop("steer_session", None)

    def test_context_overflow_classifier_is_narrow(self):
        self.assertTrue(
            openhands_harness._is_context_overflow_error(
                "This model's maximum input context length is 8192 tokens"
            )
        )
        self.assertTrue(
            openhands_harness._is_context_overflow_error("MaxBudgetReached")
        )
        self.assertFalse(openhands_harness._is_context_overflow_error("tool failed"))

    def test_mutation_requirement_distinguishes_inspection_from_implementation(self):
        self.assertTrue(
            openhands_harness._requires_workspace_mutation(
                "Improve friendly_sandbox.rhai"
            )
        )
        self.assertTrue(
            openhands_harness._requires_workspace_mutation(
                "Fix the procedure routing"
            )
        )
        self.assertFalse(
            openhands_harness._requires_workspace_mutation(
                "Inspect script_vm.rs and explain the context API"
            )
        )
        self.assertFalse(
            openhands_harness._requires_workspace_mutation(
                "Verify the pipeline"
            )
        )

    @unittest.skipUnless(
        openhands_harness._SHELL_KIND in ("bash", "sh"),
        "path recovery terminal test requires bash",
    )
    def test_terminal_missing_file_suggests_unique_workspace_match(self):
        from openhands.tools.terminal.definition import TerminalAction

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            actual = root / "packages/oasis/plugins/core.oesm/scripts/friendly_sandbox.rhai"
            actual.parent.mkdir(parents=True)
            actual.write_text("fn main() {}", encoding="utf-8")
            executor = openhands_harness.GitBashTerminalExecutor(str(root))
            try:
                obs = executor(TerminalAction(
                    command="cat packages/oasis/plugins/staging.oesl/scripts/friendly_sandbox.rhai"
                ))
            finally:
                executor.close()
            self.assertTrue(obs.is_error)
            self.assertIn("Path recovery: unique workspace match", obs.text)
            self.assertIn(str(actual), obs.text)

    @unittest.skipUnless(
        os.name == "nt" and openhands_harness._SHELL_KIND in ("bash", "sh"),
        "absolute Windows path test requires Git Bash",
    )
    def test_terminal_reads_absolute_backslash_path_through_bash(self):
        from openhands.tools.terminal.definition import TerminalAction

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "mind script.rhai"
            target.write_text("fn on_tick() {}", encoding="utf-8")
            executor = openhands_harness.GitBashTerminalExecutor(tmpdir)
            try:
                obs = executor(TerminalAction(command=f'cat "{target}"'))
            finally:
                executor.close()
            self.assertFalse(obs.is_error, obs.text)
            self.assertIn("fn on_tick() {}", obs.text)
            self.assertIn(str(target).replace("\\", "/"), obs.command)

    def test_readonly_shell_chaining_is_auto_executable(self):
        self.assertTrue(
            openhands_harness._is_readonly_shell_cmd(
                "cd C:/LLM/LM-Sanctuary && cat packages/oasis/plugins/core.oesm/scripts/friendly_sandbox.rhai"
            )
        )
        self.assertTrue(
            openhands_harness._is_readonly_shell_cmd(
                'find packages/oasis -name "*.rhai" -type f'
            )
        )
        self.assertTrue(
            openhands_harness._is_readonly_shell_cmd(
                "cd /c/LLM/LM-Sanctuary && "
                ".venv/Scripts/python.exe -m unittest "
                "tests.sanctuary.test_transmission_and_coding.OrchestratorBatonTest."
                "test_orchestrator_baton_fast_to_deep_kickdown_and_deep_to_fast_handoff "
                "-v 2>&1 | tail -80"
            )
        )
        self.assertTrue(
            openhands_harness._is_readonly_shell_cmd("pytest tests/sanctuary/test_harness_gearing.py -q")
        )
        self.assertTrue(
            openhands_harness._is_readonly_shell_cmd("node --test tests/browser/*.test.js")
        )
        self.assertFalse(
            openhands_harness._is_readonly_shell_cmd(
                "cd C:/repo && rm -rf tmp"
            )
        )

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

    def test_builtin_subagents_have_compact_contracts(self):
        by_name = {
            spec["name"]: spec["system_prompt"]
            for spec in openhands_harness._SANCTUARY_BUILTIN_SUBAGENTS
        }
        for name in ("researcher", "implementer", "verifier"):
            self.assertIn(name, by_name)
            self.assertIn("JSON", by_name[name])
            self.assertIn('"n":', by_name[name])

    def test_core_coding_modules_have_zero_regex(self):
        for mod in (openhands_harness, v1_client, transmission, coding_tools, plan_state):
            self.assertNotIn("re", mod.__dict__, f"{mod.__name__} must stay zero-regex")

    def test_planning_shift_selects_openhands_readonly(self):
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
            patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            patch("sanctuary.core.v1_client.get_v1_settings", return_value={"base_url": "https://api.example.com/v1", "routing_policy": "auto"}),
            patch.object(
                openhands_harness,
                "run_turn",
                return_value=("Error: [OpenHands] HTTP 502 Bad Gateway", []),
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
            self.assertIn("[OpenHands]", final_text)
            self.assertIn("HTTP 502 Bad Gateway", final_text)
            runner._post_llm_request.assert_not_called()

    def test_single_agents_md_loader_and_in_app_injection(self):
        loaded = program_config.load_agents_md()
        self.assertIn("Material conditions first", loaded)
        self.assertNotIn("<!-- Tip:", loaded)
        self.assertNotIn("argument-hint:", loaded)

        disabled = openhands_harness.compute_disabled_project_skills(str(SANCTUARY_DIR.parents[1]), "fix bug")
        self.assertIn("agents", disabled)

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

                    # gemma4 is not in US /v1/models, so it must be filtered out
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

        # Verify non-tool legacy completion paths now enter the primary OpenHands turn.
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = __import__("threading").RLock()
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

        def _fake_turn(_instruction, **kwargs):
            captured.update(kwargs)
            return "Fixed cleanly.", []

        with (
            patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            patch("sanctuary.core.v1_client.get_v1_settings", return_value={"base_url": "https://api.greenpt.ai/v1", "routing_policy": "auto"}),
            patch.object(openhands_harness, "run_turn", side_effect=_fake_turn),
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
            self.assertEqual(captured["tool_band"], "coding")
            self.assertEqual(captured["program_id"], "sebile")

    def test_system_settings_does_not_stamp_cloud_token_overrides(self):
        from shell.app import app
        from sanctuary.routes import system as system_mod
        import sanctuary.variables.settings as vs

        with tempfile.TemporaryDirectory() as tmpdir:
            vars_dir = Path(tmpdir)
            settings_file = vars_dir / "project_settings.json"
            settings_file.write_text(json.dumps({"cloud_context_tokens": 262144, "cloud_max_output_tokens": 32768}), encoding="utf-8")
            with (
                patch.object(vs, "VARIABLES_DIR", str(vars_dir)),
                patch("sanctuary.runners.program.get_active_program", return_value="sebile"),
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

    def test_prompt_static_before_variable_and_shared_webpage_scope(self):
        from sanctuary.core.plan_state import activate_plan

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = __import__("threading").RLock()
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
            patch("sanctuary.core.skill_retriever.retrieve_matched_skill_records", return_value=[]),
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
        # Older shared webpage keeps its preview intact; only current turn is stripped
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
        runner._lock = __import__("threading").RLock()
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
            patch("sanctuary.core.skill_retriever.retrieve_matched_skill_records", return_value=[]),
        ):
            msgs_1 = adapter.get_openai_messages("SYS", "", cloud_gear=False)
            joined_1 = "\n".join(str(m.get("content") or "") for m in msgs_1)
            # Last 3 exchanges (turns 3, 4, 5) and completed tool context from turn 5 must survive
            self.assertIn("User turn 4", joined_1)
            self.assertIn("User turn 5", joined_1)
            self.assertIn("Program reply 5", joined_1)
            self.assertIn("<tool_context>", joined_1)
            self.assertIn("Found Sanctuary docs", joined_1)
            self.assertNotIn("finish", joined_1)
            cut_id_1 = runner._get_memory_meta("s_trim").get("history_cut_msg_id")
            self.assertTrue(cut_id_1)

            # On next turn even with a smaller post_injection, cut must not oscillate backward
            adapter2 = OsHistoryAdapter(runner, "s_trim", None, None, None)
            with patch.object(adapter2, "_get_chat_budget", return_value=4096):
                msgs_2 = adapter2.get_openai_messages("SYS", "", cloud_gear=False)
            joined_2 = "\n".join(str(m.get("content") or "") for m in msgs_2)
            self.assertNotIn("User turn 0", joined_2)

    def test_openhands_no_duplicate_persona_and_no_false_positive_casual_shifts(self):
        from sanctuary.core.skill_retriever import _keyword_match, _get_skill_registry
        from openhands.sdk import LLM, Agent, AgentContext
        from openhands.tools.file_editor import FileEditorTool
        from openhands.sdk import Tool

        dummy_llm = LLM(model="openai/local-llm", api_key="local", base_url="http://127.0.0.1:1234/v1", native_tool_calling=False, stream=False)
        agent = Agent(
            llm=dummy_llm,
            persona="UNIQUE_SEBILE_PERSONA_MARKER",
            include_default_tools=["FinishTool"],
            security_policy_filename="",
            system_prompt_kwargs={"llm_security_analyzer": False},
            tools=[Tool(name=FileEditorTool.name)],
            agent_context=AgentContext(
                system_message_suffix="# ASSISTANT IDENTITY & VOICE (MANDATORY)\nStay in character.",
                load_project_skills=False,
                load_user_skills=False,
            ),
        )
        self.assertEqual(agent.static_system_message.count("UNIQUE_SEBILE_PERSONA_MARKER"), 1)
        self.assertEqual((agent.agent_context.system_message_suffix or "").count("UNIQUE_SEBILE_PERSONA_MARKER"), 0)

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
                # 1. Lorebooks must NOT fire on scraped tool text, shared preview text, or assistant single-word echoes
                b_lore, a_lore = get_active_lore("fixture_prog", hist, programs_dir=tmpdir)
                self.assertEqual(b_lore + a_lore, [])

                # 2. Genuine distress user message triggers bounded lorebook guidance (<= 3 entries, <= 2400 chars)
                distress_hist = [{"id": "u1", "role": "user", "text": "I'm having a panic attack and can't breathe, my racing thoughts won't stop"}]
                b_dist, a_dist = get_active_lore("fixture_prog", distress_hist, programs_dir=tmpdir)
                joined_dist = "\n\n".join(b_dist + a_dist)
                self.assertGreater(len(b_dist + a_dist), 0)
                self.assertLessEqual(len(b_dist + a_dist), 3)
                self.assertLessEqual(len(joined_dist), 2500)

                # 3. Weak conversational stopwords alone must not trigger entries with strong keys
                casual_hist = [{"id": "u2", "role": "user", "text": "Should we always believe this plan will start?"}]
                b_cas, a_cas = get_active_lore("fixture_prog", casual_hist, programs_dir=tmpdir)
                self.assertEqual(b_cas + a_cas, [])

    def test_context_budget_and_vector_query_preserve_followup(self):
        from sanctuary.utils.utils import _build_vector_query

        hist = self._article_followup_history()
        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = __import__("threading").RLock()
        runner.program_id = "sebile"
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner.generating_sessions = set()
        runner.sessions_history = {"s_article": hist}

        # Even if giant supplemental lore + RAG fire simultaneously, recent dialogue & article body survive intact
        huge_lore = ["LORE_FLOOD " * 1800]
        huge_rag = "RAG_FLOOD " * 1200
        adapter = OsHistoryAdapter(runner, "s_article", None, None, None)
        with (
            patch.object(adapter, "_get_chat_budget", return_value=4096),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.tools.lorebook.get_active_lore", return_value=(huge_lore, [])),
            patch("sanctuary.tools.journals.match_journals", return_value=[]),
            patch("sanctuary.core.skill_retriever.retrieve_matched_skill_records", return_value=[]),
        ):
            msgs = adapter.get_openai_messages("STATIC_SYS_PROMPT", huge_rag, cloud_gear=False)

        joined_msgs = "\n".join(str(m.get("content") or "") for m in msgs)
        self.assertIn("Pakistani brigades arrived in Riyadh to guard Aramco oil infrastructure", joined_msgs)
        self.assertIn("The Islamic NATO is and will always be a coercive apparatus.", joined_msgs)
        self.assertIn("Can you summarize the article in 30 words or less?", joined_msgs)
        self.assertIn("<system_turn_context", joined_msgs)

        # Vector query excludes assistant narration, tool outputs, and third-party shared post bodies
        vq = _build_vector_query(hist)
        self.assertIn("Can you summarize the article in 30 words or less?", vq)
        self.assertNotIn("wings shimmering", vq)
        self.assertNotIn("Preview with trauma", vq)
        self.assertNotIn("Pakistani brigades", vq)

    def test_memory_pipeline_runs_after_generating_sessions_cleared(self):
        from sanctuary.runners.runner import OpenSourceRunner

        os_runner = OpenSourceRunner.__new__(OpenSourceRunner)
        os_runner._lock = __import__("threading").RLock()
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

    def test_oasis_scoping_and_sanitized_harness_logging(self):
        self.assertFalse(openhands_harness._needs_oasis_mcp("Fix the toggle_brazier.rhai script and game_state.rs"))
        self.assertTrue(openhands_harness._needs_oasis_mcp("Sculpt a new brazier mesh in Blender and bake PBR maps"))
        self.assertTrue(openhands_harness._is_readonly_shell_cmd("python -m oasis.cli inspect --form core:item_pillar"))
        self.assertFalse(openhands_harness._is_readonly_shell_cmd("python -m oasis.cli build-prop --form core:item_pillar --glb p.glb"))

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "sanctuary_harness.log")
            written = openhands_harness._write_harness_log(
                {
                    "ts": 1000,
                    "session_id": "s/traj",
                    "turns": 2,
                    "tool_calls": 2,
                    "status": "finished",
                    "error_tools": [["terminal", "path_not_found"]],
                },
                log_path=log_path,
            )
            self.assertEqual(written, log_path)
            files = list(Path(tmpdir).iterdir())
            self.assertEqual(files, [Path(log_path)])
            with open(log_path, "r", encoding="utf-8") as f:
                record = json.loads(f.readline())
            self.assertEqual(record["session_id"], "s_traj")
            self.assertEqual(record["phase"], "coding_run")
            self.assertIsNone(record["verified"])
            self.assertEqual(record["error_codes"], [["terminal", "path_not_found"]])
            self.assertNotIn("args", record)
            self.assertNotIn("output", record)

    def test_harness_log_target_does_not_depend_on_imported_test_modules(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = str(Path(tmpdir) / "harness.log")
            with patch.object(openhands_harness, "_HARNESS_LOG_PATH", target), patch.dict(
                os.environ, {"SANCTUARY_HARNESS_LOG_PATH": ""}
            ):
                self.assertEqual(openhands_harness._resolve_harness_log_target(None), Path(target))
                openhands_harness._write_harness_log({"status": "error"})
                self.assertEqual(json.loads(Path(target).read_text(encoding="utf-8"))["status"], "error")

    def test_harness_debug_keeps_events_and_model_report_together(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            events = [
                {"kind": "MessageEvent", "prompt": "private prompt"},
                {"kind": "ActionEvent", "action": {"command": "private tool argument"}},
                {
                    "kind": "MessageEvent", "source": "agent",
                    "llm_message": {"content": [{"text": "I had to stop."}]},
                },
            ]
            model_report = openhands_harness._working_model_report(events)
            run_report = {
                "summary": {"status": "stopped", "stop_reason": "step_limit"},
                "model_report": model_report,
                "user_report": "I had to stop after reaching the step limit.",
            }
            path = openhands_harness._write_harness_debug(
                run_report, events, log_path=str(Path(tmpdir) / "harness.log"),
            )
            result = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(result["events"], events)
            self.assertEqual(result["model_report"], "I had to stop.")
            self.assertEqual(result["user_report"], run_report["user_report"])
            if os.name != "nt":
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(openhands_harness._working_model_report(events[:2]), "")

    def test_cloud_exploration_budget_scales_with_model_context(self) -> None:
        self.assertEqual(openhands_harness._exploration_file_budget(131072), 8)
        self.assertEqual(openhands_harness._exploration_file_budget(4096), 2)
        self.assertEqual(openhands_harness._file_view_budget("src/app.py", 131072), (320, 32000))
        self.assertEqual(openhands_harness._file_view_budget("src/app.py", 8192), (60, 6000))
        self.assertFalse(openhands_harness._exploration_budget_reached(7, set(), 8, readonly_limit=12))
        self.assertTrue(openhands_harness._exploration_budget_reached(12, set(), 8, readonly_limit=12))

    def test_duplicate_action_rejection_replays_the_prior_observation(self) -> None:
        with patch.dict(os.environ, {"LOCAL_CONTEXT": "8192"}):
            self.assertEqual(openhands_harness._exploration_file_budget(), 2)
        with patch.dict(os.environ, {"LOCAL_CONTEXT": "16384"}):
            self.assertEqual(openhands_harness._exploration_file_budget(), 4)
        with patch.dict(os.environ, {"LOCAL_CONTEXT": "65536"}):
            self.assertEqual(openhands_harness._exploration_file_budget(), 6)
        live_ids: dict[str, int] = {}
        self.assertEqual(openhands_harness._next_live_call_id("toolu_04", live_ids), "toolu_04")
        self.assertEqual(openhands_harness._next_live_call_id("toolu_04", live_ids), "toolu_04_2")
        self.assertEqual(openhands_harness._next_live_call_id("toolu_04", live_ids), "toolu_04_3")
        message = openhands_harness._duplicate_action_rejection(
            "packages/oasis/engine/crates/oasis-game/src/script_vm.rs"
        )
        self.assertIn("Do not repeat the command", message)
        self.assertIn("Prior observation:", message)
        self.assertIn("script_vm.rs", message)
        self.assertIn(
            "STOP REPEATING",
            openhands_harness._duplicate_action_rejection(
                "same observation",
                repeated=True,
            ),
        )
        stopped = openhands_harness._format_repeated_action_stop([
            {
                "type": "call",
                "name": "terminal",
                "args": {"command": "find packages/oasis -name script_vm.rs"},
            }
        ])
        self.assertIn("stopped a repeated-action loop", stopped)
        self.assertIn("terminal(find packages/oasis", stopped)
        reused = openhands_harness._completed_action_result(
            "start\n[Full output: .openhands/raw_logs/event_9.txt; use file_editor]\nend",
            "event_9",
        )
        self.assertIn(".openhands/raw_logs/event_9.txt", reused)
        self.assertIn("Choose the needed lines", reused)
        self.assertIn("instead of repeating", reused)

    def test_harness_log_rotates_by_size(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "sanctuary_harness.log"
            original_limit = openhands_harness._HARNESS_LOG_MAX_BYTES
            openhands_harness._HARNESS_LOG_MAX_BYTES = 120
            try:
                for index in range(5):
                    openhands_harness._write_harness_log(
                        {"ts": index, "session_id": f"s_{index}", "status": "finished"},
                        log_path=str(log_path),
                    )
            finally:
                openhands_harness._HARNESS_LOG_MAX_BYTES = original_limit
            self.assertTrue(log_path.exists())
            self.assertTrue(Path(f"{log_path}.1").exists())

    def test_large_observations_offload_by_event_id_and_remain_inspectable(self):
        from openhands.sdk.event import ObservationEvent
        from openhands.tools.file_editor.definition import FileEditorAction, FileEditorObservation
        from openhands.tools.terminal.definition import TerminalObservation

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            raw = "\n".join(
                f"2026-12-07T18:56:{idx:02d} worker output line {idx}"
                for idx in range(80)
            )
            event = ObservationEvent(
                id="event-terminal-42",
                observation=TerminalObservation.from_text(
                    raw,
                    command="pytest -q",
                    exit_code=1,
                ),
                action_id="action-42",
                tool_name="terminal",
                tool_call_id="call-42",
            )

            raw_path = openhands_harness._offload_observation_event(event, root)
            self.assertEqual(
                raw_path,
                root / ".openhands" / "raw_logs" / "event-terminal-42.txt",
            )
            self.assertEqual(raw_path.read_text(encoding="utf-8"), raw)

            llm_message = openhands_harness._compact_observation_event(event).to_llm_message()
            inline = "".join(item.text for item in llm_message.content if hasattr(item, "text"))
            self.assertLessEqual(len(inline), openhands_harness._MAX_CMD_OUTPUT_CHARS)
            self.assertIn("event-terminal-42", inline)
            self.assertIn("file_editor", inline)

            file_event = ObservationEvent(
                id="event-file-43",
                observation=FileEditorObservation.from_text(
                    "\n".join(f"{idx}\tcontent {idx}" for idx in range(200)),
                    command="view",
                    path="large.txt",
                ),
                action_id="action-43",
                tool_name="file_editor",
                tool_call_id="call-43",
            )
            # file_editor views are bounded once at the tool executor and never middle-truncated in the condenser
            self.assertIsNone(openhands_harness._offload_observation_event(file_event, root))
            self.assertIs(openhands_harness._compact_observation_event(file_event), file_event)

            short_lines = "x\n" * 151
            line_event = ObservationEvent(
                id="event-line-threshold",
                observation=TerminalObservation.from_text(
                    short_lines,
                    command="printf lines",
                    exit_code=0,
                ),
                action_id="action-lines",
                tool_name="terminal",
                tool_call_id="call-lines",
            )
            line_path = openhands_harness._offload_observation_event(line_event, root)
            self.assertTrue(line_path.is_file())
            self.assertEqual(line_path.name, "event-line-threshold.txt")

            reader = openhands_harness.SanctuaryFileEditorExecutor(str(root))
            ranged = reader(
                openhands_harness.SanctuaryFileEditorAction(
                    command="view",
                    path=".openhands/raw_logs/event-terminal-42.txt",
                    view_range=[31, 32],
                )
            )
            self.assertFalse(ranged.is_error)
            self.assertIn("line 30", ranged.text)
            self.assertIn("line 31", ranged.text)
            raw_dir = root / ".openhands" / "raw_logs"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_file = raw_dir / "event-nested.txt"
            raw_file.write_text("\n".join(f"raw line {idx}" for idx in range(1, 81)), encoding="utf-8")
            raw_obs = reader(
                FileEditorAction(command="view", path=str(raw_file))
            )
            self.assertIn("Raw event log opened as lines 1-20", raw_obs.text)
            self.assertNotIn("raw line 21", raw_obs.text)
            raw_event = ObservationEvent(
                id="event-raw-read",
                observation=raw_obs,
                action_id="action-raw-read",
                tool_name="file_editor",
                tool_call_id="call-raw-read",
            )
            self.assertIsNone(openhands_harness._offload_observation_event(raw_event, root))
            compacted = openhands_harness._compact_observation_event(raw_event)
            self.assertIs(compacted, raw_event)

            long_source = root / "long_source.rs"
            long_source.write_text(
                "\n".join(f"fn item_{idx}() {{}}" for idx in range(1, 241)),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"LOCAL_CONTEXT": "16384"}):
                whole_view = reader(FileEditorAction(command="view", path=str(long_source)))
                ranged_view = reader(
                    FileEditorAction(
                        command="view",
                        path=str(long_source),
                        view_range=[41, 200],
                    )
                )
            self.assertIn("Whole-file view bounded to 80 lines", whole_view.text)
            self.assertNotIn("fn item_81()", whole_view.text)
            self.assertIn("File view bounded to 80 lines", ranged_view.text)
            self.assertIn("Continue with view_range [121, 200]", ranged_view.text)
            self.assertNotIn("fn item_121()", ranged_view.text)

    def test_state_vector_condenser_pins_goal_and_typed_action_vectors(self):
        from openhands.sdk.context.view import View
        from openhands.sdk.event import ActionEvent, MessageEvent, ObservationEvent
        from openhands.sdk.llm import Message, MessageToolCall, TextContent
        from openhands.tools.file_editor.definition import FileEditorObservation
        from openhands.tools.terminal.definition import TerminalAction, TerminalObservation

        condenser = openhands_harness.StateVectorCondenser(
            keep_first=1,
        )
        user = MessageEvent(
            id="user-objective",
            source="user",
            llm_message=Message(
                role="user",
                content=[TextContent(text="Fix the parser and verify the focused tests")],
            ),
        )
        edit_action = ActionEvent(
            id="edit-action",
            thought=[],
            action=openhands_harness.SanctuaryFileEditorAction(
                command="str_replace",
                path="src/parser.py",
                old_str="old",
                new_str="new",
            ),
            tool_name="file_editor",
            tool_call_id="edit-call",
            tool_call=MessageToolCall(
                id="edit-call",
                name="file_editor",
                arguments="{}",
                origin="completion",
            ),
            llm_response_id="response-edit",
        )
        edit_observation = ObservationEvent(
            id="event_14",
            observation=FileEditorObservation.from_text(
                "File updated successfully",
                command="str_replace",
                path="src/parser.py",
                old_content="alpha\nold\nomega",
                new_content="alpha\nnew\nreplacement\nomega",
            ),
            action_id="edit-action",
            tool_name="file_editor",
            tool_call_id="edit-call",
        )
        command_action = ActionEvent(
            id="command-action",
            thought=[],
            action=TerminalAction(command="pytest tests/test_parser.py"),
            tool_name="terminal",
            tool_call_id="command-call",
            tool_call=MessageToolCall(
                id="command-call",
                name="terminal",
                arguments="{}",
                origin="completion",
            ),
            llm_response_id="response-command",
        )
        command_observation = ObservationEvent(
            id="event_15",
            observation=TerminalObservation.from_text(
                "FAILED tests/test_parser.py::test_case\n2 failed, 3 passed",
                command="pytest tests/test_parser.py",
                exit_code=1,
            ),
            action_id="command-action",
            tool_name="terminal",
            tool_call_id="command-call",
        )

        result = condenser.condense(
            View(
                events=[
                    user,
                    edit_action,
                    edit_observation,
                    command_action,
                    command_observation,
                ]
            )
        )
        self.assertIsInstance(result, View)
        self.assertIsInstance(
            result.events[1],
            openhands_harness.StateVectorObservationEvent,
        )
        state = result.events[1].state_text
        self.assertIn("=== GOAL STATE ===", state)
        self.assertIn("OBJECTIVE: Fix the parser and verify the focused tests", state)
        self.assertIn("[EDIT] src/parser.py (L2-3) | REF: event_14", state)
        self.assertIn(
            "[CMD] `pytest tests/test_parser.py` -> EXIT: 1 (2 failed) | REF: event_15",
            state,
        )

        condenser.recent_vectors = [f"- existing {idx}" for idx in range(9)]
        condenser._sync_state(View(events=result.events[2:]))
        self.assertLessEqual(len(condenser.recent_vectors), 7)
        restored = openhands_harness.StateVectorCondenser.model_validate(
            condenser.model_dump()
        )
        self.assertEqual(restored.objective, condenser.objective)
        self.assertEqual(restored.recent_vectors, condenser.recent_vectors)

    def test_state_vector_preserves_read_evidence_after_condensation(self):
        from openhands.sdk import LLM
        from openhands.sdk.agent.utils import prepare_llm_messages
        from openhands.sdk.context.view import View
        from openhands.sdk.event import ActionEvent, Condensation, MessageEvent, ObservationEvent
        from openhands.sdk.llm import Message, MessageToolCall, TextContent
        from openhands.tools.file_editor.definition import FileEditorObservation

        user = MessageEvent(
            id="objective", source="user",
            llm_message=Message(role="user", content=[TextContent(text="Fix the parser")]),
        )
        action = ActionEvent(
            id="read-action", thought=[TextContent(text="This parser handles the input.")],
            action=openhands_harness.SanctuaryFileEditorAction(
                command="view", path="src/parser.py", view_range=[10, 20],
            ),
            tool_name="file_editor", tool_call_id="read-call",
            tool_call=MessageToolCall(id="read-call", name="file_editor", arguments="{}", origin="completion"),
            llm_response_id="read-response",
        )
        observation = ObservationEvent(
            id="read-result", action_id="read-action", tool_name="file_editor", tool_call_id="read-call",
            observation=FileEditorObservation.from_text(
                "L12: def parse_input(value):", command="view", path="src/parser.py",
            ),
        )
        condenser = openhands_harness.StateVectorCondenser(keep_first=0)
        condenser.condense(View(events=[user, action, observation]))
        condensed = condenser.condense(View(events=[user]))
        state = next(e.state_text for e in condensed.events if isinstance(e, openhands_harness.StateVectorObservationEvent))
        self.assertIn("src/parser.py", state)
        self.assertIn("L12: def parse_input(value):", state)
        self.assertIn("REF: read-result", state)
        self.assertIn("MODEL NOTE (unverified): This parser handles the input.", state)

        llm = LLM(model="openai/test", api_key="test", base_url="https://example.invalid/v1", stream=False)
        pipeline = openhands_harness._build_compaction_pipeline(
            {"is_local": True, "api_key": "test"}, llm, keep_first=0,
        )
        events = [user, action, observation] + [
            MessageEvent(
                id=f"message-{i}", source="user",
                llm_message=Message(role="user", content=[TextContent(text=f"Continue {i}")]),
            )
            for i in range(10)
        ]
        response = MagicMock(id="summary-response")
        response.message.content = [TextContent(text="Summary without read details.")]
        with patch.object(LLM, "generate", return_value=response):
            result = prepare_llm_messages(View(events=events), condenser=pipeline, llm=llm)
        self.assertIsInstance(result, Condensation)
        self.assertIn("read-result", result.forgotten_event_ids)
        view = View(events=events)
        view.append_event(result)
        messages = prepare_llm_messages(view, condenser=pipeline, llm=llm)
        self.assertIsInstance(messages, list)
        self.assertTrue(any(
            "L12: def parse_input(value):" in part.text
            for message in messages for part in message.content
            if isinstance(part, TextContent)
        ))

        edit_action = ActionEvent(
            id="edit-action", thought=[],
            action=openhands_harness.SanctuaryFileEditorAction(
                command="str_replace", path="src/parser.py", old_str="old", new_str="new",
            ),
            tool_name="file_editor", tool_call_id="edit-call",
            tool_call=MessageToolCall(id="edit-call", name="file_editor", arguments="{}", origin="completion"),
            llm_response_id="edit-response",
        )
        edit_result = ObservationEvent(
            id="edit-result", action_id="edit-action", tool_name="file_editor", tool_call_id="edit-call",
            observation=FileEditorObservation.from_text(
                "Updated", command="str_replace", path="src/parser.py", old_content="old", new_content="new",
            ),
        )
        result = condenser.condense(View(events=[user, action, observation, edit_action, edit_result]))
        state = next(e.state_text for e in result.events if isinstance(e, openhands_harness.StateVectorObservationEvent))
        self.assertNotIn("L12: def parse_input(value):", state)
        self.assertIn("[EDIT] src/parser.py", state)

    def test_harness_compiles_raw_turn_state(self):
        initial, followup = openhands_harness._compile_turn_input(
            "Continue the fix",
            history=[
                {"id": "u1", "role": "user", "text": "Fix parser.py"},
                {
                    "id": "p1",
                    "role": "program",
                    "text": "",
                    "technical_summary": "Read parser.py and reproduced the failure.",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "call",
                            "name": "file_editor",
                            "args": {"command": "view", "path": "parser.py"},
                        },
                        {
                            "id": "c1",
                            "type": "response",
                            "name": "file_editor",
                            "response": "file contents",
                        },
                    ],
                },
                {"id": "u2", "role": "user", "text": "Continue the fix"},
            ],
            coding=True,
            continuation=False,
            memory_context="User prefers concise reports.",
            turn_directive="Verify the focused test.",
            prior_coding_turn=True,
            coding_meta={
                "last_coding_turn": {
                    "objective": "Fix parser.py",
                    "latest_direction": "Verify the focused test.",
                    "technical_summary": "Read parser.py.",
                    "edited_files": [],
                    "read_files": ["parser.py"],
                    "oasis_forms": [],
                }
            },
            prefetched_results=[("http_probe", {"url": "https://example.test"}, "ok")],
            visual_context="",
            matched_skill_context="",
        )
        self.assertIn("Recent relationship and memory context", initial)
        self.assertIn("=== WORKING HANDOFF ===", initial)
        self.assertIn("ORIGINAL GOAL: Fix parser.py", initial)
        self.assertIn("LATEST DIRECTION: Verify the focused test.", initial)
        self.assertIn("PROGRESS: Read parser.py.", initial)
        self.assertIn("FILES: parser.py", initial)
        self.assertIn("[file_editor] view parser.py -> OK | REF: c1", initial)
        self.assertNotIn("Recent conversation context", initial)
        self.assertIn("Prefetched http_probe", initial)
        self.assertTrue(initial.endswith("Verify the focused test."))
        self.assertTrue(followup.endswith("Verify the focused test."))

    def test_coding_handoff_replaces_raw_turn_replay_with_bounded_reference(self):
        history = [
            {"id": "u0", "role": "user", "text": "Fix the parser."},
            {
                "id": "p0",
                "role": "program",
                "text": "*verbose roleplay that should not be replayed*",
                "technical_summary": "Reproduced the parser failure.",
                "tool_calls": [
                    {
                        "id": "cmd0",
                        "type": "call",
                        "name": "terminal",
                        "args": {"command": "pytest " + ("tests/parser " * 30)},
                    },
                    {
                        "id": "cmd0",
                        "type": "response",
                        "name": "terminal",
                        "response": "FAILED parser::test_case " + ("noise " * 100),
                    },
                ],
            },
            {
                "id": "u1",
                "role": "user",
                "text": "Keep the public API stable while fixing it.",
            },
            {
                "id": "p1",
                "role": "program",
                "text": "Raw assistant transcript " + ("detail " * 4000),
                "technical_summary": "Applied the fix in parser.py and ran the focused test.",
            },
            {"id": "u2", "role": "user", "text": "Now add the regression test."},
        ]

        initial, followup = openhands_harness._compile_turn_input(
            "Now add the regression test.",
            history=history,
            coding=True,
            continuation=False,
            memory_context="A " + ("relationship detail " * 300),
            turn_directive="",
            prior_coding_turn=True,
            coding_meta={},
            prefetched_results=[],
            visual_context="",
            matched_skill_context="",
        )

        self.assertIn("ORIGINAL GOAL: Fix the parser.", initial)
        self.assertIn(
            "LATEST DIRECTION: Keep the public API stable while fixing it.",
            initial,
        )
        self.assertIn(
            "PROGRESS: Applied the fix in parser.py and ran the focused test.",
            initial,
        )
        self.assertIn("[terminal]", initial)
        self.assertIn("REF: cmd0", initial)
        self.assertNotIn("FAILED parser::test_case", initial)
        self.assertNotIn("noise noise", initial)
        self.assertNotIn("Raw assistant transcript", initial)
        self.assertNotIn("verbose roleplay", initial)
        self.assertLess(len(initial), 5000)
        self.assertIn("=== WORKING HANDOFF ===", followup)
        self.assertIn("CONTINUATION SUMMARY (mandatory)", followup)
        self.assertIn("RESUME: <objective and completed state> NEXT:", followup)
        self.assertIn("ORIGINAL GOAL: Fix the parser.", followup)
        self.assertNotIn("Raw assistant transcript", followup)

        first_turn, _ = openhands_harness._compile_turn_input(
            "Fix parser.py",
            history=[],
            coding=True,
            continuation=False,
            memory_context="",
            turn_directive="",
            prior_coding_turn=False,
            coding_meta={},
            prefetched_results=[],
            visual_context="",
            matched_skill_context="",
        )
        self.assertIn("ORIGINAL GOAL: Fix parser.py", first_turn)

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

    def test_state_vector_prefilters_large_terminal_logs(self):
        from openhands.sdk.context.view import View
        from openhands.sdk.event import ObservationEvent
        from openhands.tools.terminal.definition import TerminalObservation

        raw = "\n".join(
            [
                *(f"noise {idx}" for idx in range(170)),
                "Traceback (most recent call last):",
                "Exception: parser failed",
                "2 failed, 18 passed",
            ]
        )
        event = ObservationEvent(
            id="event_long_log",
            observation=TerminalObservation.from_text(
                raw,
                command="pytest",
                exit_code=1,
            ),
            action_id="action-long-log",
            tool_name="terminal",
            tool_call_id="call-long-log",
        )
        condenser = openhands_harness.StateVectorCondenser(keep_first=0)
        result = condenser.condense(View(events=[event]))
        filtered = next(
            item for item in result.events
            if isinstance(item, ObservationEvent)
        )
        self.assertNotIn("noise 100", filtered.observation.text)
        self.assertIn("Traceback", filtered.observation.text)
        self.assertIn("Exception: parser failed", filtered.observation.text)
        self.assertIn("2 failed, 18 passed", filtered.observation.text)
        self.assertIn("Locally filtered 173-line", filtered.observation.text)
        self.assertEqual(event.observation.text, raw)

    def test_compaction_pipeline_uses_existing_fast_model(self):
        from openhands.sdk import LLM
        from openhands.sdk.agent.utils import prepare_llm_messages
        from openhands.sdk.context.view import View
        from openhands.sdk.event import MessageEvent
        from openhands.sdk.llm import Message, TextContent

        fast_llm = LLM(
            model="openai/glm-5.3-flash",
            api_key="cloud",
            base_url="https://example.invalid/v1",
            stream=False,
        )

        for cfg, expected_size in (
            ({"is_local": True, "api_key": "local", "routing_policy": "local_only"}, 10),
            ({"is_local": False, "api_key": "cloud", "routing_policy": "auto"}, 28),
        ):
            pipeline = openhands_harness._build_compaction_pipeline(
                cfg,
                fast_llm,
                keep_first=4,
            )
            self.assertIsInstance(pipeline, openhands_harness.PipelineCondenser)
            self.assertIsInstance(
                pipeline.condensers[0],
                openhands_harness.StateVectorCondenser,
            )
            summarizer = pipeline.condensers[1]
            self.assertIsInstance(
                summarizer,
                openhands_harness.LLMSummarizingCondenser,
            )
            self.assertEqual(summarizer.max_size, expected_size)
            self.assertIs(summarizer.llm, fast_llm)

        view = View(events=[
            MessageEvent(
                id="startup-user",
                source="user",
                llm_message=Message(
                    role="user",
                    content=[TextContent(text="Fix the startup failure")],
                ),
            )
        ])
        pipeline = openhands_harness._build_compaction_pipeline(
            {"is_local": True, "routing_policy": "local_only", "api_key": "local"},
            fast_llm,
            keep_first=2,
        )
        messages = prepare_llm_messages(view, condenser=pipeline, llm=fast_llm)
        self.assertIsInstance(messages, list)
        self.assertTrue(
            any(
                "=== GOAL STATE ===" in part.text
                for message in messages
                for part in message.content
                if isinstance(part, TextContent)
            )
        )
        self.assertTrue(all(message.role in ("system", "user", "assistant", "tool") for message in messages))

    def test_cumulative_budget_decrement_and_hard_tool_cap(self):
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent, ObservationEvent
        from openhands.sdk.llm import TextContent

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "repo"
            repo.mkdir()
            ps = Path(tmpdir) / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-cap-test",
                    "greenpt_base_url": "https://example.invalid/v1",
                    "security_preset": "auto",
                    "routing_policy": "eco_flash",
                    "openhands_model": "glm-5.3",
                    "cloud_fast_model": "glm-5.3-flash",
                    "folders": [str(repo)],
                }),
                encoding="utf-8",
            )
            trace_path = str(Path(tmpdir) / "runs.jsonl")
            profile_path = str(Path(tmpdir) / "harness_profile.json")
            model_info = {
                "context_tokens": 32768,
                "max_output_tokens": 2048,
                "output_uncapped": False,
                "supports_reasoning_effort": False,
            }
            captured = {"callbacks": [], "max_iters_seen": [], "sent": [], "switches": [], "paused": 0}

            class FakeConv:
                def __init__(self, **kwargs):
                    captured["callbacks"] = kwargs.get("callbacks") or []
                    self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 5)
                    self.state = MagicMock()
                    self.state.execution_status = ConversationExecutionStatus.IDLE
                    self.state.events = []
                    self._paused = False

                def set_confirmation_policy(self, _p):
                    return None

                def send_message(self, msg):
                    captured["sent"].append(msg)

                def switch_llm(self, llm):
                    captured["switches"].append(llm.usage_id)

                def pause(self):
                    self._paused = True
                    captured["paused"] += 1
                    self.state.execution_status = ConversationExecutionStatus.PAUSED

                def close(self):
                    return None

                def run(self):
                    captured["max_iters_seen"].append(self.max_iteration_per_run)
                    self._paused = False
                    if len(captured["max_iters_seen"]) == 1:
                        # Emit 24 tool calls in one batch to trip max_tool_calls=24 (max_steps=5 -> max(24, int(5*1.5)))
                        for i in range(24):
                            act = MagicMock(spec=ActionEvent)
                            act.tool_name = "grep"
                            act.tool_call_id = f"tc_{i}"
                            act.llm_response_id = f"turn_{i // 6}"
                            act.action = {"pattern": "foo"}
                            obs = MagicMock(spec=ObservationEvent)
                            obs.tool_name = "grep"
                            obs.tool_call_id = f"tc_{i}"
                            obs.observation = MagicMock()
                            obs.observation.is_error = False
                            obs.observation.content = [TextContent(text="ok")]
                            for cb in captured["callbacks"]:
                                cb(act)
                                cb(obs)
                        self.state.execution_status = ConversationExecutionStatus.PAUSED
                        return
                    fin = MagicMock(spec=ActionEvent)
                    fin.tool_name = "finish"
                    fin.tool_call_id = "tc_fin"
                    fin.llm_response_id = "turn_fin"
                    fin.action = {"message": "Done."}
                    for cb in captured["callbacks"]:
                        cb(fin)
                    self.state.execution_status = ConversationExecutionStatus.FINISHED

            from sanctuary.tools import tools as tools_mod

            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(v1_client, "v1_unavailable_reason", return_value=""),
                patch.object(v1_client, "get_v1_model_info", return_value=model_info),
                patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                patch.object(openhands_harness, "_HARNESS_LOG_PATH", trace_path),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "_write_harness_debug"),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Wrapped up."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
            ):
                out, _ = openhands_harness.run_turn(
                    "Inspect the bug",
                    session_id="oh_cap_test",
                    gear="deep",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=5,
                    settings_path=str(ps),
                )
                sink = {}
                with patch.object(FakeConv, "run", side_effect=RuntimeError("test failure")):
                    error, _ = openhands_harness.run_turn(
                        "Inspect the bug", session_id="oh_exception_test", gear="deep",
                        tool_band="coding", path=str(repo), settings_path=str(ps),
                        checkpoint_sink=sink,
                    )
                self.assertIn("RuntimeError: test failure", error)
                self.assertEqual(sink["run_report"]["user_report"], error)
                self.assertEqual(sink["run_report"]["summary"]["stop_reason"], "exception:RuntimeError")

                def finish_without_response(conv):
                    conv.state.execution_status = ConversationExecutionStatus.FINISHED

                sink = {}
                with (
                    patch.object(FakeConv, "run", finish_without_response),
                    patch.object(openhands_harness, "get_agent_final_response", return_value=""),
                ):
                    empty, _ = openhands_harness.run_turn(
                        "Plan the fix", session_id="oh_empty_test", gear="deep",
                        tool_band="coding", path=str(repo), settings_path=str(ps),
                        checkpoint_sink=sink, is_plan_turn=True,
                    )
                self.assertIn("No final response produced", empty)
                self.assertEqual(sink["run_report"]["user_report"], empty)

            self.assertEqual(captured["max_iters_seen"][:2], [5, 3])
            self.assertTrue(any("Hard tool-call limit reached" in s for s in captured["sent"]))
            self.assertTrue(os.path.isfile(trace_path))
            self.assertIn("I had to stop after reaching the tool-call limit", out)

    def test_finish_without_required_edit_is_compact_error(self) -> None:
        self.assertTrue(
            openhands_harness._should_reject_unverified_finish(
                "finish",
                requires_workspace_mutation=True,
                has_mutated_files=False,
            )
        )

    def test_cloud_and_local_coding_keep_program_persona(self):
        from openhands.sdk.conversation.state import ConversationExecutionStatus

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "repo"
            repo.mkdir()
            ps = Path(tmpdir) / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-persona-test",
                    "greenpt_base_url": "https://example.invalid/v1",
                    "security_preset": "auto",
                    "routing_policy": "auto",
                    "openhands_model": "glm-5.3",
                    "folders": [str(repo)],
                }),
                encoding="utf-8",
            )
            model_info = {
                "context_tokens": 32768,
                "max_output_tokens": 2048,
                "output_uncapped": False,
                "supports_reasoning_effort": False,
            }
            seen_agents = []

            class FakeConv:
                def __init__(self, **kwargs):
                    seen_agents.append(kwargs["agent"])
                    self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 5)
                    self.state = MagicMock()
                    self.state.execution_status = ConversationExecutionStatus.FINISHED
                    self.state.events = []

                def set_confirmation_policy(self, _p):
                    return None

                def send_message(self, _m):
                    return None

                def close(self):
                    return None

                def run(self):
                    self.state.execution_status = ConversationExecutionStatus.FINISHED

            from sanctuary.tools import tools as tools_mod

            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(v1_client, "v1_unavailable_reason", return_value=""),
                patch.object(v1_client, "get_v1_model_info", return_value=model_info),
                patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Fixed."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
            ):
                openhands_harness.run_turn(
                    "Fix bug",
                    session_id="oh_cloud_persona_strip",
                    persona="I am Sebile.",
                    gear="deep",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=5,
                    settings_path=str(ps),
                    reuse_session=False,
                )

            self.assertEqual(len(seen_agents), 1)
            self.assertEqual(seen_agents[0].persona, "I am Sebile.")
            self.assertIn(
                "ASSISTANT IDENTITY & VOICE",
                seen_agents[0].agent_context.system_message_suffix,
            )

    def test_grep_executor_returns_up_to_25_snippets_and_ranks_by_match_count(self):
        from openhands.tools.grep.definition import GrepAction

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            heavy = root / "heavy.rs"
            light = root / "light.rs"
            heavy.write_text("\n".join(f"fn match_target_{i}() {{}}" for i in range(30)), encoding="utf-8")
            light.write_text("fn match_target_only_one() {}\n", encoding="utf-8")
            os.utime(heavy, (1000, 1000))
            os.utime(light, (2000, 2000))

            executor = openhands_harness.SanctuaryGrepExecutor(str(root))
            obs = executor(GrepAction(pattern="match_target"))
            self.assertFalse(obs.is_error)
            self.assertEqual(obs.matches[0], str(heavy.resolve()))
            heavy_lines = [
                ln for ln in obs.text.splitlines()
                if "fn match_target_" in ln and "_only_one" not in ln and ln.strip().startswith("L")
            ]
            self.assertEqual(len(heavy_lines), 25)

    def test_sanctuary_file_editor_self_resolving_paths_ranges_outline_and_mismatch(self):
        from openhands.tools.file_editor.definition import FileEditorAction

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sim_dir = root / "crates" / "oasis-sim" / "src"
            sim_dir.mkdir(parents=True)
            script_vm = sim_dir / "script_vm.rs"
            script_vm.write_text(
                "\n".join(f"fn helper_{i}() {{\n    let x = {i};\n}}" for i in range(1, 20)),
                encoding="utf-8",
            )

            executor = openhands_harness.SanctuaryFileEditorExecutor(str(root))

            # 1. Relative path works directly
            rel_obs = executor(FileEditorAction(command="view", path="crates/oasis-sim/src/script_vm.rs", view_range=[1, 6]))
            self.assertFalse(rel_obs.is_error)
            self.assertIn("fn helper_1()", openhands_harness._obs_text_value(rel_obs))

            # 2. Wrong directory + unique basename match auto-opens on view
            auto_obs = executor(FileEditorAction(command="view", path="crates/oasis-core/src/script_vm.rs", view_range=[1, 4]))
            self.assertFalse(auto_obs.is_error)
            auto_txt = openhands_harness._obs_text_value(auto_obs)
            self.assertIn("opened unique workspace match", auto_txt)
            self.assertIn("fn helper_1()", auto_txt)

            # 3. Wrong directory on mutating str_replace refuses to guess and lists candidates
            bad_mut = executor(FileEditorAction(
                command="str_replace",
                path="crates/oasis-core/src/script_vm.rs",
                old_str="let x = 1;",
                new_str="let x = 2;",
            ))
            self.assertTrue(bad_mut.is_error)
            self.assertIn("Did you mean:", openhands_harness._obs_text_value(bad_mut))

            # 4. Out-of-bounds view_range clamps instead of failing
            clamp_obs = executor(FileEditorAction(command="view", path="crates/oasis-sim/src/script_vm.rs", view_range=[500, 600]))
            self.assertFalse(clamp_obs.is_error)
            self.assertIn("exceeded file length", openhands_harness._obs_text_value(clamp_obs))

            # 5. Large file views are bounded to the active context budget.
            med_rs = root / "med.rs"
            med_rs.write_text("\n".join(f"fn med_{i}() {{}}" for i in range(400)), encoding="utf-8")
            med_obs = executor(openhands_harness.SanctuaryFileEditorAction(command="view", path="med.rs"))
            self.assertFalse(med_obs.is_error)
            med_txt = openhands_harness._obs_text_value(med_obs)
            self.assertIn("bounded to", med_txt)
            self.assertIn("view_range", med_txt)
            self.assertNotIn("fn med_399()", med_txt)

            big_rs = root / "big.rs"
            big_rs.write_text(
                "\n".join(f"pub fn sym_entry_{i}() {{\n    let pad = \"{'a' * 80}\";\n}}" for i in range(1, 520)),
                encoding="utf-8",
            )
            big_obs = executor(openhands_harness.SanctuaryFileEditorAction(command="view", path="big.rs"))
            self.assertFalse(big_obs.is_error)
            big_txt = openhands_harness._obs_text_value(big_obs)
            self.assertNotIn("<response clipped>", big_txt)
            self.assertIn("bounded to", big_txt)
            self.assertNotIn("sym_entry_519()", big_txt)

            # 6. Atomic multi-hunk edits: fails atomically if any hunk misses, then succeeds all at once
            bad_multi = executor(openhands_harness.SanctuaryFileEditorAction(
                command="str_replace",
                path="crates/oasis-sim/src/script_vm.rs",
                edits=[
                    {"old_str": "fn helper_1() {\n    let x = 1;\n}", "new_str": "fn helper_1() {\n    let x = 101;\n}"},
                    {"old_str": "fn helper_missing() {}", "new_str": "fn helper_missing() { return; }"},
                ],
            ))
            self.assertTrue(bad_multi.is_error)
            self.assertIn("Atomic multi-edit aborted", openhands_harness._obs_text_value(bad_multi))
            self.assertIn("let x = 1;", script_vm.read_text(encoding="utf-8"))

            ok_multi = executor(openhands_harness.SanctuaryFileEditorAction(
                command="str_replace",
                path="crates/oasis-sim/src/script_vm.rs",
                edits=[
                    {"old_str": "fn helper_1() {\n    let x = 1;\n}", "new_str": "fn helper_1() {\n    let x = 101;\n}"},
                    {"old_str": "fn helper_2() {\n    let x = 2;\n}", "new_str": "fn helper_2() {\n    let x = 202;\n}"},
                ],
            ))
            self.assertFalse(ok_multi.is_error)
            updated_vm = script_vm.read_text(encoding="utf-8")
            self.assertIn("let x = 101;", updated_vm)
            self.assertIn("let x = 202;", updated_vm)

            # 6. str_replace mismatch appends nearest matching lines with exact line numbers
            miss_obs = executor(FileEditorAction(
                command="str_replace",
                path="crates/oasis-sim/src/script_vm.rs",
                old_str="fn helper_5() {\n    let x = 999;\n}",
                new_str="fn helper_5() {\n    let x = 55;\n}",
            ))
            self.assertTrue(miss_obs.is_error)
            miss_txt = openhands_harness._obs_text_value(miss_obs)
            self.assertIn("[Nearest matching lines in file", miss_txt)
            self.assertIn("fn helper_5()", miss_txt)

            # 7. create overwrites existing file cleanly while preserving undo_edit
            over_obs = executor(FileEditorAction(
                command="create",
                path="crates/oasis-sim/src/script_vm.rs",
                file_text="fn replaced() {}\n",
            ))
            self.assertFalse(over_obs.is_error)
            self.assertEqual(script_vm.read_text(encoding="utf-8"), "fn replaced() {}\n")
            undo_obs = executor(FileEditorAction(command="undo_edit", path="crates/oasis-sim/src/script_vm.rs"))
            self.assertFalse(undo_obs.is_error)
            self.assertIn("fn helper_1()", script_vm.read_text(encoding="utf-8"))

    def test_coding_removes_task_tracker_and_scales_condenser_for_large_context(self):
        from openhands.sdk.conversation.state import ConversationExecutionStatus

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "repo"
            repo.mkdir()
            ps = Path(tmpdir) / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-scale-test",
                    "greenpt_base_url": "https://example.invalid/v1",
                    "security_preset": "auto",
                    "routing_policy": "auto",
                    "openhands_model": "glm-5.3",
                    "folders": [str(repo)],
                }),
                encoding="utf-8",
            )
            model_info = {
                "context_tokens": 1_000_000,
                "max_output_tokens": 65536,
                "output_uncapped": True,
                "supports_reasoning_effort": True,
            }
            seen_agents = []

            class FakeConv:
                def __init__(self, **kwargs):
                    seen_agents.append(kwargs["agent"])
                    self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 5)
                    self.state = MagicMock()
                    self.state.execution_status = ConversationExecutionStatus.FINISHED
                    self.state.events = []

                def set_confirmation_policy(self, _p):
                    return None

                def send_message(self, _m):
                    return None

                def close(self):
                    return None

                def run(self):
                    self.state.execution_status = ConversationExecutionStatus.FINISHED

            from sanctuary.tools import tools as tools_mod

            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(v1_client, "v1_unavailable_reason", return_value=""),
                patch.object(v1_client, "get_v1_model_info", return_value=model_info),
                patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Done."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
            ):
                openhands_harness.run_turn(
                    "Fix bug",
                    session_id="oh_scale_test",
                    gear="deep",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=10,
                    settings_path=str(ps),
                    reuse_session=False,
                )

            self.assertEqual(len(seen_agents), 1)
            tool_names = [t.name for t in seen_agents[0].tools]
            self.assertNotIn("task_tracker", tool_names)
            self.assertNotIn("oasis_engine", tool_names)
            self.assertNotIn("generate_v1_image", tool_names)
            self.assertNotIn("add_quest", tool_names)
            self.assertNotIn("browser_action", tool_names)
            self.assertIsNotNone(seen_agents[0].condenser)
            self.assertIsInstance(
                seen_agents[0].condenser,
                openhands_harness.PipelineCondenser,
            )
            self.assertEqual(
                seen_agents[0].condenser.condensers[1].max_size,
                28,
            )

    def test_verify_script(self):
        scripts_dir = REPO_ROOT / "scripts"
        sys.path.insert(0, str(scripts_dir))
        import verify as verify_mod

        checks, _ = verify_mod._plan_checks(REPO_ROOT, ["packages/sanctuary/core/openhands_harness.py"])
        self.assertTrue(any(name == "sanctuary_py" for name, _, _ in checks))

    def test_file_editor_diff_summary_and_ro_streak_nudge(self):
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent, ObservationEvent
        from openhands.sdk.llm import TextContent
        from sanctuary.core import openhands_harness, v1_client
        from sanctuary.tools import tools as tools_mod

        summary = openhands_harness._summarize_action_args(
            "file_editor",
            {
                "command": "str_replace",
                "path": "src/main.rs",
                "old_str": "let a = 1;\nlet b = 2;",
                "new_str": "let a = 1;\nlet b = 3;",
            },
        )
        self.assertIn("diff", summary)
        self.assertIn("-let b = 2;", summary["diff"])
        self.assertIn("+let b = 3;", summary["diff"])

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "a.txt").write_text("hi\n", encoding="utf-8")
            ps = repo / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-ro-test",
                    "greenpt_base_url": "https://example.invalid/v1",
                    "security_preset": "auto",
                    "routing_policy": "eco_flash",
                    "openhands_model": "glm-5.3",
                    "cloud_fast_model": "glm-5.3-flash",
                    "folders": [str(repo)],
                }),
                encoding="utf-8",
            )
            trace_path = str(repo / "runs.jsonl")
            model_info = {"context_tokens": 131072, "max_output_tokens": 8192, "output_uncapped": False, "supports_reasoning": True}
            sent_messages = []
            callbacks_box = []

            class FakeConv:
                def __init__(self, **kwargs):
                    callbacks_box.extend(kwargs.get("callbacks") or ())
                    self.state = MagicMock()
                    self.state.execution_status = ConversationExecutionStatus.IDLE
                    self.state.events = []
                    self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 20)
                    self.run_calls = 0

                def set_confirmation_policy(self, _p):
                    return None

                def send_message(self, msg):
                    sent_messages.append(msg)

                def pause(self):
                    self.state.execution_status = ConversationExecutionStatus.PAUSED

                def switch_llm(self, llm):
                    pass

                def run(self):
                    self.run_calls += 1
                    if self.run_calls <= 2:
                        for i in range((self.run_calls - 1) * 12, self.run_calls * 12):
                            act = MagicMock(spec=ActionEvent)
                            act.tool_name = "file_editor"
                            act.tool_call_id = f"tc_{i}"
                            act.llm_response_id = f"turn_{i}"
                            act.action = SimpleNamespace(
                                command="view",
                                path=f"src/file_{i}.rs",
                            )
                            obs = MagicMock(spec=ObservationEvent)
                            obs.tool_name = "file_editor"
                            obs.tool_call_id = f"tc_{i}"
                            obs.observation = MagicMock()
                            obs.observation.is_error = False
                            obs.observation.content = [TextContent(text="ok")]
                            for cb in callbacks_box:
                                cb(act)
                                cb(obs)
                        self.state.execution_status = ConversationExecutionStatus.PAUSED
                        return
                    fin = MagicMock(spec=ActionEvent)
                    fin.tool_name = "finish"
                    fin.tool_call_id = "tc_fin"
                    fin.llm_response_id = "turn_fin"
                    fin.action = {"message": "Done."}
                    for cb in callbacks_box:
                        cb(fin)
                    self.state.execution_status = ConversationExecutionStatus.FINISHED

                def close(self):
                    pass

            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(v1_client, "v1_unavailable_reason", return_value=""),
                patch.object(v1_client, "get_v1_model_info", return_value=model_info),
                patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                patch.object(openhands_harness, "_HARNESS_LOG_PATH", trace_path),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "_write_harness_debug"),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Done."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
                patch.dict(os.environ, {"LOCAL_CONTEXT": "16384"}),
            ):
                openhands_harness.run_turn(
                    "Update a.txt",
                    session_id="oh_ro_nudge_test",
                    gear="fast",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=50,
                    settings_path=str(ps),
                )

            self.assertTrue(any("12 read-only calls" in message for message in sent_messages))
            self.assertTrue(any("24 read-only calls" in message for message in sent_messages))
            self.assertTrue(
                openhands_harness._exploration_budget_reached(
                    6,
                    {"a.rs", "b.rs"},
                    4,
                )
            )
            reset_files = {"a.rs", "b.rs"}
            openhands_harness._reset_exploration_budget(reset_files)
            self.assertFalse(reset_files)

    def test_prompt_cleanup_active_plan_fast_start_and_auto_baton(self):
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent, ObservationEvent
        from openhands.sdk.llm import TextContent
        from sanctuary.core import openhands_harness, v1_client
        from sanctuary.tools import tools as tools_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "AGENTS.md").write_text("<rules>\n## Engineering rules\n- Use evidence.\n</rules>\n# Repo Context\nKeep this.\n", encoding="utf-8")
            (repo / "a.txt").write_text("hi\n", encoding="utf-8")
            ps = repo / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-baton-test",
                    "greenpt_base_url": "https://example.invalid/v1",
                    "security_preset": "auto",
                    "routing_policy": "auto",
                    "openhands_model": "glm-5.3",
                    "cloud_fast_model": "glm-5.3-flash",
                    "folders": [str(repo)],
                }),
                encoding="utf-8",
            )
            trace_path = str(repo / "runs.jsonl")
            model_info = {"context_tokens": 131072, "max_output_tokens": 8192, "output_uncapped": True, "supports_reasoning": True}
            captured = {"agents": [], "switches": []}

            class FakeConv:
                def __init__(self, **kwargs):
                    captured["agents"].append(kwargs["agent"])
                    self.callbacks = list(kwargs.get("callbacks") or ())
                    self.state = MagicMock()
                    self.state.execution_status = ConversationExecutionStatus.IDLE
                    self.state.events = []
                    self.max_iteration_per_run = 10

                def set_confirmation_policy(self, _p):
                    return None

                def send_message(self, _m):
                    return None

                def switch_llm(self, llm):
                    captured["switches"].append(llm.usage_id)

                def close(self):
                    return None

                def run(self):
                    act = MagicMock(spec=ActionEvent)
                    act.tool_name = "file_editor"
                    act.tool_call_id = "tc_edit"
                    act.llm_response_id = "turn_1"
                    act.action = {"command": "str_replace", "path": "a.txt", "old_str": "hi", "new_str": "bye"}
                    obs = MagicMock(spec=ObservationEvent)
                    obs.tool_name = "file_editor"
                    obs.tool_call_id = "tc_edit"
                    obs.observation = MagicMock()
                    obs.observation.is_error = False
                    obs.observation.content = [TextContent(text="Edited")]
                    for cb in self.callbacks:
                        cb(act)
                        cb(obs)
                    self.state.execution_status = ConversationExecutionStatus.FINISHED

            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(v1_client, "v1_unavailable_reason", return_value=""),
                patch.object(v1_client, "get_v1_model_info", return_value=model_info),
                patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                patch.object(openhands_harness, "_HARNESS_LOG_PATH", trace_path),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Done."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
            ):
                # 1. Approved active plan starts on fast_llm and injects APPROVED PLAN ACTIVE
                openhands_harness.run_turn(
                    "Execute plan",
                    session_id="oh_plan_exec",
                    gear="deep",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=10,
                    settings_path=str(ps),
                    has_active_plan=True,
                    reuse_session=False,
                )
                plan_agent = captured["agents"][-1]
                self.assertEqual(plan_agent.llm.usage_id, "fast_llm")
                self.assertIn("APPROVED PLAN ACTIVE", plan_agent.agent_context.system_message_suffix)

                # 2. Cloud coding turn includes anti-over-exploring guidance and auto-baton switches to fast_llm.
                openhands_harness.run_turn(
                    "Fix a.txt",
                    session_id="oh_auto_baton",
                    gear="deep",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=10,
                    settings_path=str(ps),
                    has_active_plan=False,
                    reuse_session=False,
                )
                auto_agent = captured["agents"][-1]
                suffix = auto_agent.agent_context.system_message_suffix
                self.assertIn("edit it immediately with `file_editor` rather than over-exploring", suffix)
                self.assertIn("# Repo Context", suffix)
                self.assertNotIn("## Engineering rules", suffix)
                self.assertIn("fast_llm", captured["switches"])

    def test_mid_turn_stop_and_latest_turn_delete_roll_back_workspace_preserving_dirty_files(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import shutil
        import subprocess
        import threading
        from sanctuary.core import turn_checkpoint
        from sanctuary.runners.runner import OpenSourceRunner
        from sanctuary.tools import tools as tools_mod

        self.assertNotIn("re", turn_checkpoint.__dict__)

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
        subprocess.run(["git", "commit", "-m", "baseline"], cwd=str(repo), capture_output=True, check=True)

        # Pre-existing uncommitted, staged, untracked, and Oasis staging files BEFORE any coding turn
        dirty_user_py.write_text("USER_WIP = 42\n", encoding="utf-8")
        staged_py.write_text("STAGED = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "staged.py"], cwd=str(repo), capture_output=True, check=True)
        user_notes = repo / "user_notes.md"
        user_notes.write_text("keep my notes\n", encoding="utf-8")
        staging_dir = repo / "packages" / "oasis" / "plugins" / "staging.oesl"
        (staging_dir / "records" / "objects").mkdir(parents=True)
        pre_oasis = staging_dir / "records" / "objects" / "pre.yaml"
        pre_oasis.write_text("editor_id: staging:item_pre\n", encoding="utf-8")
        # Gitignore staging.oesl/* just like the real repository
        (repo / ".gitignore").write_text("packages/oasis/plugins/staging.oesl/*\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "gitignore"], cwd=str(repo), capture_output=True, check=True)
        # Re-stage staged.py edit after commit so pre-turn index has staged uncommitted work
        staged_py.write_text("STAGED = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "staged.py"], cwd=str(repo), capture_output=True, check=True)

        scenario = {"mode": "stop_mid_turn", "step": 0}

        class RollbackMockV1(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                scenario["step"] += 1
                step = scenario["step"]
                if scenario["mode"] == "stop_mid_turn":
                    if step == 1:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "mut_1",
                                "type": "function",
                                "function": {
                                    "name": "terminal",
                                    "arguments": json.dumps({
                                        "command": (
                                            "printf 'BASE = 999\\n' > app.py && "
                                            "printf 'NEW = 1\\n' > created_by_turn.py && "
                                            "rm -f victim.py && "
                                            "printf 'editor_id: staging:item_new\\n' > packages/oasis/plugins/staging.oesl/records/objects/new.yaml"
                                        ),
                                    }),
                                },
                            }],
                        }
                    else:
                        # Confirm mutations actually landed on disk before user presses Stop
                        assert app_py.read_text(encoding="utf-8") == "BASE = 999\n"
                        assert (repo / "created_by_turn.py").is_file()
                        assert not victim_py.exists()
                        assert (staging_dir / "records" / "objects" / "new.yaml").is_file()
                        openhands_harness.cancel_coding_session("rb_stop_sess")
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "fin_never",
                                "type": "function",
                                "function": {"name": "finish", "arguments": json.dumps({"message": "done"})},
                            }],
                        }
                else:
                    if step == 1:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "mut_done_1",
                                "type": "function",
                                "function": {
                                    "name": "terminal",
                                    "arguments": json.dumps({
                                        "command": "printf 'BASE = 77\\n' > app.py && printf 'ADDED = 1\\n' > added.py",
                                    }),
                                },
                            }],
                        }
                    else:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "fin_done_1",
                                "type": "function",
                                "function": {"name": "finish", "arguments": json.dumps({"message": "Updated app.py and added.py."})},
                            }],
                        }

                raw = json.dumps({
                    "id": f"cmpl-rb-{step}",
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

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RollbackMockV1)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ps = tmp / "project_settings.json"
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-rb",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "security_preset": "auto",
                "folders": [str(repo)],
            }),
            encoding="utf-8",
        )

        try:
            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
                patch("oasis.routes.oasis.compile_world", return_value={"ok": True}),
            ):
                # 1. Mid-turn Stop rolls back all turn mutations while preserving pre-existing dirty/staged/untracked files
                with self.assertRaises(InterruptedError):
                    openhands_harness.run_coding_turn(
                        "Modify app.py, add created_by_turn.py, remove victim.py",
                        session_id="rb_stop_sess",
                        path=str(repo),
                        settings_path=str(ps),
                        reuse_session=False,
                    )
                rb_summary = openhands_harness.rollback_cancelled_session("rb_stop_sess")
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

                # 2. Completed coding turn persists checkpoint; deleting earlier turn does NOT roll back,
                #    deleting the most recent coding turn DOES roll back files + coding_meta.
                scenario["mode"] = "complete_turn"
                scenario["step"] = 0
                sink: dict = {}
                out_txt, _ = openhands_harness.run_coding_turn(
                    "Update app.py to 77 and create added.py",
                    session_id="rb_del_sess",
                    path=str(repo),
                    settings_path=str(ps),
                    reuse_session=False,
                    checkpoint_sink=sink,
                )
                self.assertIn("Updated app.py", out_txt)
                self.assertEqual(app_py.read_text(encoding="utf-8"), "BASE = 77\n")
                self.assertTrue((repo / "added.py").is_file())
                self.assertIn("checkpoint", sink)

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
                        {"id": "prgm_latest", "role": "program", "text": out_txt},
                    ]
                }
                ckpt = dict(sink["checkpoint"])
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

                # Deleting an earlier message leaves the latest coding turn's work intact
                self.assertTrue(asyncio.run(runner.delete_message_at("rb_del_sess", "usr_old", save=False)))
                self.assertIsNone(runner.pop_last_delete_rollback("rb_del_sess"))
                self.assertEqual(app_py.read_text(encoding="utf-8"), "BASE = 77\n")
                self.assertTrue((repo / "added.py").is_file())

                # Deleting the most recent coding turn reverts app.py, removes added.py, and restores pre_coding_meta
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
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_local_non_native_unique_tool_ids_progress_reset_and_oasis_preflight_filtering(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import shutil
        import threading
        from sanctuary.tools import tools as tools_mod

        repo_root = str(SANCTUARY_DIR.parents[1])

        # 1. Skill scoping: Oasis Form/animation prompts on local gear disable web/subagent skill noise
        disabled_oasis_local = openhands_harness.compute_disabled_project_skills(
            repo_root,
            "Create or revise the Oasis Object Form sanctuary:object_basalt_pillar and animation in parallel",
            is_local=True,
        )
        self.assertIn("modern-web-guidance", disabled_oasis_local)
        self.assertIn("multi-agent-workflow", disabled_oasis_local)

        disabled_html_cloud = openhands_harness.compute_disabled_project_skills(
            repo_root,
            "Build an accessible html form with a css animation",
            is_local=False,
        )
        self.assertNotIn("modern-web-guidance", disabled_html_cloud)

        # 2. Preflight file filtering: drops hallucinated paths while keeping real files & unique basenames
        tmp = Path(tempfile.mkdtemp(prefix="sanctuary_local_loop_fix_"))
        ws = tmp / "ws"
        pillar_dir = ws / "packages" / "oasis" / "plugins" / "staging.oesl" / "records" / "objects"
        pillar_dir.mkdir(parents=True)
        pillar_yaml = pillar_dir / "core_object_basalt_pillar.yaml"
        pillar_yaml.write_text("record_type: Object\noverride: sanctuary:object_basalt_pillar\n", encoding="utf-8")
        target_py = ws / "pillar_gen.py"
        target_py.write_text("READY = False\n", encoding="utf-8")

        handoff = openhands_harness._compile_coding_handoff(
            [],
            {
                "coding_preflight": {
                    "objective": "Revise sanctuary:object_basalt_pillar",
                    "files": [
                        "packages/oasis/plugins/staging.oesl/records/object",
                        "packages/oasis/engine/plugins/core.oesm",
                        "core_object_basalt_pillar.yaml",
                        "pillar_gen.py",
                    ],
                }
            },
            objective_fallback="Revise sanctuary:object_basalt_pillar",
            cwd=str(ws),
        )
        self.assertNotIn("records/object,", handoff)
        self.assertNotIn("engine/plugins/core.oesm", handoff)
        self.assertIn("packages/oasis/plugins/staging.oesl/records/objects/core_object_basalt_pillar.yaml", handoff)
        self.assertIn("pillar_gen.py", handoff)

        # 3. Local non-native XML tool calls across condensation (>6 calls) never collide on toolu_03/04,
        #    and non-consecutive duplicates reset after intervening progress instead of aborting the turn.
        for fname in ("f1.txt", "f2.txt", "f3.txt", "f4.txt", "f5.txt"):
            (ws / fname).write_text(f"content of {fname}\n", encoding="utf-8")

        state = {"mode": "non_consecutive_progress", "xml_step": 0, "summary_calls": 0, "prompt_dumps": []}

        class LocalXmlMockServer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                msgs = body.get("messages") or []
                sys_text = json.dumps((msgs[0] or {}).get("content") or "") if msgs else ""
                # Summarizing condenser call has no `<function=` XML tool suffix
                if "LOCAL TOOL PROTOCOL" not in sys_text and "<function=" not in sys_text:
                    state["summary_calls"] += 1
                    xml = "Condensed earlier file views."
                else:
                    state["prompt_dumps"].append(json.dumps(msgs))
                    state["xml_step"] += 1
                    s = state["xml_step"]
                    if state["mode"] == "non_consecutive_progress":
                        scripted = {
                            1: "<function=file_editor><parameter=command>view</parameter><parameter=path>f1.txt</parameter></function>",
                            2: "<function=file_editor><parameter=command>view</parameter><parameter=path>f2.txt</parameter></function>",
                            3: "<function=file_editor><parameter=command>view</parameter><parameter=path>f3.txt</parameter></function>",
                            # Duplicate #1 (replays f1.txt)
                            4: "<function=file_editor><parameter=command>view</parameter><parameter=path>f1.txt</parameter></function>",
                            # Progress across condensation threshold -> resets duplicate streak!
                            5: "<function=file_editor><parameter=command>view</parameter><parameter=path>f4.txt</parameter></function>",
                            6: "<function=file_editor><parameter=command>view</parameter><parameter=path>f5.txt</parameter></function>",
                            # Duplicate #2 AFTER progress -> must replay, NOT abort!
                            7: "<function=file_editor><parameter=command>view</parameter><parameter=path>f2.txt</parameter></function>",
                            8: "<function=file_editor><parameter=command>view</parameter><parameter=path>f3.txt</parameter></function>",
                            9: "<function=file_editor><parameter=command>str_replace</parameter><parameter=path>pillar_gen.py</parameter><parameter=old_str>READY = False</parameter><parameter=new_str>READY = True</parameter></function>",
                            10: "<function=finish><parameter=message>Updated pillar_gen.py cleanly.</parameter></function>",
                        }
                        xml = scripted.get(s, scripted[10])
                    elif state["mode"] in ("step_limit", "plan_step_limit"):
                        if s <= 5:
                            xml = f"<function=file_editor><parameter=command>view</parameter><parameter=path>f{s}.txt</parameter></function>"
                        elif state["mode"] == "plan_step_limit":
                            xml = "<function=finish><parameter=message>Plan: update the parser and run the test.</parameter></function>"
                        else:
                            xml = "<function=finish><parameter=message>I had to stop at the step limit without making an edit.</parameter></function>"
                    else:
                        # Consecutive duplicates without progress -> stops on 2nd consecutive duplicate
                        xml = "<function=file_editor><parameter=command>view</parameter><parameter=path>f1.txt</parameter></function>"

                payload = json.dumps({
                    "id": f"chatcmpl-local-{state['xml_step']}",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": xml}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), LocalXmlMockServer)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            ps = tmp / "settings.json"
            ps.write_text(
                json.dumps({"routing_policy": "local_only", "security_preset": "auto"}),
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"LOCAL_SERVER_URL": f"http://127.0.0.1:{port}/v1/chat/completions", "LOCAL_CONTEXT": "65536"}),
                patch("sanctuary.adapters.vram_orchestrator.start_llm", return_value=True),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(ws), "", "")),
                patch.object(openhands_harness, "_HARNESS_LOG_PATH", str(tmp / "logs" / "harness.log")),
            ):
                out_ok, _ = openhands_harness.run_coding_turn(
                    "Update pillar_gen.py for sanctuary:object_basalt_pillar",
                    session_id="local_non_consec",
                    gear="local",
                    path=str(ws),
                    settings_path=str(ps),
                    reuse_session=False,
                    max_iterations=15,
                )
                self.assertIn("Updated pillar_gen.py cleanly", out_ok)
                self.assertNotIn("stopped a repeated-action loop", out_ok)
                self.assertEqual(target_py.read_text(encoding="utf-8"), "READY = True\n")
                self.assertGreaterEqual(state["summary_calls"], 1)
                # Post-condensation f4.txt observation MUST be delivered verbatim in step 6's prompt, never dropped by duplicate toolu_03/04!
                self.assertTrue(
                    any("content of f4.txt" in dump for dump in state["prompt_dumps"]),
                    "Post-condensation observation was dropped from View!",
                )
                self.assertTrue(any("Several recent reads repeated completed actions" in dump for dump in state["prompt_dumps"]))

                state["mode"] = "step_limit"
                state["xml_step"] = 0
                sink = {}
                out_limit, _ = openhands_harness.run_coding_turn(
                    "Update pillar_gen.py", session_id="local_step_limit", gear="local",
                    path=str(ws), settings_path=str(ps), reuse_session=False,
                    max_iterations=5, checkpoint_sink=sink,
                )
                self.assertIn("I had to stop after reaching the step limit", out_limit)
                self.assertIn("I did not complete a workspace edit.", out_limit)
                self.assertEqual(sink["run_report"]["summary"]["stop_reason"], "step_limit")
                self.assertEqual(sink["run_report"]["user_report"], out_limit)
                limit_report = next(
                    item for item in (
                        json.loads(line)
                        for line in (tmp / "logs" / "harness.log").read_text(encoding="utf-8").splitlines()
                    )
                    if item.get("kind") == "debug_run" and item["summary"]["stop_reason"] == "step_limit"
                )
                self.assertEqual(limit_report["user_report"], out_limit)
                self.assertIn("I had to stop at the step limit", limit_report["model_report"])
                self.assertTrue(any(event.get("kind") == "ActionEvent" for event in limit_report["events"]))

                state["mode"] = "plan_step_limit"
                state["xml_step"] = 0
                sink = {}
                plan, _ = openhands_harness.run_coding_turn(
                    "Plan the update", session_id="local_plan_step_limit", gear="local",
                    path=str(ws), settings_path=str(ps), reuse_session=False,
                    max_iterations=5, checkpoint_sink=sink, is_plan_turn=True,
                )
                self.assertIn("I had to stop after reaching the step limit", plan)
                self.assertIn("Plan: update the parser and run the test.", plan)
                self.assertNotIn("workspace edit", plan)
                self.assertEqual(sink["run_report"]["user_report"], plan)

                # Consecutive duplicates with zero progress in between still halt cleanly
                state["mode"] = "consecutive_stuck"
                state["xml_step"] = 0
                out_stuck, _ = openhands_harness.run_coding_turn(
                    "Inspect f1.txt",
                    session_id="local_consec_stuck",
                    gear="local",
                    path=str(ws),
                    settings_path=str(ps),
                    reuse_session=False,
                    max_iterations=10,
                )
                self.assertIn("I had to stop because I kept repeating tool calls", out_stuck)
                log_entries = [
                    json.loads(line)
                    for line in (tmp / "logs" / "harness.log").read_text(encoding="utf-8").splitlines()
                ]
                summaries = [entry for entry in log_entries if entry.get("kind") != "debug_run"]
                self.assertEqual(summaries[-1]["stop_reason"], "repeated_action_loop")
                report = next(
                    item for item in log_entries
                    if item.get("kind") == "debug_run" and item["summary"]["stop_reason"] == "repeated_action_loop"
                )
                self.assertEqual(report["user_report"], out_stuck)
                self.assertEqual(report["model_report_error"], "No final working-model response was produced.")
                self.assertTrue(any(event.get("kind") == "ActionEvent" for event in report["events"]))
                self.assertTrue(any("Inspect f1.txt" in json.dumps(event) for event in report["events"]))
                self.assertTrue(any(
                    event.get("action", {}).get("path") == "f1.txt"
                    for event in report["events"]
                    if event.get("kind") == "ActionEvent"
                ))
                with patch.object(openhands_harness, "_write_harness_log", side_effect=OSError("test log write")):
                    with self.assertRaisesRegex(RuntimeError, "Failed to write harness diagnostics.*test log write"):
                        openhands_harness.run_coding_turn(
                            "Inspect f1.txt", session_id="log_write_failure", gear="local",
                            path=str(ws), settings_path=str(ps), reuse_session=False, max_iterations=10,
                        )
                self.assertNotIn("log_write_failure", openhands_harness._ACTIVE_RUNS)
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cloud_investigation_post_mutation_verify_gitignore_checkpoint_and_rich_logging(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import shutil
        import subprocess
        import threading
        from sanctuary.core import turn_checkpoint, v1_client
        from sanctuary.tools import tools as tools_mod

        # 1. Auth errors (401/403) fail loud rather than silently hijacking to local
        self.assertFalse(openhands_harness._is_cloud_baton_downshift_error("APIError status_code=401: Unauthorized"))
        self.assertFalse(openhands_harness._is_cloud_baton_downshift_error("APIError status_code=403: Forbidden"))
        self.assertTrue(openhands_harness._is_cloud_baton_downshift_error("HTTP 402: insufficient credits"))

        tmp = Path(tempfile.mkdtemp(prefix="sanctuary_cloud_rocket_"))
        repo = tmp / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)

        # 2. Git checkpoint succeeds cleanly when `.openhands` is in `.gitignore` AND `.openhands/` exists on disk
        (repo / ".gitignore").write_text(".openhands/\n", encoding="utf-8")
        (repo / ".openhands" / "raw_logs").mkdir(parents=True)
        (repo / ".openhands" / "raw_logs" / "ev1.txt").write_text("log\n", encoding="utf-8")
        for i in range(1, 8):
            (repo / f"mod_{i}.py").write_text(f"VAL_{i} = {i}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

        ckpt = turn_checkpoint.capture_workspace_checkpoint(str(repo), session_id="gitignored_oh")
        self.assertIsNotNone(ckpt)
        self.assertEqual(ckpt["kind"], "git")
        turn_checkpoint.discard_workspace_checkpoint(ckpt)

        # 3. Cloud coding run:
        #    (a) inspects 6 distinct files without hitting an Exploration budget hard-rejection,
        #    (b) views mod_1.py BEFORE edit, edits mod_1.py, then views mod_1.py AFTER edit without stale duplicate rejection,
        #    (c) logs rich sanitized telemetry (`iso_ts`, `provider`, `requested_gear`, `effective_gear`, `model`, `stop_reason`, `tool_counts`).
        # 4. Second Cloud coding run with `requires_workspace_mutation=True` ("Fix why client caches old model"):
        #    inspects files, concludes no workspace edit is required, gets 1 reminder on first `finish`,
        #    and succeeds cleanly on second `finish` with its evidence-backed diagnosis!
        scenario = {"mode": "edit_and_reverify", "step": 0, "saw_post_edit_val": False}

        class CloudMockV1(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                # Even if /v1/models returns 404, Cloud coding must still run directly on /v1/chat/completions!
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                msgs_dump = json.dumps(body.get("messages") or [])
                if "VAL_1 = 999" in msgs_dump:
                    scenario["saw_post_edit_val"] = True
                scenario["step"] += 1
                s = scenario["step"]
                if scenario["mode"] == "edit_and_reverify":
                    if 1 <= s <= 6:
                        tc = {
                            "id": f"call_ro_{s}",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({"command": "view", "path": f"mod_{s}.py"}),
                            },
                        }
                    elif s == 7:
                        tc = {
                            "id": "call_mut_1",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({
                                    "command": "str_replace",
                                    "path": "mod_1.py",
                                    "old_str": "VAL_1 = 1",
                                    "new_str": "VAL_1 = 999",
                                }),
                            },
                        }
                    elif s == 8:
                        # Exact same `view mod_1.py` signature as step 1 — MUST run fresh after step 7's mutation!
                        tc = {
                            "id": "call_reverify_1",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({"command": "view", "path": "mod_1.py"}),
                            },
                        }
                    else:
                        tc = {
                            "id": "call_fin_1",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Updated and verified mod_1.py = 999."}),
                            },
                        }
                else:
                    if s == 1:
                        tc = {
                            "id": "call_diag_1",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({"command": "view", "path": "mod_1.py"}),
                            },
                        }
                    elif s == 2:
                        tc = {
                            "id": "call_diag_fin_1",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "No edit required: client caches world.opak until restarted."}),
                            },
                        }
                    else:
                        tc = {
                            "id": "call_diag_fin_2",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Confirmed after re-check: no workspace edit required; restart client to reload world.opak."}),
                            },
                        }
                resp = json.dumps({
                    "id": f"chatcmpl-cloud-{s}",
                    "object": "chat.completion",
                    "model": body.get("model") or "glm-5.3",
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": "", "tool_calls": [tc]},
                        "finish_reason": "tool_calls",
                    }],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), CloudMockV1)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            ps = repo / "project_settings.json"
            ps.write_text(
                json.dumps({
                    "greenpt_api_key": "sk-cloud-test",
                    "greenpt_base_url": f"http://127.0.0.1:{port}/v1",
                    "routing_policy": "auto",
                    "openhands_model": "glm-5.3",
                    "security_preset": "auto",
                    "folders": [str(repo)],
                }),
                encoding="utf-8",
            )
            trace_log = tmp / "harness_trace.log"
            with (
                patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
                patch.object(v1_client, "is_local_endpoint", return_value=False),
                patch.object(openhands_harness, "_HARNESS_LOG_PATH", str(trace_log)),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            ):
                v1_client.clear_quota_cooldown()
                out_cloud, _ = openhands_harness.run_coding_turn(
                    "Update mod_1.py across modules",
                    session_id="cloud_rocket_1",
                    gear="deep",
                    requested_gear="deep",
                    path=str(repo),
                    settings_path=str(ps),
                    reuse_session=False,
                    max_iterations=15,
                    coding_meta={"coding_preflight": {"objective": "Update mod_1.py", "implementation_required": True}},
                )
                self.assertIn("Updated and verified mod_1.py = 999", out_cloud)
                self.assertTrue(scenario["saw_post_edit_val"], "Post-mutation view replayed stale pre-edit file instead of fresh VAL_1 = 999!")

                logged = json.loads(trace_log.read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(logged["effective_gear"], "deep")
                self.assertEqual(logged["requested_gear"], "deep")
                self.assertEqual(logged["model"], "glm-5.3")
                self.assertEqual(logged["stop_reason"], "finish_tool")
                self.assertTrue(logged["iso_ts"])
                self.assertEqual(logged["tool_counts"].get("file_editor"), 8)

                # Diagnostic conclusion turn without unnecessary edit succeeds cleanly after 1 confirmation
                scenario["mode"] = "diagnostic_no_edit_needed"
                scenario["step"] = 0
                out_diag, _ = openhands_harness.run_coding_turn(
                    "Fix why client caches old world.opak",
                    session_id="cloud_rocket_2",
                    gear="deep",
                    requested_gear="deep",
                    path=str(repo),
                    settings_path=str(ps),
                    reuse_session=False,
                    max_iterations=10,
                    coding_meta={"coding_preflight": {"objective": "Fix why client caches old world.opak", "implementation_required": True}},
                )
                self.assertIn("no workspace edit required; restart client to reload world.opak", out_diag)
                self.assertNotIn("completed without a required workspace change", out_diag)
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
