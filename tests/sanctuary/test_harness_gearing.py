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

    def test_oasis_scoping_spill_and_trajectory_logging(self):
        self.assertFalse(openhands_harness._needs_oasis_mcp("Fix the toggle_brazier.rhai script and game_state.rs"))
        self.assertFalse(openhands_harness._needs_oasis_engine("Fix a CSS layout bug in codex.css"))
        self.assertTrue(openhands_harness._needs_oasis_engine("Fix toggle_brazier.rhai and game_state.rs"))
        self.assertTrue(openhands_harness._needs_oasis_mcp("Sculpt a new brazier mesh in Blender and bake PBR maps"))
        self.assertFalse(openhands_harness._needs_image_gen("Fix a bug in runner.py"))
        self.assertTrue(openhands_harness._needs_image_gen("Generate a portrait for the tavern"))

        with tempfile.TemporaryDirectory() as tmpdir:
            spill_dir = Path(tmpdir) / "spill"
            spilled = openhands_harness._spill_or_keep("A" * 500, label="test_cmd", limit_chars=200, spill_dir=spill_dir)
            self.assertIn("full output saved to", spilled)
            self.assertEqual(len(list(spill_dir.glob("*.txt"))), 1)

            trace_path = os.path.join(tmpdir, "runs.jsonl")
            traj_file = openhands_harness._write_trajectory_log(
                {"ts": 1000, "session_id": "s_traj", "turns": 2, "tool_calls": 2, "status": "finished"},
                [
                    {"turn": 1, "model": "deep", "tool": "grep", "args": {"pattern": "x"}, "is_error": False, "duration_s": 0.1, "output_head": "ok"},
                    {"turn": 2, "model": "deep", "tool": "file_editor", "args": {"command": "str_replace"}, "is_error": False, "duration_s": 0.2, "output_head": "edited"},
                ],
                trace_path=trace_path,
            )
            self.assertTrue(os.path.isfile(traj_file))
            with open(trace_path, "r", encoding="utf-8") as f:
                idx_rec = json.loads(f.readline())
            self.assertEqual(idx_rec["trajectory_file"], traj_file)
            with open(traj_file, "r", encoding="utf-8") as f:
                traj_lines = [json.loads(ln) for ln in f if ln.strip()]
            self.assertEqual(len(traj_lines), 2)
            self.assertEqual(traj_lines[0]["tool"], "grep")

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
                patch.object(openhands_harness, "_HARNESS_TRACES_PATH", trace_path),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Wrapped up."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
            ):
                out, _ = openhands_harness.run_turn(
                    "Fix bug",
                    session_id="oh_cap_test",
                    gear="deep",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=5,
                    settings_path=str(ps),
                )

            self.assertEqual(out, "Wrapped up.")
            self.assertEqual(captured["max_iters_seen"], [5, 3])
            self.assertTrue(any("Hard tool-call limit reached" in s for s in captured["sent"]))
            self.assertTrue(os.path.isfile(trace_path))

    def test_cloud_coding_strips_persona_while_local_keeps_it(self):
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
            self.assertIsNone(seen_agents[0].persona)
            self.assertNotIn("ASSISTANT IDENTITY & VOICE", seen_agents[0].agent_context.system_message_suffix)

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

            # 5. Large file view (>40KB) that clips appends structural outline of remaining lines; <=40KB returns full file
            med_rs = root / "med.rs"
            med_rs.write_text("\n".join(f"fn med_{i}() {{}}" for i in range(400)), encoding="utf-8")
            med_obs = executor(openhands_harness.SanctuaryFileEditorAction(command="view", path="med.rs"))
            self.assertFalse(med_obs.is_error)
            self.assertIn("fn med_399()", openhands_harness._obs_text_value(med_obs))

            big_rs = root / "big.rs"
            big_rs.write_text(
                "\n".join(f"pub fn sym_entry_{i}() {{\n    let pad = \"{'a' * 80}\";\n}}" for i in range(1, 520)),
                encoding="utf-8",
            )
            big_obs = executor(openhands_harness.SanctuaryFileEditorAction(command="view", path="big.rs"))
            self.assertFalse(big_obs.is_error)
            big_txt = openhands_harness._obs_text_value(big_obs)
            self.assertIn("<response clipped>", big_txt)
            self.assertIn("[Structural outline of remaining lines in big.rs:]", big_txt)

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
            self.assertIsNotNone(seen_agents[0].condenser)
            self.assertEqual(seen_agents[0].condenser.max_size, 40)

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
                    if self.run_calls == 1:
                        for i in range(8):
                            act = MagicMock(spec=ActionEvent)
                            act.tool_name = "grep"
                            act.tool_call_id = f"tc_{i}"
                            act.llm_response_id = f"turn_{i}"
                            act.action = {"pattern": "hi"}
                            obs = MagicMock(spec=ObservationEvent)
                            obs.tool_name = "grep"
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
                patch.object(openhands_harness, "_HARNESS_TRACES_PATH", trace_path),
                patch.object(openhands_harness, "Conversation", FakeConv),
                patch.object(openhands_harness, "get_agent_final_response", return_value="Done."),
                patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
                patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
            ):
                openhands_harness.run_turn(
                    "Update a.txt",
                    session_id="oh_ro_nudge_test",
                    gear="fast",
                    tool_band="coding",
                    path=str(repo),
                    max_iterations=20,
                    settings_path=str(ps),
                )

            self.assertIn(
                "You've made 8 consecutive read-only calls; begin edits now if possible.",
                sent_messages,
            )

    def test_prompt_cleanup_active_plan_fast_start_and_auto_baton(self):
        from openhands.sdk.conversation.state import ConversationExecutionStatus
        from openhands.sdk.event import ActionEvent, ObservationEvent
        from openhands.sdk.llm import TextContent
        from sanctuary.core import openhands_harness, v1_client
        from sanctuary.tools import tools as tools_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "AGENTS.md").write_text("<rules>\n## Honey Modes\n- full\n</rules>\n# Repo Context\nKeep this.\n", encoding="utf-8")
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
                patch.object(openhands_harness, "_HARNESS_TRACES_PATH", trace_path),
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

                # 2. Cloud coding turn without persona includes anti-over-exploring, deduplicates Honey, and auto-baton switches to fast_llm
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
                self.assertIn("HONEY DISCIPLINE", suffix)
                self.assertIn("# Repo Context", suffix)
                self.assertNotIn("## Honey Modes", suffix)
                self.assertIn("fast_llm", captured["switches"])


if __name__ == "__main__":
    unittest.main()
