"""Unit tests for Part 5 Item 1: clean-room `sebile.tools` schemas, path sandboxing, executors & extension hooks."""

from __future__ import annotations

from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
for p in (str(PACKAGES_DIR), str(SANCTUARY_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sanctuary.core import quest_manager  # noqa: E402
from sanctuary.tools import journals  # noqa: E402
from sanctuary.tools import tools as sanctuary_tools_mod  # noqa: E402
from sanctuary.variables import settings as vs  # noqa: E402
from sebile import run_program  # noqa: E402
from sebile import tools as sebile_tools  # noqa: E402
from sebile.tools import (  # noqa: E402
    CORE_TOOL_NAMES,
    SandboxViolationError,
    ToolContext,
    ToolSpec,
    apply_patch,
    execute_tool,
    get_tool_schemas,
    read_file,
    register_extension_hook,
    resolve_allowed_tool_names,
    run_command,
    search_code,
    unregister_tool,
    write_file,
)
from sebile.types import ProgramPayload, RunResult  # noqa: E402
from shell import paths as shell_paths  # noqa: E402
from shell import v1_client  # noqa: E402
from shell.archive import archive_graph  # noqa: E402
from shell.vault import social_vault  # noqa: E402


@pytest.fixture
def sandbox_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workdir = tmp_path / "workdir"
    workdir.mkdir(parents=True)
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True)
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir(parents=True)
    progs_dir = tmp_path / "programs"
    progs_dir.mkdir(parents=True)

    monkeypatch.setattr(shell_paths, "SCRATCH_DIR", scratch_dir)
    monkeypatch.setattr(sebile_tools, "SCRATCH_DIR", scratch_dir)
    monkeypatch.setattr(social_vault, "DATA_DIR", vault_dir)
    social_vault.clear_cached_vault_key()
    archive_graph.clear()

    monkeypatch.setattr(vs, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(shell_paths, "SANCTUARY_PROGRAMS_DIR", progs_dir)
    monkeypatch.setattr(journals, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(quest_manager, "PROGRAMS_DIR", str(progs_dir))

    ctx = ToolContext(
        workdir=workdir,
        program_id="test_prog",
        session_id="test_sess",
        scratch_dir=scratch_dir,
    )
    yield {
        "tmp_path": tmp_path,
        "workdir": workdir,
        "scratch_dir": scratch_dir,
        "outside_dir": outside_dir,
        "programs_dir": progs_dir,
        "ctx": ctx,
    }

    social_vault.clear_cached_vault_key()
    archive_graph.clear()


def test_openai_schemas_capability_aliases_and_zero_regex() -> None:
    assert "re" not in sebile_tools.__dict__
    assert not hasattr(sebile_tools, "WEB_BAND_SCHEMAS")

    schemas = get_tool_schemas(CORE_TOOL_NAMES)
    assert [s["function"]["name"] for s in schemas] == list(CORE_TOOL_NAMES)
    for schema in schemas:
        assert schema["type"] == "function"
        fn = schema["function"]
        assert fn["description"]
        params = fn["parameters"]
        assert params["type"] == "object"
        assert isinstance(params["properties"], dict)
        assert params["additionalProperties"] is False

    # Built-in `.agents/agents/oasis-modeler.md` tool names expand to canonical clean-room tools
    expanded = resolve_allowed_tool_names(["file_editor", "grep", "glob", "terminal", "oasis_engine"])
    assert expanded == ["read_file", "write_file", "apply_patch", "search_code", "run_command", "oasis_engine"]

    # read_only filters out mutating tools
    ro_names = resolve_allowed_tool_names(["file_editor", "grep", "terminal", "oasis_engine"], read_only=True)
    assert ro_names == ["read_file", "search_code"]


def test_strict_path_sandboxing_blocks_escapes_and_allows_scratch(sandbox_env: dict) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    outside_dir: Path = sandbox_env["outside_dir"]
    ctx: ToolContext = sandbox_env["ctx"]

    # Allowed writes: workdir and SCRATCH_DIR
    out_work = write_file("notes/ok.txt", "inside workdir\n", workdir=workdir, scratch_dir=scratch_dir)
    assert "Wrote" in out_work
    assert (workdir / "notes" / "ok.txt").read_text(encoding="utf-8") == "inside workdir\n"

    scratch_target = scratch_dir / "temp_artifact.txt"
    out_scratch = write_file(scratch_target, "inside scratch\n", workdir=workdir, scratch_dir=scratch_dir)
    assert "Wrote" in out_scratch
    assert scratch_target.read_text(encoding="utf-8") == "inside scratch\n"

    # Disallowed writes: ../ escape, outside absolute path, .git internal metadata
    with pytest.raises(SandboxViolationError):
        write_file("../outside/pwn.txt", "bad", workdir=workdir, scratch_dir=scratch_dir)
    with pytest.raises(SandboxViolationError):
        write_file(outside_dir / "abs_escape.txt", "bad", workdir=workdir, scratch_dir=scratch_dir)
    with pytest.raises(SandboxViolationError):
        write_file(".git/config", "[core]", workdir=workdir, scratch_dir=scratch_dir)
    with pytest.raises(SandboxViolationError):
        run_command("echo hi", workdir=workdir, cwd=outside_dir, scratch_dir=scratch_dir)

    # Atomic patch escape: touching an outside file aborts without mutating in-bounds files
    (workdir / "keep.txt").write_text("before\n", encoding="utf-8")
    escape_patch = (
        "--- a/keep.txt\n"
        "+++ b/keep.txt\n"
        "@@ -1,1 +1,1 @@\n"
        "-before\n"
        "+after\n"
        "--- /dev/null\n"
        "+++ b/../outside/evil.txt\n"
        "@@ -0,0 +1,1 @@\n"
        "+owned\n"
    )
    with pytest.raises(SandboxViolationError):
        apply_patch(escape_patch, workdir=workdir, scratch_dir=scratch_dir)
    assert (workdir / "keep.txt").read_text(encoding="utf-8") == "before\n"
    assert not (outside_dir / "evil.txt").exists()

    # Dispatch error formatting + read_only + allowlist enforcement
    denied_msg = execute_tool(
        "write_file",
        json.dumps({"path": "../escape.txt", "content": "x"}),
        ctx,
    )
    assert denied_msg.startswith("Error: Sandbox violation:")

    ro_ctx = ToolContext(workdir=workdir, scratch_dir=scratch_dir, read_only=True)
    ro_msg = execute_tool("write_file", {"path": "x.txt", "content": "x"}, ro_ctx)
    assert "read-only" in ro_msg

    allow_msg = execute_tool("write_file", {"path": "x.txt", "content": "x"}, ctx, allowed_tools=["read_file"])
    assert "not enabled" in allow_msg

    # Symlink escape check (skip gracefully only if Windows symlink privilege is unavailable)
    link_path = workdir / "escape_link"
    try:
        link_path.symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        pass
    else:
        with pytest.raises(SandboxViolationError):
            write_file("escape_link/via_link.txt", "bad", workdir=workdir, scratch_dir=scratch_dir)


def test_core_executors_read_write_patch_search_and_command(sandbox_env: dict) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    ctx: ToolContext = sandbox_env["ctx"]

    # write_file (create + append) & read_file line-range slicing
    write_file("src/app.py", "line1\nline2\nline3\nline4\n", workdir=workdir, scratch_dir=scratch_dir)
    write_file("src/app.py", "line5\n", workdir=workdir, append=True, scratch_dir=scratch_dir)
    sliced = read_file("src/app.py", workdir=workdir, start_line=2, end_line=4, scratch_dir=scratch_dir)
    assert "2: line2" in sliced
    assert "4: line4" in sliced
    assert "1: line1" not in sliced
    assert "src/" in read_file(".", workdir=workdir, scratch_dir=scratch_dir)

    # apply_patch: unified diff update + add
    udiff = (
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -2,2 +2,2 @@\n"
        "-line2\n"
        "+line_two\n"
        " line3\n"
        "--- /dev/null\n"
        "+++ b/src/helper.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def greet():\n"
        "+    return 'hello'\n"
    )
    res_u = apply_patch(udiff, workdir=workdir, scratch_dir=scratch_dir)
    assert "updated" in res_u and "added" in res_u
    assert "line_two" in (workdir / "src" / "app.py").read_text(encoding="utf-8")
    assert "def greet():" in (workdir / "src" / "helper.py").read_text(encoding="utf-8")

    # apply_patch: '*** Begin Patch' update + delete
    begin_patch = (
        "*** Begin Patch\n"
        "*** Update File: src/helper.py\n"
        "@@\n"
        " def greet():\n"
        "-    return 'hello'\n"
        "+    return 'hi'\n"
        "*** Delete File: src/app.py\n"
        "*** End Patch\n"
    )
    res_b = apply_patch(begin_patch, workdir=workdir, scratch_dir=scratch_dir)
    assert "updated" in res_b and "deleted" in res_b
    assert not (workdir / "src" / "app.py").exists()
    assert "return 'hi'" in (workdir / "src" / "helper.py").read_text(encoding="utf-8")

    # search_code with include glob filter
    write_file("docs/readme.md", "No greet here\njust prose\n", workdir=workdir, scratch_dir=scratch_dir)
    hits_py = search_code("greet", workdir=workdir, include="*.py", scratch_dir=scratch_dir)
    assert "src/helper.py:1: def greet():" in hits_py
    assert "readme.md" not in hits_py

    # run_command execution via execute_tool + timeout kill check
    cmd_out = execute_tool(
        "run_command",
        {"command": 'python -c "import pathlib; print(pathlib.Path.cwd().name)"'},
        ctx,
        catch_errors=False,
    )
    assert "[exit=0]" in cmd_out
    assert "workdir" in cmd_out

    timeout_out = run_command(
        'python -c "import time; time.sleep(10)"',
        workdir=workdir,
        timeout=1.0,
        scratch_dir=scratch_dir,
    )
    assert "[timeout after 1s" in timeout_out


def test_domain_extension_hooks_sanctuary_browser_oasis_and_custom(
    sandbox_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    ctx: ToolContext = sandbox_env["ctx"]

    # 1. Sanctuary Archive journals + lorebook + speech sandboxing
    j_res = execute_tool(
        "add_journal_entry",
        {"keyphrases": "clockwork,observatory", "content": "Calibrated brass telescope."},
        ctx,
        catch_errors=False,
    )
    assert "Saved Archive journal" in j_res
    assert "brass telescope" in execute_tool("query_journals", {"query": "observatory"}, ctx, catch_errors=False)

    lb_res = execute_tool(
        "import_lorebook",
        {
            "filename": "sky.json",
            "book": {"name": "Sky Lore", "entries": [{"keys": ["comet"], "content": "Comet arrives at dusk."}]},
        },
        ctx,
        catch_errors=False,
    )
    assert "archive:lorebook:test_prog:sky.json" in lb_res
    assert "Comet arrives at dusk." in execute_tool("query_lorebook", {"query": "Watch the comet tonight"}, ctx, catch_errors=False)

    with pytest.raises(SandboxViolationError):
        execute_tool("synthesize_speech", {"text": "hi", "output_path": "../bad.wav"}, ctx, catch_errors=False)

    # 2. Browser Gecko IPC hook (`browser_action` / `gecko_ipc`)
    def _mock_gecko_ui():
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with sanctuary_tools_mod.pending_browser_commands_lock:
                for cmd in list(sanctuary_tools_mod.pending_browser_commands.values()):
                    if cmd.get("session_id") == "test_sess" and cmd.get("status") == "pending":
                        cmd["result"] = {
                            "ok": True,
                            "title": "Sanctuary Home",
                            "url": "https://127.0.0.1:5000",
                            "snapshot": "[e1] Button: Open Archive",
                        }
                        cmd["status"] = "completed"
                        cmd["event"].set()
                        return
            time.sleep(0.02)

    t = threading.Thread(target=_mock_gecko_ui, daemon=True)
    t.start()
    gecko_out = execute_tool("gecko_ipc", {"action": "snapshot"}, ctx, catch_errors=False)
    t.join(timeout=2.0)
    assert "[Sanctuary Browser" in gecko_out
    assert "[e1] Button: Open Archive" in gecko_out

    # 3. Oasis `forge_pack` hook (enforces loadorder.yaml file path + sandboxes build output)
    lo_dir = workdir / "plugins"
    lo_dir.mkdir()
    lo_file = lo_dir / "loadorder.yaml"
    lo_file.write_text("plugins:\n  - id: core\n    enabled: true\n", encoding="utf-8")

    with pytest.raises(ValueError, match="loadorder.yaml"):
        execute_tool(
            "forge-pack",
            {"subcommand": "validate", "loadorder_path": str(lo_dir)},
            ctx,
            catch_errors=False,
        )

    fake_exe = workdir / "forge-pack.exe"
    fake_exe.write_text("", encoding="utf-8")
    seen_argv: list[list[str]] = []

    def _fake_run(argv, **_kwargs):
        seen_argv.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout='{"ok":true,"records":4}', stderr="")

    monkeypatch.setattr("oasis.routes.oasis.resolve_engine_binary", lambda _name: fake_exe)
    monkeypatch.setattr(sebile_tools.subprocess, "run", _fake_run)

    with pytest.raises(SandboxViolationError):
        execute_tool(
            "forge_pack",
            {"subcommand": "build", "loadorder_path": str(lo_file), "output_opak": "../escape.opak"},
            ctx,
            catch_errors=False,
        )

    build_out = execute_tool(
        "forge_pack",
        {"subcommand": "build", "loadorder_path": str(lo_file), "output_opak": "dist/test.opak"},
        ctx,
        catch_errors=False,
    )
    assert '"ok":true' in build_out
    assert seen_argv[-1][1:5] == ["build", str(lo_file), "--out", str(workdir / "dist" / "test.opak")]

    # 4. Custom extension hook registration & unregister lifecycle
    def _custom_hook():
        return [
            ToolSpec(
                name="custom_ping",
                description="Echo ping payload.",
                parameters={"type": "object", "properties": {"msg": {"type": "string"}}, "additionalProperties": False},
                executor=lambda args, _c: f"pong:{args.get('msg', '')}",
                domain="custom_test",
            )
        ]

    register_extension_hook("custom_test", _custom_hook)
    try:
        assert execute_tool("custom_ping", {"msg": "ok"}, ctx, catch_errors=False) == "pong:ok"
    finally:
        unregister_tool("custom_ping")
        sebile_tools._EXTENSION_HOOKS.pop("custom_test", None)
        sebile_tools._LOADED_HOOKS.discard("custom_test")


# ---------------------------------------------------------------------------
# Part 5 Item 2: clean-room `sebile.run_program` & local `/v1` client tests
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_v1_server():
    """Spin up a local HTTP `/v1` OpenAI-compatible server for real end-to-end `run_program` tests."""
    v1_client.clear_quota_cooldown()
    state: dict[str, Any] = {
        "handler": None,
        "requests": [],
    }

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/v1/models":
                body = json.dumps(
                    {
                        "data": [
                            {
                                "id": "mock-local-model",
                                "context_length": 32768,
                                "max_output_tokens": 8192,
                            }
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            req_json = json.loads(raw.decode("utf-8"))
            call_idx = len(state["requests"])
            state["requests"].append(req_json)

            responder = state["handler"]
            assert callable(responder), "Test must set server.handler"
            spec = responder(req_json, call_idx)
            status_code = int(spec.get("status", 200))

            if status_code != 200 or spec.get("mode", "sse") == "json":
                payload = json.dumps(spec.get("json", {})).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            events: list[dict[str, Any]] = list(spec.get("sse", []))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for ev in events:
                line = f"data: {json.dumps(ev)}\n\n".encode("utf-8")
                self.wfile.write(line)
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    class _ServerCtl:
        def __init__(self) -> None:
            self.base_url = f"http://127.0.0.1:{port}/v1"
            self.requests: list[dict[str, Any]] = state["requests"]

        def set_handler(self, fn: Callable[[dict[str, Any], int], dict[str, Any]]) -> None:
            self.requests.clear()
            state["handler"] = fn

    ctl = _ServerCtl()
    try:
        yield ctl
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        v1_client.clear_quota_cooldown()


def _sse_tool_turn(
    tool_calls: list[tuple[str, str, dict[str, Any]]],
    *,
    content: str = "",
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    if content:
        events.append({"choices": [{"delta": {"content": content}}]})
    for idx, (tc_id, name, args) in enumerate(tool_calls):
        raw_args = json.dumps(args)
        mid = max(1, len(raw_args) // 2)
        events.append(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": idx,
                                    "id": tc_id,
                                    "function": {"name": name, "arguments": raw_args[:mid]},
                                }
                            ]
                        }
                    }
                ]
            }
        )
        events.append(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": idx,
                                    "function": {"arguments": raw_args[mid:]},
                                }
                            ]
                        }
                    }
                ]
            }
        )
    events.append({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
    if usage:
        events.append({"choices": [], "usage": usage})
    return {"mode": "sse", "sse": events}


def _sse_text_turn(
    content: str,
    *,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    half = max(1, len(content) // 2)
    events: list[dict[str, Any]] = [
        {"choices": [{"delta": {"content": content[:half]}}]},
        {"choices": [{"delta": {"content": content[half:]}, "finish_reason": "stop"}]},
    ]
    if usage:
        events.append({"choices": [], "usage": usage})
    return {"mode": "sse", "sse": events}


def _init_git_repo(workdir: Path, initial_files: dict[str, str]) -> None:
    for rel, text in initial_files.items():
        p = workdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    for args in (
        ["init"],
        ["config", "user.email", "sebile-test@example.com"],
        ["config", "user.name", "Sebile Test"],
        ["add", "."],
        ["-c", "commit.gpgsign=false", "commit", "-m", "initial"],
    ):
        proc = subprocess.run(
            ["git", *args],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            check=True,
        )
        assert proc.returncode == 0


def test_run_program_completes_multiturn_tool_loop_with_git_diff(
    sandbox_env: dict,
    mock_v1_server,
    monkeypatch,
) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    _init_git_repo(workdir, {"app.py": "def add(a, b):\n    return a - b\n"})

    patch_text = (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def add(a, b):\n"
        "-    return a - b\n"
        "+    return a + b\n"
    )

    def _scripted(req: dict[str, Any], idx: int) -> dict[str, Any]:
        assert req["model"] == "mock-local-model"
        tool_names = [t["function"]["name"] for t in req.get("tools") or []]
        assert "read_file" in tool_names
        assert "apply_patch" in tool_names
        assert "write_file" in tool_names

        if idx == 0:
            return _sse_tool_turn(
                [("call_1", "read_file", {"path": "app.py"})],
                usage={"prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120},
            )
        if idx == 1:
            last_msg = req["messages"][-1]
            assert last_msg["role"] == "tool"
            assert "return a - b" in last_msg["content"]
            return _sse_tool_turn(
                [
                    ("call_2", "apply_patch", {"patch": patch_text}),
                    ("call_3", "write_file", {"path": "notes.txt", "content": "verified fix\n"}),
                ],
                usage={"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
            )
        assert idx == 2
        assert req["messages"][-2]["role"] == "tool"
        assert req["messages"][-1]["role"] == "tool"
        return _sse_text_turn(
            "Fixed add() and wrote notes.txt.",
            usage={"prompt_tokens": 70, "completion_tokens": 20, "total_tokens": 90},
        )

    mock_v1_server.set_handler(_scripted)
    seen_callbacks: list[dict[str, Any]] = []
    payload = ProgramPayload(
        id="sebile-coder",
        name="Sebile Coder",
        persona_prompt="You fix bugs with surgical patches.",
        model_tier="local",
        allowed_tools=["file_editor"],
        skills=[],
        max_iterations=6,
        token_budget=4096,
    )

    res = run_program(
        payload,
        "Fix add() in app.py and record notes.txt",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
        on_tool_call=seen_callbacks.append,
    )

    assert res.ok is True
    assert res.status == "completed"
    assert res.program_id == "sebile-coder"
    assert res.summary == "Fixed add() and wrote notes.txt."
    assert res.iterations == 3
    assert res.tokens_used == 390
    assert res.error is None
    assert [c["name"] for c in res.tool_calls] == ["read_file", "apply_patch", "write_file"]
    assert all(c["ok"] is True for c in res.tool_calls)
    assert len(seen_callbacks) == 3
    assert "-    return a - b" in res.diff
    assert "+    return a + b" in res.diff
    assert "+++ b/notes.txt" in res.diff
    assert "+verified fix" in res.diff
    assert (workdir / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"
    assert RunResult.from_json(res.to_json()) == res


def test_run_program_non_git_workdir_diff_and_compaction(
    sandbox_env: dict,
    mock_v1_server,
) -> None:
    plain_dir = sandbox_env["tmp_path"] / "plain_workdir"
    plain_dir.mkdir()
    scratch_dir: Path = sandbox_env["scratch_dir"]
    (plain_dir / "config.txt").write_text("mode=dev\n", encoding="utf-8")

    noisy_cmd = (
        "python -c \"import sys; "
        "[print('\\x1b[32mline item ' + str(i) + '\\x1b[0m') for i in range(40)]\""
    )

    def _scripted(req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx == 0:
            return {
                "mode": "json",
                "json": {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "cmd_1",
                                        "type": "function",
                                        "function": {
                                            "name": "run_command",
                                            "arguments": json.dumps({"command": noisy_cmd}),
                                        },
                                    },
                                    {
                                        "id": "wr_1",
                                        "type": "function",
                                        "function": {
                                            "name": "write_file",
                                            "arguments": json.dumps({"path": "config.txt", "content": "mode=prod\n"}),
                                        },
                                    },
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 30, "total_tokens": 80},
                },
            }
        cmd_tool_msg = next(m for m in req["messages"] if m.get("role") == "tool" and m.get("tool_call_id") == "cmd_1")
        assert "\x1b[" not in cmd_tool_msg["content"]
        assert "⟨×" in cmd_tool_msg["content"]
        return _sse_text_turn("Configured prod mode after checking logs.", usage={"total_tokens": 45})

    mock_v1_server.set_handler(_scripted)
    payload = ProgramPayload(
        id="plain-worker",
        model_tier="inherit",
        allowed_tools=["file_editor", "terminal"],
        max_iterations=5,
        token_budget=4096,
    )

    res = run_program(
        payload,
        "Check output and switch config.txt to prod",
        plain_dir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )

    assert res.ok is True
    assert res.tokens_used == 125
    assert "--- a/config.txt" in res.diff
    assert "+++ b/config.txt" in res.diff
    assert "-mode=dev" in res.diff
    assert "+mode=prod" in res.diff


def test_run_program_unbounded_progress_and_runaway_detector(
    sandbox_env: dict,
    mock_v1_server,
) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    (workdir / "data.txt").write_text("\n".join(f"line {i}" for i in range(60)) + "\n", encoding="utf-8")

    # 1. Legitimate multi-step progress (>35 turns) runs unbounded when each step reads new ranges
    def _multi_file_script(_req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx < 40:
            return _sse_tool_turn(
                [(f"step_{idx}", "read_file", {"path": "data.txt", "start_line": idx + 1, "end_line": idx + 1})],
                usage={"total_tokens": 10},
            )
        return _sse_text_turn("Finished 40-step review.", usage={"total_tokens": 10})

    mock_v1_server.set_handler(_multi_file_script)
    unbounded_payload = ProgramPayload(
        id="unbounded-worker",
        model_tier="local",
        allowed_tools=["read_file"],
        max_iterations=0,
        token_budget=100_000,
    )
    ok_res = run_program(
        unbounded_payload,
        "Inspect data.txt across 40 steps",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert ok_res.ok is True
    assert ok_res.iterations == 41

    # 2. Runaway identical loop is caught and stopped cleanly without needing an iteration cap
    mock_v1_server.set_handler(
        lambda _req, i: _sse_tool_turn(
            [(f"loop_{i}", "read_file", {"path": "data.txt"})],
            usage={"total_tokens": 25},
        )
    )
    loop_res = run_program(
        unbounded_payload,
        "Inspect data.txt repeatedly",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert loop_res.ok is False
    assert loop_res.status == "failed"
    assert loop_res.iterations == 5
    assert "Runaway loop detected" in (loop_res.error or "")

    # 3. token_budget exhaustion
    def _budget_script(_req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx == 0:
            return _sse_tool_turn(
                [("b_1", "read_file", {"path": "data.txt"})],
                usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            )
        return _sse_tool_turn(
            [("b_2", "read_file", {"path": "data.txt"})],
            usage={"prompt_tokens": 90, "completion_tokens": 30, "total_tokens": 120},
        )

    mock_v1_server.set_handler(_budget_script)
    budget_payload = ProgramPayload(
        id="budget-cap",
        model_tier="local",
        allowed_tools=["read_file"],
        max_iterations=0,
        token_budget=200,
    )
    budget_res = run_program(
        budget_payload,
        "Read data.txt under strict token budget",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert budget_res.ok is False
    assert budget_res.status == "token_budget"
    assert budget_res.iterations == 2
    assert budget_res.tokens_used == 270
    assert len(budget_res.tool_calls) == 1
    assert "token_budget" in (budget_res.error or "")


def test_run_program_handles_failures_cancellation_and_sandbox_recovery(
    sandbox_env: dict,
    mock_v1_server,
) -> None:
    workdir: Path = sandbox_env["workdir"]
    outside_dir: Path = sandbox_env["outside_dir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    payload = ProgramPayload(
        id="resilient-worker",
        model_tier="local",
        allowed_tools=["file_editor"],
        max_iterations=5,
        token_budget=4096,
    )

    # 1. HTTP 402 quota exhaustion -> status="failed"
    mock_v1_server.set_handler(
        lambda _req, _idx: {"status": 402, "json": {"error": {"message": "insufficient credits"}}}
    )
    res_402 = run_program(
        payload,
        "Attempt task with exhausted quota",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert res_402.ok is False
    assert res_402.status == "failed"
    assert "402" in (res_402.error or "")
    v1_client.clear_quota_cooldown()

    # 2. Explicit model `FAILED:` reply -> status="failed"
    mock_v1_server.set_handler(
        lambda _req, _idx: _sse_text_turn("FAILED: missing database fixture", usage={"total_tokens": 40})
    )
    res_explicit_fail = run_program(
        payload,
        "Run migration",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert res_explicit_fail.ok is False
    assert res_explicit_fail.status == "failed"
    assert "missing database fixture" in (res_explicit_fail.error or "")

    # 3. Cancellation after Turn 1 via cancel_event -> status="cancelled"
    cancel_ev = threading.Event()
    mock_v1_server.set_handler(
        lambda _req, idx: _sse_tool_turn(
            [(f"c_{idx}", "write_file", {"path": "partial.txt", "content": "wip\n"})],
            usage={"total_tokens": 50},
        )
    )
    res_cancel = run_program(
        payload,
        "Write files until cancelled",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
        cancel_event=cancel_ev,
        on_tool_call=lambda _entry: cancel_ev.set(),
    )
    assert res_cancel.status == "cancelled"
    assert res_cancel.iterations == 1
    assert len(res_cancel.tool_calls) == 1

    # 4. Sandbox violation + malformed args self-correction -> completes cleanly inside workdir
    (workdir / "partial.txt").unlink(missing_ok=True)

    def _sandbox_recovery(req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx == 0:
            return _sse_tool_turn(
                [("bad_1", "write_file", {"path": "../outside/escape.txt", "content": "pwn"})],
                usage={"total_tokens": 60},
            )
        if idx == 1:
            err_msg = req["messages"][-1]["content"]
            assert err_msg.startswith("Error: Sandbox violation:")
            return _sse_tool_turn(
                [("ok_1", "write_file", {"path": "safe.txt", "content": "contained\n"})],
                usage={"total_tokens": 70},
            )
        return _sse_text_turn("Wrote safe.txt inside workdir.", usage={"total_tokens": 35})

    mock_v1_server.set_handler(_sandbox_recovery)
    res_recover = run_program(
        payload,
        "Write output safely",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert res_recover.ok is True
    assert res_recover.tool_calls[0]["ok"] is False
    assert res_recover.tool_calls[1]["ok"] is True
    assert not (outside_dir / "escape.txt").exists()
    assert (workdir / "safe.txt").read_text(encoding="utf-8") == "contained\n"
    assert "+++ b/safe.txt" in res_recover.diff

    # 5. Pure zero-tool ProgramPayload (`allowed_tools=[]`) passes tools=None cleanly
    mock_v1_server.set_handler(
        lambda req, _idx: (
            _sse_text_turn("Pure persona reply.", usage={"total_tokens": 20})
            if "tools" not in req
            else {"status": 400, "json": {"error": "tools should not be sent"}}
        )
    )
    chat_payload = ProgramPayload(
        id="persona-only",
        persona_prompt="Speak briefly.",
        model_tier="local",
        allowed_tools=[],
    )
    chat_res = run_program(
        chat_payload,
        "Say hello",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert chat_res.ok is True
    assert chat_res.summary == "Pure persona reply."


def test_scheduler_and_chat_routes_delegate_to_run_program_clean_room(
    sandbox_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timedelta
    from flask import Flask
    from sanctuary.core import quest_manager
    from sanctuary.routes.chat import chat_bp
    from sanctuary.tools import tools as sanctuary_tools_mod
    from sebile import runner as sebile_runner
    from sebile import scheduler

    workdir: Path = sandbox_env["workdir"]
    programs_dir: Path = sandbox_env["programs_dir"]
    sebile_dir = programs_dir / "sebile"
    sebile_dir.mkdir(parents=True, exist_ok=True)
    (sebile_dir / "sebile.json").write_text(json.dumps({"name": "Sebile"}), encoding="utf-8")

    monkeypatch.setattr(sebile_runner, "get_active_program", lambda: "sebile")
    monkeypatch.setattr(sebile_runner, "get_active_session", lambda: "sched_sess")
    monkeypatch.setattr(sanctuary_tools_mod, "resolve_coding_workspace", lambda _raw="": (str(workdir), "", ""))

    run_calls: list[dict[str, Any]] = []

    def _fake_run_program(payload: ProgramPayload, task: str, target_workdir: Path | str, **kwargs: Any) -> RunResult:
        run_calls.append({"payload": payload, "task": task, "workdir": Path(target_workdir), **kwargs})
        return RunResult(
            status="completed",
            summary=f"ran:{payload.id}:{len(task)}",
            iterations=1,
            tokens_used=77,
            program_id=payload.id,
        )

    monkeypatch.setattr(sebile_runner, "run_program", _fake_run_program)

    # 1. Scheduler delegates due quest automation directly through runner.run_program
    now = datetime.now().astimezone()
    quest = quest_manager.add_quest(
        title="Nightly Audit",
        objectives=["Check repo hygiene"],
        due=now - timedelta(minutes=2),
        location="",
        reminder_minutes=15,
        recurrence="daily",
        auto_prompt="Run daily audit check",
        program="sebile",
    )
    assert quest is not None
    triggered = scheduler.evaluate_due_automations(now=now)
    assert triggered == [quest["id"]]
    assert len(run_calls) == 1
    assert "Run daily audit check" in run_calls[0]["task"]
    assert run_calls[0]["workdir"] == workdir.resolve()

    # 2. Flask chat routes (`/v1/chat/completions`, `/api/run_program`, `/chat` steer, `/api/cancel_chat`)
    app = Flask(__name__)
    app.register_blueprint(chat_bp)
    client = app.test_client()

    cmpl_res = client.post(
        "/v1/chat/completions",
        json={"user": "api_sess", "messages": [{"role": "user", "content": "Inspect app"}]},
    )
    assert cmpl_res.status_code == 200
    cmpl_json = cmpl_res.get_json()
    assert cmpl_json["choices"][0]["message"]["content"].startswith("ran:sebile:")
    assert cmpl_json["usage"]["total_tokens"] == 77

    api_res = client.post(
        "/api/run_program",
        json={
            "program_payload": {"id": "custom-worker", "allowed_tools": ["read_file"]},
            "task": "Read README",
            "workdir": str(workdir),
            "read_only": True,
        },
    )
    assert api_res.status_code == 200
    assert api_res.get_json()["program_id"] == "custom-worker"
    assert run_calls[-1]["read_only"] is True

    # 3. Steering (`delivery="steer"`) & rollback (`/api/cancel_chat`) route through `sebile.runner`
    from types import SimpleNamespace
    from sanctuary import state as st
    from sanctuary.routes import chat as chat_routes

    monkeypatch.setattr(chat_routes, "get_active_program", lambda: "sebile")
    monkeypatch.setattr(
        st,
        "runner",
        SimpleNamespace(
            _lock=threading.RLock(),
            program_id="sebile",
            generating_sessions={"steer_chat_sess"},
            sessions_program={"steer_chat_sess": "sebile"},
            sessions_group_meta={},
            _upsert_history_message=lambda _sid, msg: msg,
            _save_session_to_disk=lambda _sid: None,
        ),
    )

    steer_queue: list[str] = []
    entry = {"steer_queue": steer_queue, "cancel_event": threading.Event()}
    sebile_runner._register_active_run("steer_chat_sess", entry)
    try:
        steer_res = client.post(
            "/chat",
            json={
                "session_id": "steer_chat_sess",
                "program_id": "sebile",
                "delivery": "steer",
                "message": "Focus on tests/test_sebile_runner.py",
            },
        )
        assert steer_res.status_code == 202
        assert steer_queue == ["Focus on tests/test_sebile_runner.py"]
    finally:
        sebile_runner._unregister_active_run("steer_chat_sess", entry)
        with sanctuary_tools_mod.session_tool_calls_lock:
            sanctuary_tools_mod.session_harness_states.pop("steer_chat_sess", None)

    with monkeypatch.context() as mp:
        mp.setattr(sebile_runner, "rollback_cancelled_session", lambda sid: {"session": sid, "restored": ["a.py"]})
        cancel_res = client.post("/api/cancel_chat", json={"session_id": "steer_chat_sess"})
        assert cancel_res.status_code == 200
        assert cancel_res.get_json()["rolled_back"] == {"session": "steer_chat_sess", "restored": ["a.py"]}


def test_model_display_search_bounds_noncoding_prompt_and_think_retry(
    sandbox_env: dict,
    mock_v1_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sebile import runner as sebile_runner

    # 1. `_format_model_display_name` strips paths & weight suffixes while keeping Cloud provider prefixes
    assert (
        sebile_runner._format_model_display_name(
            r"C:\LLM\LM-Sanctuary\data\sanctuary\models\llm\Huihui-Qwen3.8-27B-abliterated-Q5_K.gguf"
        )
        == "Huihui-Qwen3.8-27B-abliterated-Q5_K"
    )
    assert (
        sebile_runner._format_model_display_name("llm/Gemma-4-31B-Abliterated-Uncensored.i1-Q4_K_M.gguf")
        == "Gemma-4-31B-Abliterated-Uncensored.i1-Q4_K_M"
    )
    assert sebile_runner._format_model_display_name("openai/greenpt/glm-5.3") == "greenpt/glm-5.3"
    assert sebile_runner._format_model_display_name("local") == ""
    assert sebile_runner._format_model_display_name("deep") == ""

    # 2. `search_code` skips `data/` from workdir root, skips >2 MiB files, and honors `timeout_s`
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    (workdir / "AGENTS.md").write_text("# Workspace rules\nKeep edits minimal.\n", encoding="utf-8")
    (workdir / "src.py").write_text("FIND_ME_TARGET = 1\n", encoding="utf-8")
    (workdir / "data" / "browser").mkdir(parents=True)
    (workdir / "data" / "browser" / "skip.py").write_text("FIND_ME_TARGET = 2\n", encoding="utf-8")
    (workdir / "huge.txt").write_bytes(b"FIND_ME_TARGET " * 180_000)  # > 2 MiB

    root_hits = search_code("FIND_ME_TARGET", workdir=workdir, scratch_dir=scratch_dir)
    assert "src.py:1:" in root_hits
    assert "skip.py" not in root_hits
    assert "huge.txt" not in root_hits

    explicit_data_hits = search_code("FIND_ME_TARGET", workdir=workdir, path="data/browser", scratch_dir=scratch_dir)
    assert "skip.py:1:" in explicit_data_hits

    ticks = iter([100.0, 200.0, 200.0])
    with monkeypatch.context() as mp:
        mp.setattr(sebile_tools.time, "monotonic", lambda: next(ticks))
        timeout_msg = search_code("FIND_ME_TARGET", workdir=workdir, scratch_dir=scratch_dir, timeout_s=15.0)
    assert "timed out after 15s" in timeout_msg

    # 3. `_build_worker_system_prompt` omits AGENTS.md & worker contract when payload has no coding tools
    non_coding = ProgramPayload(
        id="chat-assistant",
        persona_prompt="Speak warmly as Sebile.",
        skills=[],
        allowed_tools=["web_search", "add_journal"],
    )
    non_coding_prompt = sebile_runner._build_worker_system_prompt(non_coding, workdir)
    assert "Speak warmly as Sebile." in non_coding_prompt
    assert "# WORKSPACE AGENTS.MD" not in non_coding_prompt
    assert "# SEBILE WORKER EXECUTION CONTRACT" not in non_coding_prompt

    coding_only = ProgramPayload(
        id="coder-worker",
        persona_prompt="Speak warmly as Sebile.",
        skills=[],
        allowed_tools=["read_file"],
    )
    coding_prompt = sebile_runner._build_worker_system_prompt(coding_only, workdir)
    assert "# WORKSPACE AGENTS.MD" in coding_prompt
    assert "# CODING WORKSPACE" in coding_prompt

    # 4a. `run_program` retries once when response is `<think>`-only
    def _think_only_then_answer(req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx == 0:
            return _sse_text_turn("<think>internal chain only</think>", usage={"total_tokens": 12})
        assert "outside <think> tags" in str(req["messages"][-1]["content"])
        return _sse_text_turn("Visible reply after thinking.", usage={"total_tokens": 18})

    mock_v1_server.set_handler(_think_only_then_answer)
    res_think = run_program(
        non_coding,
        "Hello Sebile",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert res_think.ok is True
    assert res_think.summary == "Visible reply after thinking."
    assert res_think.iterations == 2

    # 4b. `run_program` also retries once when `content` is empty but `reasoning_content` (`had_reasoning`) was emitted
    def _reasoning_field_then_answer(req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx == 0:
            return {
                "mode": "json",
                "json": {
                    "model": r"C:\LLM\LM-Sanctuary\data\sanctuary\models\llm\Huihui-Qwen3.8-27B-abliterated-Q5_K.gguf",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "reasoning_content": "thinking inside separate field",
                            },
                        }
                    ],
                    "usage": {"total_tokens": 15},
                },
            }
        assert "outside <think> tags" in str(req["messages"][-1]["content"])
        return _sse_text_turn("Recovered visible answer.", usage={"total_tokens": 20})

    mock_v1_server.set_handler(_reasoning_field_then_answer)
    res_reasoning = run_program(
        non_coding,
        "Hi again",
        workdir,
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
    )
    assert res_reasoning.ok is True
    assert res_reasoning.summary == "Recovered visible answer."
    assert res_reasoning.iterations == 2


def test_start_exit_coding_tools_and_assistant_compaction(sandbox_env: dict) -> None:
    from unittest import mock
    from sebile import runner as sebile_runner
    from sebile.tools import ToolContext, execute_tool, get_tool_schemas
    from sanctuary.tools import journals as journals_mod
    from sanctuary.tools import tools as tools_mod
    from shell.archive import vault_store
    from shell.vault.social_vault import VaultLockedError

    workdir: Path = sandbox_env["workdir"]
    ctx = ToolContext(
        workdir=workdir,
        program_id="sebile",
        session_id="sess_coding_gate",
        coding_gated=True,
        model_name="glm-5.3",
        context_window_tokens=128_000,
        compaction_limit_tokens=8_000,
        context_used_tokens=500,
        allowed_tools=("*",),
    )

    # 1. Before start_coding: coding tools are locked and omitted from schemas to save context
    pre_names = {t["function"]["name"] for t in get_tool_schemas(["*"], coding_gated=True, coding_active=False)}
    assert "start_coding" in pre_names
    assert "query_coding_notes" in pre_names
    assert "read_file" not in pre_names
    assert "write_file" not in pre_names
    assert "end_coding" not in pre_names
    locked_err = execute_tool("read_file", {"path": "README.md"}, ctx, allowed_tools=["*"])
    assert "locked outside an active coding session" in locked_err

    # 2. Encrypted Archive coding note recall when start_coding begins + VaultLockedError enforcement
    note = journals_mod.add_coding_note(
        "oasis, E_DANGLING_REF",
        "Check tombstones in sanctuary.oesp/records/deleted/",
        program_id="sebile",
        session_id="sess_coding_gate",
    )
    assert note["id"]
    out_start = json.loads(execute_tool("start_coding", {"goal": "Fix oasis E_DANGLING_REF compaction"}, ctx, allowed_tools=["*"]))
    assert out_start["ok"] is True
    assert out_start["phase"] == "coding"
    assert out_start["context_window_tokens"] == 128_000
    assert out_start["compaction_limit_tokens"] == 8_000
    assert out_start["tokens_remaining_before_compaction"] == 7_500
    assert "read_file" in out_start["unlocked_tools"]
    assert "add_coding_note" in out_start["unlocked_tools"]
    assert "end_coding" in out_start["unlocked_tools"]
    assert any("sanctuary.oesp/records/deleted/" in n["content"] for n in out_start["recalled_coding_notes"])
    assert tools_mod.session_harness_states["sess_coding_gate"]["coding_active"] is True

    # While coding is active, start_coding is hidden from schemas so the model never loops start_coding
    mid_names = {t["function"]["name"] for t in get_tool_schemas(["*"], coding_gated=True, coding_active=True)}
    assert "start_coding" not in mid_names
    assert "end_coding" in mid_names
    assert "add_coding_note" in mid_names
    assert "read_file" in mid_names

    # Query & save coding notes via tools; verify vault lock fails closed
    saved_msg = execute_tool(
        "add_coding_note",
        {"keyphrases": "runner.py, compaction", "content": "40/60/80 thresholds warn before char_gate"},
        ctx,
        allowed_tools=["*"],
        catch_errors=False,
    )
    assert "Saved Archive coding note" in saved_msg
    queried = execute_tool("query_coding_notes", {"query": "thresholds"}, ctx, allowed_tools=["*"], catch_errors=False)
    assert "40/60/80 thresholds" in queried

    with mock.patch.object(vault_store, "require_unlocked", side_effect=VaultLockedError("locked")):
        try:
            journals_mod.get_coding_notes("sebile")
            raise AssertionError("Expected VaultLockedError when vault is locked")
        except VaultLockedError:
            pass

    assert journals_mod.delete_coding_note(note["id"], program_id="sebile", session_id="sess_coding_gate") is True

    # 3. end_coding (and exit_coding alias) relocks coding tools
    out_end = json.loads(execute_tool("end_coding", {"summary": "All done"}, ctx, allowed_tools=["*"]))
    assert out_end["ok"] is True
    assert out_end["ended"] is True
    assert out_end["exited"] is True
    assert out_end["tools_locked"] is True
    assert ctx.coding_active is False
    assert tools_mod.session_harness_states["sess_coding_gate"]["coding_exited"] is True
    relocked_err = execute_tool("write_file", {"path": "x.txt", "content": "no"}, ctx, allowed_tools=["*"])
    assert "locked outside an active coding session" in relocked_err

    # Backward-compatible exit_coding alias also works
    execute_tool("start_coding", {"goal": "Second pass"}, ctx, allowed_tools=["*"])
    out_alias = json.loads(execute_tool("exit_coding", {"summary": "Alias exit"}, ctx, allowed_tools=["*"]))
    assert out_alias["ended"] is True

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "<think>secret</think>" + ("A" * 2000)},
        {"role": "user", "content": "next"},
    ]
    sebile_runner._compact_tool_history(msgs, char_gate=1_000)
    assert "<think>" not in msgs[2]["content"]
    assert "...[compacted]..." in msgs[2]["content"]
    assert len(msgs[2]["content"]) < 700


def test_coding_gate_and_40_60_80_compaction_notices_in_run_program(
    sandbox_env: dict,
    mock_v1_server,
) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    (workdir / "sample.txt").write_text("line1\nline2\n", encoding="utf-8")

    seen_requests: list[dict[str, Any]] = []

    def _script(req: dict[str, Any], idx: int) -> dict[str, Any]:
        seen_requests.append(req)
        if idx == 0:
            return _sse_tool_turn(
                [("c_start", "start_coding", {"goal": "Audit sample.txt and track context"})],
                usage={"prompt_tokens": 500, "completion_tokens": 50, "total_tokens": 550},
            )
        if idx == 1:
            # 42% of 10,000 token_budget -> triggers 40% notice
            return _sse_tool_turn(
                [("c_r1", "read_file", {"path": "sample.txt"})],
                usage={"prompt_tokens": 4200, "completion_tokens": 50, "total_tokens": 1000},
            )
        if idx == 2:
            # 63% of 10,000 token_budget -> triggers 60% notice
            return _sse_tool_turn(
                [("c_r2", "read_file", {"path": "sample.txt"})],
                usage={"prompt_tokens": 6300, "completion_tokens": 50, "total_tokens": 1000},
            )
        if idx == 3:
            # 84% of 10,000 token_budget -> triggers 80% notice
            return _sse_tool_turn(
                [("c_note", "add_coding_note", {"keyphrases": "sample.txt", "content": "sample.txt has 2 lines"})],
                usage={"prompt_tokens": 8400, "completion_tokens": 50, "total_tokens": 1000},
            )
        if idx == 4:
            return _sse_tool_turn(
                [("c_end", "end_coding", {"summary": "Saved note and finished."})],
                usage={"prompt_tokens": 8600, "completion_tokens": 40, "total_tokens": 500},
            )
        return _sse_text_turn("Completed audit cleanly.", usage={"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220})

    mock_v1_server.set_handler(_script)
    payload = ProgramPayload(
        id="sebile",
        model_tier="local",
        allowed_tools=["*"],
        max_iterations=8,
        token_budget=10_000,
    )
    res = run_program(
        payload,
        "Audit sample.txt carefully",
        workdir,
        session_id="sess_thresholds",
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
        require_coding_gate=True,
    )
    assert res.ok is True
    assert "Completed audit cleanly" in res.summary

    # Verify tool schemas gated -> unlocked -> relocked across iterations
    t0 = {t["function"]["name"] for t in (seen_requests[0].get("tools") or [])}
    t1 = {t["function"]["name"] for t in (seen_requests[1].get("tools") or [])}
    t5 = {t["function"]["name"] for t in (seen_requests[5].get("tools") or [])}
    assert "start_coding" in t0 and "read_file" not in t0
    assert "read_file" in t1 and "end_coding" in t1 and "start_coding" not in t1
    assert "read_file" not in t5 and "start_coding" in t5

    # Verify 40%, 60%, and 80% compaction notices fired once each and prompted add_coding_note
    outputs = [tc["output"] for tc in res.tool_calls]
    assert "context_window_tokens" in outputs[0]
    assert "40% compaction threshold reached" in outputs[1]
    assert "add_coding_note" in outputs[1]
    assert "60% compaction threshold reached" in outputs[2]
    assert "80% compaction threshold reached" in outputs[3]


def test_sliding_context_budgets_coding_text_suppression_and_harness_log(
    sandbox_env: dict,
    mock_v1_server,
    monkeypatch,
) -> None:
    from sebile.runner import compute_sliding_context_budgets
    from sanctuary.tools import journals as journals_mod
    from shell import paths as shell_paths
    from shell import v1_client

    # 1. Sliding scale monotonically expands compaction & token budgets from 16k local -> 256k Kimi -> 1M Cloud
    b_16k = compute_sliding_context_budgets(16_384, max_iterations=35)
    b_128k = compute_sliding_context_budgets(131_072, max_iterations=35)
    b_256k = compute_sliding_context_budgets(262_144, max_iterations=35)
    b_1m = compute_sliding_context_budgets(1_000_000, max_iterations=35)

    assert b_16k["compaction_limit_tokens"] < b_128k["compaction_limit_tokens"] < b_256k["compaction_limit_tokens"] < b_1m["compaction_limit_tokens"]
    assert b_16k["effective_token_budget"] < b_128k["effective_token_budget"] < b_256k["effective_token_budget"] < b_1m["effective_token_budget"]
    assert b_16k["per_tool_chars"] < b_256k["per_tool_chars"]
    assert b_256k["compaction_limit_tokens"] >= 200_000
    assert b_256k["effective_token_budget"] >= 3_000_000

    # GreenPT / provider-prefixed model lookup matches bare /v1/models & /v1/pricing entries
    matched = v1_client._lookup_cached_model_entry(
        {"kimi-k2.5": {"context_tokens": 262_144}},
        "greenpt/kimi-k2.5",
        provider="greenpt",
    )
    assert matched["context_tokens"] == 262_144

    # 2. Mid-coding emitted prose is suppressed unless written to coding diary, and telemetry logs to HARNESS_LOG_PATH
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    log_path = sandbox_env["tmp_path"] / "logs" / "sanctuary_harness.log"
    monkeypatch.setattr(shell_paths, "HARNESS_LOG_PATH", log_path)
    (workdir / "mod.py").write_text("X = 1\n", encoding="utf-8")

    seen_reqs: list[dict[str, Any]] = []

    def _suppression_script(req: dict[str, Any], idx: int) -> dict[str, Any]:
        seen_reqs.append(req)
        if idx == 0:
            return _sse_tool_turn(
                [("s0", "start_coding", {"goal": "Inspect mod.py quietly"})],
                content="UNSAVED_START_CHATTER",
                usage={"prompt_tokens": 400, "completion_tokens": 30, "total_tokens": 430},
            )
        if idx == 1:
            return _sse_tool_turn(
                [("s1", "read_file", {"path": "mod.py"})],
                content="UNSAVED_MID_CODING_CHATTER",
                usage={"prompt_tokens": 500, "completion_tokens": 30, "total_tokens": 530},
            )
        if idx == 2:
            # Model tries to emit free text mid-coding without calling end_coding -> must be suppressed & nudged
            return _sse_text_turn(
                "PREMATURE_MID_CODING_MONOLOGUE",
                usage={"prompt_tokens": 550, "completion_tokens": 40, "total_tokens": 590},
            )
        if idx == 3:
            # Model persists real finding to coding diary and closes coding
            return _sse_tool_turn(
                [
                    ("s2", "add_coding_note", {"keyphrases": "mod.py", "content": "DIARY_RECORDED_FACT: X = 1"}),
                    ("s3", "end_coding", {"summary": "Inspected mod.py and recorded diary note."}),
                ],
                content="UNSAVED_END_TURN_CHATTER",
                usage={"prompt_tokens": 600, "completion_tokens": 45, "total_tokens": 645},
            )
        return _sse_text_turn(
            "All checked — X is 1 in mod.py.",
            usage={"prompt_tokens": 300, "completion_tokens": 25, "total_tokens": 325},
        )

    mock_v1_server.set_handler(_suppression_script)
    payload = ProgramPayload(
        id="sebile",
        model_tier="local",
        allowed_tools=["*"],
        max_iterations=8,
    )
    assert payload.token_budget == 0  # default auto-scales from working model context window

    res = run_program(
        payload,
        "Check mod.py",
        workdir,
        session_id="sess_suppress",
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
        require_coding_gate=True,
    )
    assert res.ok is True
    assert res.summary == "All checked — X is 1 in mod.py."
    for forbidden in ("UNSAVED_START_CHATTER", "UNSAVED_MID_CODING_CHATTER", "PREMATURE_MID_CODING_MONOLOGUE", "UNSAVED_END_TURN_CHATTER"):
        assert forbidden not in res.summary
        # Suppressed mid-coding prose must never remain in assistant message history sent to the LLM
        for m in seen_reqs[-1]["messages"]:
            assert forbidden not in str(m.get("content") or "")

    notes = journals_mod.get_coding_notes("sebile", session_id="sess_suppress")
    assert any("DIARY_RECORDED_FACT: X = 1" in n["content"] for n in notes)
    assert journals_mod.get_coding_notes("sebile", session_id="other_session") == []

    assert log_path.is_file()
    logged = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(logged) >= 1
    row = logged[0]
    assert row["session_id"] == "sess_suppress"
    assert row["stop_reason"] == "end_coding"
    assert row["suppressed_coding_text_turns"] >= 2
    assert row["effective_token_budget"] >= 65_536


def test_oasis_engine_runs_in_bounded_subprocess_and_supports_frames_alias(sandbox_env: dict) -> None:
    from oasis import cli as oasis_cli

    parsed = oasis_cli._build_parser().parse_args(["headless-smoke", "--frames", "60"])
    assert parsed.ticks == 60

    ctx = ToolContext(
        workdir=sandbox_env["workdir"],
        scratch_dir=sandbox_env["scratch_dir"],
        timeout_s=15.0,
        allowed_tools=("oasis_engine",),
    )
    out = execute_tool("oasis_engine", {"argv": ["modeling-status"]}, ctx, allowed_tools=["oasis_engine"], catch_errors=False)
    data = json.loads(out)
    assert isinstance(data, dict)


def test_instant_cancel_kills_running_terminal_process_and_rolls_back_turn_changes(
    sandbox_env: dict,
    mock_v1_server,
) -> None:
    from sebile import runner as sebile_runner
    from sebile import worktrees

    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    target_file = workdir / "code.py"
    pre_dirty = workdir / "user_wip.py"
    target_file.write_text("ORIGINAL = True\n", encoding="utf-8")
    pre_dirty.write_text("KEEP_ME = 123\n", encoding="utf-8")

    marker = scratch_dir / "cmd_started.flag"
    sid = "sess_instant_stop"

    def _slow_cmd_handler(req: dict[str, Any], idx: int) -> dict[str, Any]:
        if idx == 0:
            py_cmd = (
                f'"{sys.executable}" -c "import pathlib, time; '
                f'pathlib.Path(r\'{marker}\').write_text(\'running\'); '
                'time.sleep(30)"'
            )
            return _sse_tool_turn(
                [
                    ("w1", "write_file", {"path": "code.py", "content": "MUTATED_BY_TURN = True\n"}),
                    ("w2", "write_file", {"path": "new_turn_file.py", "content": "TEMP = 1\n"}),
                    ("c1", "run_command", {"command": py_cmd, "timeout": 30}),
                ]
            )
        return _sse_text_turn("Should not reach step 2")

    mock_v1_server.set_handler(_slow_cmd_handler)
    ckpt_box = {"ckpt": worktrees.capture_workspace_checkpoint(str(workdir), session_id=sid)}
    payload = ProgramPayload(
        id="sebile",
        model_tier="local",
        allowed_tools=["write_file", "run_command"],
        max_iterations=4,
    )

    res_box: dict[str, Any] = {}

    def _worker() -> None:
        res_box["res"] = run_program(
            payload,
            "Edit files and run long command",
            workdir,
            session_id=sid,
            base_url=mock_v1_server.base_url,
            scratch_dir=scratch_dir,
            checkpoint_box=ckpt_box,
        )

    worker_thread = threading.Thread(target=_worker, daemon=True)
    worker_thread.start()

    # Wait until the 30s terminal process has actually started
    wait_deadline = time.monotonic() + 5.0
    while not marker.is_file() and time.monotonic() < wait_deadline:
        time.sleep(0.02)
    assert marker.is_file(), "Expected long-running terminal command to start"
    assert target_file.read_text(encoding="utf-8") == "MUTATED_BY_TURN = True\n"
    assert (workdir / "new_turn_file.py").is_file()

    # Press Stop: must kill the 30s terminal process and roll back turn edits well under 1.5s
    t_cancel = time.monotonic()
    assert sebile_runner.cancel_program_session(sid) is True
    rb_info = sebile_runner.rollback_cancelled_session(sid)
    worker_thread.join(timeout=2.0)
    elapsed = time.monotonic() - t_cancel
    sebile_runner.cancelled_sessions.discard(sid)

    assert not worker_thread.is_alive(), "Worker thread must exit immediately when terminal process is killed"
    assert elapsed < 1.5, f"Expected instant stop (<1.5s), took {elapsed:.2f}s"
    assert res_box["res"].status == "cancelled"
    assert rb_info is not None
    assert "code.py" in rb_info["restored"]
    assert "new_turn_file.py" in rb_info["removed"]
    assert target_file.read_text(encoding="utf-8") == "ORIGINAL = True\n"
    assert not (workdir / "new_turn_file.py").exists()
    assert pre_dirty.read_text(encoding="utf-8") == "KEEP_ME = 123\n"


def test_local_pre_compaction_checkpoint_gates_to_coding_note(
    sandbox_env: dict,
    mock_v1_server,
    monkeypatch,
) -> None:
    workdir: Path = sandbox_env["workdir"]
    scratch_dir: Path = sandbox_env["scratch_dir"]
    import hashlib
    for i in range(6):
        (workdir / f"mod_{i}.py").write_text("\n".join(f"H_{i}_{j} = \x27" + hashlib.sha256(f"{i}:{j}".encode()).hexdigest() + "\x27" for j in range(140)) + "\n", encoding="utf-8")

    seen_turn_tools: list[list[str]] = []
    saw_checkpoint_prompt = False
    reads_done = 0

    def _script(req: dict[str, Any], idx: int) -> dict[str, Any]:
        nonlocal saw_checkpoint_prompt, reads_done
        tool_names = [t["function"]["name"] for t in (req.get("tools") or [])]
        seen_turn_tools.append(tool_names)
        if any("harness compaction checkpoint" in str(m.get("content") or "") for m in req.get("messages") or []):
            saw_checkpoint_prompt = True
        if idx == 0:
            return _sse_tool_turn(
                [("s_0", "start_coding", {"goal": "Read all 6 modules and record coding notes"})],
                usage={"total_tokens": 40},
            )
        if set(tool_names) == {"add_coding_note", "end_coding"}:
            return _sse_tool_turn(
                [(f"note_{idx}", "add_coding_note", {"keyphrases": "mod_0..mod_5", "content": "Checked modules before compaction."})],
                usage={"total_tokens": 50},
            )
        if reads_done < 6:
            r_idx = reads_done
            reads_done += 1
            return _sse_tool_turn(
                [(f"r_{r_idx}", "read_file", {"path": f"mod_{r_idx}.py", "start_line": 1, "end_line": 400})],
                usage={"total_tokens": 100},
            )
        if "end_coding" in tool_names:
            return _sse_tool_turn(
                [("e_0", "end_coding", {"summary": "Saved coding notes across all 6 modules."})],
                usage={"total_tokens": 40},
            )
        return _sse_text_turn("Completed all reads with coding notes saved.", usage={"total_tokens": 40})

    mock_v1_server.set_handler(_script)
    monkeypatch.setattr("sebile.runner._resolve_working_model_and_context", lambda *a, **kw: ("mock-local-model", 16384))
    payload = ProgramPayload(
        id="sebile",
        model_tier="local",
        allowed_tools=["*"],
        max_iterations=0,
    )
    res = run_program(
        payload,
        "Read all 6 modules and summarize",
        workdir,
        session_id="sess_note_checkpoint",
        base_url=mock_v1_server.base_url,
        scratch_dir=scratch_dir,
        require_coding_gate=True,
    )
    assert res.ok is True
    assert saw_checkpoint_prompt is True
    assert any(set(t) == {"add_coding_note", "end_coding"} for t in seen_turn_tools)
    assert any(tc["name"] == "add_coding_note" for tc in res.tool_calls)
    assert "read_file" in seen_turn_tools[-2]
