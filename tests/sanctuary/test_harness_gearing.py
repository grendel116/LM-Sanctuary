import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("AUTO_START_LOCAL_LLM", "false")
os.environ.setdefault("SANCTUARY_SKIP_PREWARM", "true")

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'packages'))

from sanctuary.adapters.history_adapters import OsHistoryAdapter  # noqa: E402
from sanctuary.core import openhands_harness, plan_state, program_config, transmission, v1_client  # noqa: E402
from sanctuary.core.transmission import TransmissionController  # noqa: E402
from sanctuary.runners.runner import BaseProgramRunner  # noqa: E402
from sanctuary.tools import coding_tools  # noqa: E402


class HarnessGearingTests(unittest.TestCase):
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
            patch("sanctuary.core.v1_client.chat_completion_step", side_effect=RuntimeError("HTTP 502 Bad Gateway")),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"complex_topic": 0.9, "coding_intent": 0.1, "casual": 0.1}),
            patch("sanctuary.core.banned_words.replace_banned_words_async", new=AsyncMock(side_effect=lambda text, **kw: text)),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_nofallback", _StubAdapter(), "local-llm", "", "", "Compare distributed architectures", "inv_1")
            )
            self.assertIn("[Gear deep", final_text)
            self.assertIn("HTTP 502 Bad Gateway", final_text)
            runner._post_llm_request.assert_not_called()

    def test_single_agents_md_loader_and_in_app_injection(self):
        loaded = program_config.load_agents_md()
        self.assertIn("No pathetic building", loaded)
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

        # Verify runner retries with reasoning_effort="low" after truncated_tool_call
        seen_efforts = []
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

        def _fake_step(*args, **kwargs):
            seen_efforts.append(kwargs.get("reasoning_effort"))
            if len(seen_efforts) == 1:
                return {"content": "", "tool_calls": [], "model": "glm-5.3", "truncated_tool_call": True, "finish_reason": "length"}
            return {"content": "Fixed cleanly.", "tool_calls": [], "model": "glm-5.3", "truncated_tool_call": False, "finish_reason": "stop"}

        with (
            patch("sanctuary.core.v1_client.v1_unavailable_reason", return_value=""),
            patch("sanctuary.core.v1_client.get_v1_settings", return_value={"base_url": "https://api.greenpt.ai/v1", "routing_policy": "auto"}),
            patch("sanctuary.core.v1_client.chat_completion_step", side_effect=_fake_step),
            patch("sanctuary.core.program_config.is_story_mode", return_value=False),
            patch("sanctuary.core.transmission.score_utterance_pedals", return_value={"complex_topic": 0.9, "coding_intent": 0.1, "casual": 0.1}),
            patch("sanctuary.core.banned_words.replace_banned_words_async", new=AsyncMock(side_effect=lambda text, **kw: text)),
        ):
            final_text, _, _ = asyncio.run(
                runner._execute_local_llm_loop("s_rec", _RecAdapter(), "local-llm", "", "", "Analyze system architecture", "inv_1")
            )
            self.assertEqual(final_text, "Fixed cleanly.")
            self.assertEqual(len(seen_efforts), 2)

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

    def test_article_followup_retains_context_under_lorebook_and_budget_pressure(self):
        from sanctuary.runners.runner import OpenSourceRunner
        from sanctuary.tools.lorebook import get_active_lore
        from sanctuary.utils.utils import _build_vector_query

        runner = BaseProgramRunner.__new__(BaseProgramRunner)
        runner._lock = __import__("threading").RLock()
        runner.program_id = "sebile"
        runner.sessions_group_meta = {}
        runner.sessions_memory_state = {}
        runner.generating_sessions = set()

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
        runner.sessions_history = {"s_article": hist}

        # 1. Sebile's lorebooks must NOT fire on scraped tool text, shared preview text, or assistant single-word echoes
        b_lore, a_lore = get_active_lore("sebile", hist)
        self.assertEqual(b_lore + a_lore, [])

        # Genuine clinical distress user message still triggers bounded lorebook guidance (<= 3 entries, <= 2400 chars)
        distress_hist = [{"id": "u1", "role": "user", "text": "I'm having a panic attack and can't breathe, my racing thoughts won't stop"}]
        b_dist, a_dist = get_active_lore("sebile", distress_hist)
        joined_dist = "\n\n".join(b_dist + a_dist)
        self.assertGreater(len(b_dist + a_dist), 0)
        self.assertLessEqual(len(b_dist + a_dist), 3)
        self.assertLessEqual(len(joined_dist), 2500)

        # Weak conversational stopwords alone must not trigger clinical entries
        casual_hist = [{"id": "u2", "role": "user", "text": "Should we always believe this plan will start?"}]
        b_cas, a_cas = get_active_lore("sebile", casual_hist)
        self.assertEqual(b_cas + a_cas, [])

        # 2. Even if giant supplemental lore + RAG fire simultaneously, recent dialogue & article body survive intact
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

        # 3. Vector query excludes assistant narration, tool outputs, and third-party shared post bodies
        vq = _build_vector_query(hist)
        self.assertIn("Can you summarize the article in 30 words or less?", vq)
        self.assertNotIn("wings shimmering", vq)
        self.assertNotIn("Preview with trauma", vq)
        self.assertNotIn("Pakistani brigades", vq)

        # 4. Memory pipeline triggers only AFTER generating_sessions is cleared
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


if __name__ == "__main__":
    unittest.main()
