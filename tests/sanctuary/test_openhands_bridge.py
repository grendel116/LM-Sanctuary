"""Verification suite for the unified in-process OpenHands + Git Bash coding harness."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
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

import shell.app as app_mod
from sanctuary.core import openhands_harness, v1_client
from sanctuary.tools import tools as tools_mod
from sanctuary.utils import utils as utils_mod


def verify_in_process_architecture_and_cleanup() -> None:
    assert not (SANCTUARY_DIR / "runners" / "openhands_server.py").exists()
    assert not (SANCTUARY_DIR / "tools" / "openhands_worker.py").exists()
    assert not (SANCTUARY_DIR / "tools" / "openhands_job.py").exists()
    assert "re" not in openhands_harness.__dict__

    lc_src = (PACKAGES_DIR / "shell" / "utils" / "lifecycle.py").read_text(encoding="utf-8")
    assert "cancel_all_coding_sessions" in lc_src

    for alias in (
        "delegate_coding",
        "openhands_code",
        "code_with_openhands",
        "delegate_subagent",
        "antigravity_code",
        "code_with_antigravity",
        "run_coding_task",
    ):
        assert utils_mod._normalize_tool_name(alias) == "delegate_coding", alias

    assert openhands_harness.GitBashTerminalTool.name == "terminal"
    assert openhands_harness.resolve_openhands_model("auto") == ("glm-5.3", "openai/glm-5.3")
    assert openhands_harness.resolve_openhands_model("flash") == ("glm-5.3-flash", "openai/glm-5.3-flash")
    assert openhands_harness.resolve_openhands_model("kimi") == ("kimi-k3.1-pro", "openai/kimi-k3.1-pro")
    assert openhands_harness.resolve_openhands_model("ollama/qwen3-coder") == (
        "qwen3-coder",
        "ollama/qwen3-coder",
    )


def verify_readonly_action_and_skills_filtering() -> None:
    assert openhands_harness.is_readonly_action(SimpleNamespace(tool_name="grep", action=None)) is True
    assert openhands_harness.is_readonly_action(SimpleNamespace(tool_name="glob", action=None)) is True
    assert openhands_harness.is_readonly_action(
        SimpleNamespace(tool_name="file_editor", action=SimpleNamespace(command="view"))
    ) is True
    assert openhands_harness.is_readonly_action(
        SimpleNamespace(tool_name="file_editor", action=SimpleNamespace(command="str_replace"))
    ) is False
    assert openhands_harness.is_readonly_action(
        SimpleNamespace(tool_name="terminal", action=SimpleNamespace(command="git status"))
    ) is True
    assert openhands_harness.is_readonly_action(
        SimpleNamespace(tool_name="terminal", action=SimpleNamespace(command="echo hi > out.txt"))
    ) is False

    disabled = openhands_harness.compute_disabled_project_skills(
        str(REPO_ROOT), "Fix Python backend bug in runner.py", focus_path="packages/sanctuary/runners/runner.py"
    )
    assert "sanctuary-architecture" not in disabled

    from openhands.sdk.skills import load_project_skills

    loaded_names = {s.name for s in load_project_skills(str(REPO_ROOT))}
    for expected in (
        "browser-extensions",
        "git-and-forge",
        "modern-web-guidance",
        "multi-agent-workflow",
        "sanctuary-architecture",
    ):
        assert expected in loaded_names, f"Missing project skill {expected} in {sorted(loaded_names)}"
    assert "gemini:sanctuary/core/programs/sebile" not in loaded_names

    with tempfile.TemporaryDirectory() as tmpdir:
        ps = Path(tmpdir) / "project_settings.json"
        ps.write_text(json.dumps({"routing_policy": "auto", "openhands_model": "glm-5.3"}), encoding="utf-8")
        try:
            openhands_harness.resolve_v1_config(model="llm/foo.gguf", settings_path=str(ps))
            raise AssertionError("Expected ValueError for .gguf model under non-local_only routing_policy")
        except ValueError:
            pass

    import time
    from openhands.tools.glob.definition import GlobAction
    from openhands.tools.grep.definition import GrepAction

    assert "re" not in openhands_harness.__dict__
    orig_cwd = os.getcwd()
    grep_exec = openhands_harness.SanctuaryGrepExecutor(str(REPO_ROOT))
    t0 = time.perf_counter()
    grep_obs = grep_exec(GrepAction(pattern="upload_media"))
    assert (time.perf_counter() - t0) < 5.0
    assert not grep_obs.is_error
    assert any(p.endswith("media.py") for p in grep_obs.matches), grep_obs.matches

    glob_exec = openhands_harness.SanctuaryGlobExecutor(str(REPO_ROOT))
    t1 = time.perf_counter()
    glob_obs_1 = glob_exec(GlobAction(pattern="packages/fediverse/routes/social_bridge.py"))
    assert (time.perf_counter() - t1) < 5.0
    assert not glob_obs_1.is_error
    assert any(p.endswith("social_bridge.py") for p in glob_obs_1.files), glob_obs_1.files

    t2 = time.perf_counter()
    glob_obs_2 = glob_exec(GlobAction(pattern="*.py", path=str(SANCTUARY_DIR / "core")))
    assert (time.perf_counter() - t2) < 5.0
    assert not glob_obs_2.is_error
    assert any(p.endswith("openhands_harness.py") for p in glob_obs_2.files), glob_obs_2.files

    missing_grep = grep_exec(GrepAction(pattern="compose", path="packages/fediverse/web/assets"))
    assert missing_grep.is_error
    assert "Existing entries under" in missing_grep.text
    assert "app/" in missing_grep.text

    missing_glob = glob_exec(GlobAction(pattern="*.css", path="packages/fediverse/web/assets"))
    assert missing_glob.is_error
    assert "Existing entries under" in missing_glob.text
    assert "app/" in missing_glob.text
    assert os.getcwd() == orig_cwd


def verify_plan_readonly_ask_always_and_isolate_worktree() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="oh_inproc_"))
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
    app_py = repo / "app.py"
    app_py.write_text("VAL = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

    scenario = {"mode": "plan"}

    class MockV1Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            msgs = body.get("messages") or []
            tool_count = sum(1 for m in msgs if m.get("role") == "tool")

            if scenario["mode"] == "plan":
                if tool_count == 0:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "p1",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({
                                    "command": "str_replace",
                                    "path": str(app_py),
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
                            "id": "p2",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "```sanctuary-plan\n## Step 1\nUpdate VAL\n```"}),
                            },
                        }],
                    }
            elif scenario["mode"] == "deny":
                if tool_count == 0:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "d1",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({
                                    "command": "str_replace",
                                    "path": str(app_py),
                                    "old_str": "VAL = 1",
                                    "new_str": "VAL = 99",
                                }),
                            },
                        }],
                    }
                else:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "d2",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Edit was denied by user."}),
                            },
                        }],
                    }
            else:
                msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "i1",
                        "type": "function",
                        "function": {
                            "name": "finish",
                            "arguments": json.dumps({"message": "Isolated check complete."}),
                        },
                    }],
                }

            raw = json.dumps({
                "id": "cmpl-1",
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

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockV1Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ps = tmp / "project_settings.json"
    ps.write_text(
        json.dumps({
            "greenpt_api_key": "sk-bridge",
            "greenpt_base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
            "routing_policy": "auto",
            "openhands_model": "glm-5.3",
            "security_preset": "ask_always",
        }),
        encoding="utf-8",
    )

    try:
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            # 1. /plan mode blocks mutation without prompting user
            plan_text, plan_tcs = openhands_harness.run_coding_turn(
                "Plan updating VAL",
                session_id="oh_plan_sess",
                is_plan_turn=True,
                settings_path=str(ps),
            )
            assert "sanctuary-plan" in plan_text
            assert app_py.read_text(encoding="utf-8") == "VAL = 1\n"
            assert any("Plan mode is strictly read-only" in str(tc.get("response") or "") for tc in plan_tcs)

            # 2. ask_always rejects mutation when user denies confirm_tool_execution
            scenario["mode"] = "deny"
            with mock.patch.object(tools_mod, "confirm_tool_execution", return_value=False) as m_conf:
                deny_text, _ = openhands_harness.run_coding_turn(
                    "Update VAL",
                    session_id="oh_deny_sess",
                    settings_path=str(ps),
                )
            assert m_conf.called
            assert "denied" in deny_text.lower()
            assert app_py.read_text(encoding="utf-8") == "VAL = 1\n"

            # 3. delegate_coding(isolate=True) creates and cleans up isolated worktree
            scenario["mode"] = "isolate"
            tok = tools_mod.current_session_id.set("oh_iso_sess")
            try:
                iso_out = openhands_harness.delegate_coding(task="Check repo", path=str(repo), isolate=True)
            finally:
                tools_mod.current_session_id.reset(tok)
            assert "Isolated check complete." in iso_out
            wt_list = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True)
            assert wt_list.stdout.strip().count("\n") == 0

            # 4. System settings route no longer exposes openhands_mode / openhands_server_port
            client = app_mod.app.test_client()
            resp = client.get("/api/openhands/server")
            assert resp.status_code == 404
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_grep_single_file_and_readonly_shell():
    from openhands.tools.grep.definition import GrepAction

    tmp = Path(tempfile.mkdtemp(prefix="sanctuary_grep_test_"))
    try:
        sample = tmp / "sample_media.py"
        sample.write_text(
            "def helper():\n    return 1\n\ndef upload_media(payload):\n    return payload\n",
            encoding="utf-8",
        )
        executor = openhands_harness.SanctuaryGrepExecutor(str(tmp))
        obs = executor(GrepAction(pattern="upload_media", path=str(sample)))
        assert not obs.is_error, obs.text
        assert str(sample.resolve()) in obs.matches
        assert "L4: def upload_media(payload):" in obs.text, obs.text
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    assert openhands_harness._is_readonly_shell_cmd(
        'grep -n "upload_media\\|def upload" "C:/LLM/LM-Sanctuary/sanctuary/routes/media.py" | head -40'
    )
    assert openhands_harness._is_readonly_shell_cmd("sed -n '440,470p' \"web/app/postThread.js\"")
    assert openhands_harness._is_readonly_shell_cmd('ls "web/utils" 2>/dev/null')
    assert not openhands_harness._is_readonly_shell_cmd("sed -i 's/a/b/' file.js")
    assert not openhands_harness._is_readonly_shell_cmd("echo hi > out.txt")
    assert not openhands_harness._is_readonly_shell_cmd("rm -rf tmp")

    skill_ev = type("ActionEv", (), {"tool_name": "invoke_skill", "action": None})()
    assert openhands_harness.is_readonly_action(skill_ev)

    from sanctuary.core import program_config
    from openhands.sdk import LLM, Agent, AgentContext, Tool
    from openhands.tools.file_editor import FileEditorTool

    voice = program_config.compile_coding_voice_instructions("sebile")
    assert "Sebile" in voice
    assert "[list_tools" not in voice
    assert "## APPEARANCE" not in voice

    dummy_llm = LLM(model="openai/glm-5.3", api_key="sk-test", base_url="https://api.greenpt.ai/v1", stream=False)
    agent = Agent(
        llm=dummy_llm,
        persona=None,
        tools=[Tool(name=FileEditorTool.name)],
        agent_context=AgentContext(system_message_suffix=f"# ASSISTANT VOICE\n{voice}"),
    )
    assert "<EFFICIENCY>" in agent.static_system_message
    assert "<FILE_SYSTEM_GUIDELINES>" in agent.static_system_message
    assert "ASSISTANT VOICE" in (agent.agent_context.system_message_suffix or "")


def verify_local_gguf_non_native_condenser_and_402_bridge() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="oh_local_gguf_"))
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    target = repo / "app.py"
    target.write_text("X = 1\n", encoding="utf-8")

    local_requests: list[dict] = []
    cloud_requests: list[dict] = []
    mode = {"kind": "local"}

    class MockServerHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if mode["kind"] == "local":
                local_requests.append(body)
                if len(local_requests) == 1:
                    content = (
                        "<function=file_editor>\n"
                        "<parameter=command>str_replace</parameter>\n"
                        f"<parameter=path>{target}</parameter>\n"
                        "<parameter=old_str>X = 1</parameter>\n"
                        "<parameter=new_str>X = 2</parameter>\n"
                        "</function>"
                    )
                else:
                    content = (
                        "<function=finish>\n"
                        "<parameter=message>Local edit done.</parameter>\n"
                        "</function>"
                    )
                raw = json.dumps({
                    "id": f"loc-{len(local_requests)}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif mode["kind"] == "assistant":
                cloud_requests.append(body)
                msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "comp_fin",
                        "type": "function",
                        "function": {"name": "finish", "arguments": json.dumps({"message": "Quest noted."})},
                    }],
                }
                raw = json.dumps({
                    "id": "cmp-1",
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
            else:
                raw = json.dumps({"error": {"message": "HTTP 402 Payment Required: insufficient credits"}}).encode("utf-8")
                self.send_response(402)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockServerHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    ps = tmp / "project_settings.json"
    ps.write_text(
        json.dumps({
            "greenpt_api_key": "sk-bridge-402",
            "greenpt_base_url": mock_base,
            "routing_policy": "auto",
            "openhands_model": "glm-5.3",
            "cloud_fast_model": "glm-5.3-flash",
            "security_preset": "auto",
        }),
        encoding="utf-8",
    )

    captured_agents: list[object] = []
    orig_conv = openhands_harness.Conversation

    def _spy_conv(*args, **kwargs):
        if "agent" in kwargs:
            captured_agents.append(kwargs["agent"])
        return orig_conv(*args, **kwargs)

    def _fake_start_llm(model_key=None, _cancelled=None):
        os.environ["LOCAL_CONTEXT"] = "16384"
        return True

    try:
        v1_client.clear_quota_cooldown()
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_local_openai_base_url", return_value=mock_base),
            mock.patch.object(openhands_harness, "Conversation", side_effect=_spy_conv),
            mock.patch("sanctuary.adapters.vram_orchestrator.start_llm", side_effect=_fake_start_llm) as m_start,
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            # 1. Local GGUF coding via NonNativeToolCallingMixin + max_size=20 condenser + no TaskToolSet
            out_local, _ = openhands_harness.run_turn(
                "Update X to 2",
                session_id="oh_local_sess",
                gear="local",
                tool_band="coding",
                path=str(repo),
                settings_path=str(ps),
            )
            assert m_start.called
            assert "Local edit done." in out_local
            assert target.read_text(encoding="utf-8") == "X = 2\n"
            assert local_requests and "tools" not in local_requests[0]
            local_agent = captured_agents[0]
            assert local_agent.llm.native_tool_calling is False
            assert local_agent.condenser.max_size == 20
            assert local_agent.condenser.keep_first == 2
            assert all(t.name != "task" for t in local_agent.tools)

            # 2. Assistant tool_band exposes quest tool without coding tools
            mode["kind"] = "assistant"
            out_comp, _ = openhands_harness.run_turn(
                "Remind me to water plants",
                session_id="oh_comp_sess",
                gear="fast",
                tool_band="assistant",
                matched_skills=("quest_system",),
                settings_path=str(ps),
            )
            assert "Quest noted." in out_comp
            tool_names_sent = {t["function"]["name"] for t in (cloud_requests[0].get("tools") or [])}
            assert "add_quest" in tool_names_sent
            assert "file_editor" not in tool_names_sent
            assert "terminal" not in tool_names_sent

            # 3. HTTP 402 quota cooldown bridge
            mode["kind"] = "402"
            out_402, _ = openhands_harness.run_turn(
                "Run cloud task",
                session_id="oh_402_sess",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                settings_path=str(ps),
            )
            assert out_402.startswith("Error:")
            assert v1_client.is_quota_exhausted("sk-bridge-402") is True
    finally:
        v1_client.clear_quota_cooldown()
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_max_iterations_error_detail_and_wrapup() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="oh_wrapup_"))
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
    target = repo / "app.py"
    target.write_text("VAL = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

    ps = tmp / "project_settings.json"
    mode = {"kind": "readonly_budget"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            msgs = body.get("messages") or []
            user_texts = [str(m.get("content") or "") for m in msgs if m.get("role") == "user"]
            if mode["kind"] == "readonly_budget":
                step_n = len(msgs)
                if step_n <= 2:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": f"g_{step_n}",
                            "type": "function",
                            "function": {
                                "name": "grep",
                                "arguments": json.dumps({"pattern": "VAL", "path": "missing_subdir"}),
                            },
                        }],
                    }
                else:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": f"g_{step_n}",
                            "type": "function",
                            "function": {
                                "name": "grep",
                                "arguments": json.dumps({"pattern": f"VAL_{step_n}"}),
                            },
                        }],
                    }
            else:
                if any("Step budget reached" in t for t in user_texts):
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "fin_wrap",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Applied VAL = 2 update."}),
                            },
                        }],
                    }
                elif target.read_text(encoding="utf-8") == "VAL = 1\n":
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "edit_1",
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
                    step_n = len(msgs)
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": f"ro_{step_n}",
                            "type": "function",
                            "function": {
                                "name": "grep",
                                "arguments": json.dumps({"pattern": f"CHECK_{step_n}"}),
                            },
                        }],
                    }
            raw = json.dumps({
                "id": "cmpl-wrap",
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

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base_v1 = f"http://127.0.0.1:{srv.server_port}/v1"
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-wrapup",
                "greenpt_base_url": base_v1,
                "security_preset": "auto",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "folders": [str(repo)],
            }),
            encoding="utf-8",
        )
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            # 1. Read-only exhaustion reports MaxIterationsReached rather than a stale earlier grep error
            out_ro, _ = openhands_harness.run_turn(
                "Find VAL",
                session_id="oh_ro_exhaust",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=5,
                settings_path=str(ps),
            )
            assert "maximum iterations" in out_ro.lower(), out_ro

            # 2. Dirty workspace triggers automatic finish wrap-up instead of failing with [OpenHands error]
            mode["kind"] = "dirty_wrapup"
            out_wrap, _ = openhands_harness.run_turn(
                "Set VAL = 2",
                session_id="oh_dirty_wrap",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=5,
                settings_path=str(ps),
            )
            assert out_wrap == "Applied VAL = 2 update.", out_wrap
            assert target.read_text(encoding="utf-8") == "VAL = 2\n"
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_non_blocking_cancel_and_oasis_skill_discovery():
    import time
    from openhands.sdk.skills import load_project_skills

    # 1. `oasis-engine` uses progressive disclosure (trigger=None) so it remains discoverable on any prompt
    oasis_skill = next((s for s in load_project_skills(str(REPO_ROOT)) if s.name == "oasis-engine"), None)
    assert oasis_skill is not None
    assert oasis_skill.trigger is None, oasis_skill.trigger
    disabled_followup = openhands_harness.compute_disabled_project_skills(
        str(REPO_ROOT), "the way it's held is awfully silly!"
    )
    assert "oasis-engine" not in disabled_followup, disabled_followup

    # 2. `cancel_coding_session` returns immediately even when `conv.pause()` blocks on `conv._state._lock`
    state_lock = threading.Lock()
    state_lock.acquire()
    token_state = {"cancelled": False, "interrupted": False, "pause_entered": threading.Event()}

    class _FakeToken:
        def cancel(self):
            token_state["cancelled"] = True

    class _FakeConv:
        cancel_token = _FakeToken()

        def pause(self):
            token_state["pause_entered"].set()
            with state_lock:
                pass

    class _FakeTermExec:
        def interrupt(self):
            token_state["interrupted"] = True

    cancel_ev = threading.Event()
    sess_key = "test_nonblocking_stop_sess"
    with openhands_harness._ACTIVE_LOCK:
        openhands_harness._ACTIVE_RUNS[sess_key] = [{
            "conv": _FakeConv(),
            "cancel_event": cancel_ev,
            "executors": [_FakeTermExec()],
        }]
    try:
        t0 = time.monotonic()
        cancelled = openhands_harness.cancel_coding_session(sess_key)
        elapsed = time.monotonic() - t0
        assert cancelled is True
        assert elapsed < 0.25, f"cancel_coding_session blocked for {elapsed:.3f}s"
        assert cancel_ev.is_set()
        assert token_state["cancelled"] is True
        assert token_state["interrupted"] is True
        assert token_state["pause_entered"].wait(timeout=1.0)
    finally:
        state_lock.release()
        with openhands_harness._ACTIVE_LOCK:
            openhands_harness._ACTIVE_RUNS.pop(sess_key, None)


def verify_never_confirm_readonly_exploration_nudge():
    tmp = Path(tempfile.mkdtemp(prefix="sanctuary_ro_nudge_"))
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
    (repo / "app.py").write_text("VAL = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)
    ps = tmp / "project_settings.json"
    saw_nudge = {"ok": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            msgs = body.get("messages") or []
            if any(
                m.get("role") == "user" and "Exploration limit reached" in str(m.get("content") or "")
                for m in msgs
            ):
                saw_nudge["ok"] = True
                msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "fin_nudge",
                        "type": "function",
                        "function": {
                            "name": "finish",
                            "arguments": json.dumps({"message": "Stopped searching after exploration nudge."}),
                        },
                    }],
                }
            else:
                step_n = len(msgs)
                msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": f"ro_{step_n}",
                        "type": "function",
                        "function": {
                            "name": "grep",
                            "arguments": json.dumps({"pattern": f"NO_MATCH_{step_n}"}),
                        },
                    }],
                }
            raw = json.dumps({
                "id": "cmpl-nudge",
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

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-nudge",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                "security_preset": "auto",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "folders": [str(repo)],
            }),
            encoding="utf-8",
        )
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            out, tcs = openhands_harness.run_turn(
                "Find download notification",
                session_id="oh_neverconfirm_nudge",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=25,
                settings_path=str(ps),
            )
            assert saw_nudge["ok"] is True
            assert out == "Stopped searching after exploration nudge.", out
            assert len(tcs) < 40, f"Expected < 40 tool entries, got {len(tcs)}"
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_post_mutation_build_gate():
    tmp = Path(tempfile.mkdtemp(prefix="sanctuary_build_gate_"))
    repo = tmp / "repo"
    web_dir = repo / "packages" / "browser" / "web"
    web_dir.mkdir(parents=True)
    target = web_dir / "browser.js"
    target.write_text("const X = 1;\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)
    ps = tmp / "project_settings.json"
    state = {"step": 0, "saw_gate": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            msgs = body.get("messages") or []
            state["step"] += 1
            if state["step"] == 1:
                msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "ed_web",
                        "type": "function",
                        "function": {
                            "name": "file_editor",
                            "arguments": json.dumps({
                                "command": "str_replace",
                                "path": str(target),
                                "old_str": "const X = 1;",
                                "new_str": "const X = 2;",
                            }),
                        },
                    }],
                }
            elif any(m.get("role") == "user" and "Build gate:" in str(m.get("content") or "") for m in msgs):
                state["saw_gate"] = True
                if not any(m.get("role") == "tool" and "BUILT_STUB" in str(m.get("content") or "") for m in msgs):
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "run_build",
                            "type": "function",
                            "function": {
                                "name": "terminal",
                                "arguments": json.dumps({"command": "echo BUILT_STUB && : node scripts/buildWeb.js"}),
                            },
                        }],
                    }
                else:
                    msg = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "fin_gate",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Updated web UI and rebuilt dist/web."}),
                            },
                        }],
                    }
            else:
                msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "fin_early",
                        "type": "function",
                        "function": {
                            "name": "finish",
                            "arguments": json.dumps({"message": "Finished without building."}),
                        },
                    }],
                }
            raw = json.dumps({
                "id": f"cmpl-gate-{state['step']}",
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

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-gate",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                "security_preset": "auto",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "folders": [str(repo)],
            }),
            encoding="utf-8",
        )
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            out, _ = openhands_harness.run_turn(
                "Update browser.js",
                session_id="oh_build_gate",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=25,
                settings_path=str(ps),
            )
            assert state["saw_gate"] is True
            assert out == "Updated web UI and rebuilt dist/web.", out
            assert target.read_text(encoding="utf-8") == "const X = 2;\n"
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_oasis_form_skill_and_mesh_metrics():
    disabled_oasis = openhands_harness.compute_disabled_project_skills(
        str(REPO_ROOT), "[Shared Oasis Form: sanctuary:item_recurve_bow] fix bow proportions"
    )
    assert "oasis-engine" not in disabled_oasis, disabled_oasis

    from oasis.routes.oasis import _inspect_glb_metrics

    bow_path = REPO_ROOT / "packages/oasis/plugins/sanctuary.oesp/meshes/weapons/sanctuary_recurve_bow.glb"
    mm = _inspect_glb_metrics(bow_path)
    assert mm is not None
    assert mm["meshes"] == 1
    assert mm["missing_byte_offset_views"] == 0
    assert len(mm["dimensions_m"]) == 3


def verify_verify_extension_and_wrapup_without_build_gate_loop():
    tmp = Path(tempfile.mkdtemp(prefix="oh_ext_"))
    repo = tmp / "repo"
    (repo / "packages/shell/web").mkdir(parents=True)
    target = repo / "packages/shell/web/app.js"
    target.write_text("const A = 1;\n", encoding="utf-8")
    ps = tmp / "project_settings.json"
    state = {"turn": 0, "saw_ext": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args, **kwargs):
            return

        def do_POST(self):
            raw_len = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            joined = json.dumps(body.get("messages") or [])
            if "One-time 12-step extension granted" in joined:
                state["saw_ext"] = True
            state["turn"] += 1
            if state["turn"] == 1:
                msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_edit_web",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({
                                    "command": "str_replace",
                                    "path": str(target),
                                    "old_str": "const A = 1;",
                                    "new_str": "const A = 2;",
                                }),
                            },
                        }
                    ],
                }
            elif not state["saw_ext"]:
                # Burn remaining max_iterations=5 with read-only views so verify_ext triggers
                msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call_v_{state['turn']}",
                            "type": "function",
                            "function": {
                                "name": "file_editor",
                                "arguments": json.dumps({"command": "view", "path": str(target)}),
                            },
                        }
                    ],
                }
            else:
                # Inside extension: call finish directly without rebuilding -> triggers build_gate once, then finish
                # Actually let's run buildWeb.js or finish directly: if finish is called inside extension, build_gate still runs;
                # if we hit max_iterations again inside extension, final_wrapup_attempted fires and build_gate MUST NOT hijack it!
                msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call_fin_{state['turn']}",
                            "type": "function",
                            "function": {
                                "name": "terminal",
                                "arguments": json.dumps({"command": "node scripts/buildWeb.js"}),
                            },
                        }
                    ],
                } if state["turn"] == 6 else {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_fin_done",
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"message": "Updated web and rebuilt in extension."}),
                            },
                        }
                    ],
                }
            raw = json.dumps({
                "id": "chatcmpl-ext",
                "object": "chat.completion",
                "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-ext",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                "security_preset": "auto",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "folders": [str(repo)],
            }),
            encoding="utf-8",
        )
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            out, _ = openhands_harness.run_turn(
                "Update web app",
                session_id="oh_verify_ext",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=5,
                settings_path=str(ps),
            )
            assert state["saw_ext"] is True
            assert out == "Updated web and rebuilt in extension.", out
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_bounded_llm_request_configuration():
    model_info = {
        "context_tokens": 32768,
        "max_output_tokens": 2048,
        "output_uncapped": False,
        "supports_reasoning_effort": False,
    }
    cfg = {
        "is_local": False,
        "routing_policy": "auto",
        "api_key": "test-key",
        "base_url": "https://example.invalid/v1",
        "raw_model": "deep-model",
        "litellm_model": "openai/deep-model",
        "fast_litellm_model": "openai/fast-model",
        "vision_litellm_model": "openai/vision-model",
    }
    with mock.patch.object(v1_client, "get_v1_model_info", return_value=model_info):
        active, fast, deep = openhands_harness.build_openhands_llms(cfg, gear="vision")
    assert active.timeout == openhands_harness._OPENHANDS_LLM_TIMEOUT_SECONDS
    assert fast.timeout == openhands_harness._OPENHANDS_LLM_TIMEOUT_SECONDS
    assert deep.timeout == openhands_harness._OPENHANDS_DEEP_LLM_TIMEOUT_SECONDS
    for llm in (active, fast, deep):
        assert llm.num_retries == 0


def verify_transient_502_recovery_and_llm_turn_budget():
    assert openhands_harness._is_transient_llm_error("BadGatewayError status_code=502") is True
    assert openhands_harness._is_transient_llm_error("APIError status_code=401") is False

    tmp = Path(tempfile.mkdtemp(prefix="oh_502_"))
    repo = tmp / "repo"
    repo.mkdir()
    ps = tmp / "project_settings.json"
    state = {"posts": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args, **kwargs):
            return

        def do_POST(self):
            raw_len = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            state["posts"] += 1
            if state["posts"] == 1:
                err = json.dumps({"error": {"message": "Bad gateway", "type": "server_error"}}).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return
            msg = {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_502_fin",
                        "type": "function",
                        "function": {
                            "name": "finish",
                            "arguments": json.dumps({"message": "Recovered after 502."}),
                        },
                    }
                ],
            }
            raw = json.dumps({
                "id": "chatcmpl-502",
                "object": "chat.completion",
                "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ps.write_text(
            json.dumps({
                "greenpt_api_key": "sk-502",
                "greenpt_base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                "security_preset": "auto",
                "routing_policy": "auto",
                "openhands_model": "glm-5.3",
                "folders": [str(repo)],
            }),
            encoding="utf-8",
        )
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_TRANSIENT_RETRY_DELAYS", (0.0,)),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            out, _ = openhands_harness.run_turn(
                "Check repo",
                session_id="oh_502_recover",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=10,
                settings_path=str(ps),
            )
            assert state["posts"] == 2, state["posts"]
            assert out == "Recovered after 502.", out
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def verify_timeout_condense_and_graceful_wrapup():
    assert openhands_harness._is_timeout_llm_error("litellm.Timeout: APITimeoutError - Request timed out") is True
    assert openhands_harness._is_timeout_llm_error("ReadTimeout: timed out after 90s") is True
    assert openhands_harness._is_timeout_llm_error("Gateway Timeout 504") is True
    assert openhands_harness._is_timeout_llm_error("BadGatewayError status_code=502") is False
    assert openhands_harness._is_timeout_llm_error("APIError status_code=401") is False

    tmp = Path(tempfile.mkdtemp(prefix="oh_timeout_"))
    repo = tmp / "repo"
    repo.mkdir()
    ps = tmp / "project_settings.json"
    ps.write_text(
        json.dumps({
            "greenpt_api_key": "sk-timeout",
            "greenpt_base_url": "https://example.invalid/v1",
            "security_preset": "auto",
            "routing_policy": "auto",
            "openhands_model": "glm-5.3",
            "cloud_fast_model": "glm-5.3-flash",
            "folders": [str(repo)],
        }),
        encoding="utf-8",
    )

    from openhands.sdk.conversation.state import ConversationExecutionStatus
    from openhands.sdk.event import ActionEvent, ObservationEvent
    from openhands.sdk.llm import TextContent

    model_info = {
        "context_tokens": 32768,
        "max_output_tokens": 2048,
        "output_uncapped": False,
        "supports_reasoning_effort": False,
    }

    def _run_with_mock_conv(*, fail_wrapup: bool):
        captured: dict[str, Any] = {"condense_calls": 0, "switches": [], "sent": [], "run_calls": 0}

        class FakeConv:
            def __init__(self, **kwargs):
                captured["agent"] = kwargs["agent"]
                captured["callbacks"] = kwargs.get("callbacks") or []
                self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 10)
                self.state = mock.MagicMock()
                self.state.execution_status = ConversationExecutionStatus.IDLE
                self.state.events = []

            def set_confirmation_policy(self, _policy):
                return None

            def send_message(self, msg):
                captured["sent"].append(msg)

            def condense(self):
                captured["condense_calls"] += 1

            def switch_llm(self, llm):
                captured["switches"].append(llm.usage_id)

            def close(self):
                return None

            def run(self):
                captured["run_calls"] += 1
                idx = captured["run_calls"]
                if idx == 1:
                    act_ev = mock.MagicMock(spec=ActionEvent)
                    act_ev.tool_name = "grep"
                    act_ev.tool_call_id = "tc_t1"
                    act_ev.action = mock.MagicMock()
                    act_ev.action.pattern = "foo"
                    obs_ev = mock.MagicMock(spec=ObservationEvent)
                    obs_ev.tool_name = "grep"
                    obs_ev.tool_call_id = "tc_t1"
                    obs_ev.observation = mock.MagicMock()
                    obs_ev.observation.is_error = False
                    obs_ev.observation.content = [TextContent(text="match line 1")]
                    for cb in captured["callbacks"]:
                        cb(act_ev)
                        cb(obs_ev)
                    self.state.execution_status = ConversationExecutionStatus.ERROR
                    raise RuntimeError("litellm.Timeout: APITimeoutError - Request timed out")
                if idx == 2:
                    self.state.execution_status = ConversationExecutionStatus.ERROR
                    raise RuntimeError("litellm.Timeout: APITimeoutError - Request timed out")
                if fail_wrapup:
                    self.state.execution_status = ConversationExecutionStatus.ERROR
                    raise RuntimeError("litellm.Timeout: APITimeoutError - Request timed out")
                self.state.execution_status = ConversationExecutionStatus.FINISHED

        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(v1_client, "get_v1_model_info", return_value=model_info),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_TRANSIENT_RETRY_DELAYS", (0.0,)),
            mock.patch.object(openhands_harness, "Conversation", FakeConv),
            mock.patch.object(openhands_harness, "get_agent_final_response", return_value="Wrapped up after timeout."),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            out, pairs = openhands_harness.run_turn(
                "Inspect repo",
                session_id=f"oh_timeout_{'fail' if fail_wrapup else 'ok'}",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=10,
                settings_path=str(ps),
            )
            return out, pairs, captured

    try:
        out_ok, pairs_ok, cap_ok = _run_with_mock_conv(fail_wrapup=False)
        assert cap_ok["agent"].condenser.max_size == openhands_harness._CLOUD_CONDENSER_MAX_SIZE
        assert cap_ok["agent"].condenser.keep_first == 4
        assert cap_ok["condense_calls"] == 2, cap_ok["condense_calls"]
        assert cap_ok["switches"] == ["fast_llm"], cap_ok["switches"]
        assert cap_ok["run_calls"] == 3, cap_ok["run_calls"]
        assert len(cap_ok["sent"]) == 2 and "upstream LLM timeout" in cap_ok["sent"][1]
        assert len(pairs_ok) >= 2
        assert out_ok == "Wrapped up after timeout.", out_ok

        out_fail, _, cap_fail = _run_with_mock_conv(fail_wrapup=True)
        assert cap_fail["run_calls"] == 3
        assert out_fail.startswith("Error: [OpenHands]"), out_fail
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify_502_condense_and_partial_progress_summary():
    tmp = Path(tempfile.mkdtemp(prefix="oh_502_summary_"))
    repo = tmp / "repo"
    repo.mkdir()
    ps = tmp / "project_settings.json"
    ps.write_text(
        json.dumps({
            "greenpt_api_key": "sk-502-summary",
            "greenpt_base_url": "https://example.invalid/v1",
            "security_preset": "auto",
            "routing_policy": "auto",
            "openhands_model": "glm-5.3",
            "cloud_fast_model": "glm-5.3-flash",
            "folders": [str(repo)],
        }),
        encoding="utf-8",
    )

    from openhands.sdk.conversation.state import ConversationExecutionStatus
    from openhands.sdk.event import ActionEvent, ObservationEvent
    from openhands.sdk.llm import TextContent

    model_info = {
        "context_tokens": 32768,
        "max_output_tokens": 2048,
        "output_uncapped": False,
        "supports_reasoning_effort": False,
    }
    captured: dict[str, Any] = {"condense_calls": 0, "switches": [], "run_calls": 0}

    class FakeConv:
        def __init__(self, **kwargs):
            captured["callbacks"] = kwargs.get("callbacks") or []
            self.max_iteration_per_run = kwargs.get("max_iteration_per_run", 10)
            self.state = mock.MagicMock()
            self.state.execution_status = ConversationExecutionStatus.IDLE
            self.state.events = []

        def set_confirmation_policy(self, _policy):
            return None

        def send_message(self, _msg):
            return None

        def condense(self):
            captured["condense_calls"] += 1

        def switch_llm(self, llm):
            captured["switches"].append(llm.usage_id)

        def close(self):
            return None

        def run(self):
            captured["run_calls"] += 1
            if captured["run_calls"] == 1:
                act_ev = mock.MagicMock(spec=ActionEvent)
                act_ev.tool_name = "file_editor"
                act_ev.tool_call_id = "tc_502_edit"
                act_ev.action = {"command": "str_replace", "path": "src/app.py"}
                obs_ev = mock.MagicMock(spec=ObservationEvent)
                obs_ev.tool_name = "file_editor"
                obs_ev.tool_call_id = "tc_502_edit"
                obs_ev.observation = mock.MagicMock()
                obs_ev.observation.is_error = False
                obs_ev.observation.content = [TextContent(text="Updated src/app.py")]
                for cb in captured["callbacks"]:
                    cb(act_ev)
                    cb(obs_ev)
            self.state.execution_status = ConversationExecutionStatus.ERROR
            raise RuntimeError("litellm.exceptions.BadGatewayError status_code=502")

    try:
        with (
            mock.patch.object(v1_client, "_SETTINGS_PATH", str(ps)),
            mock.patch.object(v1_client, "get_v1_model_info", return_value=model_info),
            mock.patch.object(openhands_harness, "_PROJECT_SETTINGS_PATH", str(ps)),
            mock.patch.object(openhands_harness, "_TRANSIENT_RETRY_DELAYS", (0.0, 0.0)),
            mock.patch.object(openhands_harness, "Conversation", FakeConv),
            mock.patch.object(tools_mod, "resolve_coding_workspace", return_value=(str(repo), "", "")),
            mock.patch.object(tools_mod, "get_project_folders", return_value=[str(repo)]),
        ):
            out, pairs = openhands_harness.run_turn(
                "Edit src/app.py",
                session_id="oh_502_partial_summary",
                gear="deep",
                tool_band="coding",
                path=str(repo),
                max_iterations=10,
                settings_path=str(ps),
            )
            assert captured["run_calls"] == 3, captured["run_calls"]
            assert captured["condense_calls"] == 1, captured["condense_calls"]
            assert captured["switches"] == ["fast_llm"], captured["switches"]
            assert len(pairs) >= 2
            assert out.startswith("Error: [OpenHands]"), out
            assert "502" in out, out
            assert "src/app.py" in out, out
            assert 'Send "continue" to resume' in out, out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify_venv_prefix_inspect_glb_and_readonly() -> None:
    from sanctuary.core import openhands_harness
    from oasis import forge3d

    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    expected_py = openhands_harness.workspace_python(root)
    assert openhands_harness._normalize_bash_venv_prefix('.venv\\Scripts\\python.exe -c "print(1)"', root) == '.venv/Scripts/python.exe -c "print(1)"'
    assert openhands_harness._normalize_bash_venv_prefix('.venv\\python -c "print(1)"', root) == f'{expected_py} -c "print(1)"'
    assert openhands_harness._normalize_bash_venv_prefix('.venv/Scripts/python.exe -c "print(1)"', root) == '.venv/Scripts/python.exe -c "print(1)"'

    glb_candidates = sorted((Path(root) / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes").rglob("*.glb"))
    assert glb_candidates, "Expected at least one core .glb mesh"
    info = forge3d.inspect_glb_bytes(glb_candidates[0].read_bytes())
    assert info["vertex_count"] > 0
    assert len(info["dimensions_m"]) == 3
    assert isinstance(info["nodes"], list) and isinstance(info["meshes"], list)

    glb_ev = type("ActionEv", (), {"tool_name": "oasis_engine", "action": type("Act", (), {"command": "inspect_glb"})()})()
    assert openhands_harness.is_readonly_action(glb_ev)


if __name__ == "__main__":
    verify_in_process_architecture_and_cleanup()
    verify_readonly_action_and_skills_filtering()
    verify_plan_readonly_ask_always_and_isolate_worktree()
    verify_grep_single_file_and_readonly_shell()
    verify_local_gguf_non_native_condenser_and_402_bridge()
    verify_max_iterations_error_detail_and_wrapup()
    verify_non_blocking_cancel_and_oasis_skill_discovery()
    verify_never_confirm_readonly_exploration_nudge()
    verify_post_mutation_build_gate()
    verify_oasis_form_skill_and_mesh_metrics()
    verify_verify_extension_and_wrapup_without_build_gate_loop()
    verify_bounded_llm_request_configuration()
    verify_transient_502_recovery_and_llm_turn_budget()
    verify_timeout_condense_and_graceful_wrapup()
    verify_502_condense_and_partial_progress_summary()
    verify_venv_prefix_inspect_glb_and_readonly()
    print("ALL test_openhands_bridge CHECKS PASSED")
