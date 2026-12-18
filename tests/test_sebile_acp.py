"""Integration tests for Sebile ACP v2 server, stdio/WS transports, WorktreeSandbox & Archive artifacts."""

from __future__ import annotations

import ast
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any
from unittest import mock

import pytest
import websockets

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from sebile import (  # noqa: E402
    ProgramPayload,
    RunResult,
    SebileACPServer,
    acp_server,
    artifacts,
    promote_artifact,
    read_artifact,
    worktrees,
)
from shell import paths as shell_paths  # noqa: E402
from shell.archive import archive_graph, vault_store  # noqa: E402
from shell.archive.adapters import register_all_adapters  # noqa: E402
from shell.archive.routes import invalidate_archive_cache, unregister_adapter_provider  # noqa: E402
from shell.vault import social_vault  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "base.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "baseline")
    return repo


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    art_dir = tmp_path / "artifacts"
    wt_dir = tmp_path / "worktrees"
    ckpt_dir = tmp_path / "checkpoints"
    vault_dir = tmp_path / "vault"
    progs_dir = tmp_path / "programs"
    scratch_dir = tmp_path / "scratch"
    for d in (art_dir, wt_dir, ckpt_dir, vault_dir, progs_dir, scratch_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(shell_paths, "ARTIFACTS_DIR", art_dir)
    monkeypatch.setattr(shell_paths, "WORKTREES_DIR", wt_dir)
    monkeypatch.setattr(shell_paths, "SCRATCH_DIR", scratch_dir)
    monkeypatch.setattr(worktrees, "_CHECKPOINT_ROOT", ckpt_dir)
    monkeypatch.setattr(social_vault, "DATA_DIR", vault_dir)
    monkeypatch.setenv("AUTH_USER", "")
    monkeypatch.setenv("AUTH_PASS", "")
    os.environ.pop("AUTH_USER", None)
    os.environ.pop("AUTH_PASS", None)
    social_vault.clear_cached_vault_key()
    archive_graph.clear()
    invalidate_archive_cache()
    worktrees._ACTIVE_WORKTREES.clear()
    worktrees._MERGED_WORKTREE_CHECKPOINTS.clear()

    from sanctuary.core import quest_manager
    from sanctuary.tools import journals
    from sanctuary.variables import settings as vs

    monkeypatch.setattr(vs, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(journals, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(quest_manager, "PROGRAMS_DIR", str(progs_dir))

    with mock.patch("shell.archive.adapters._default_oasis_catalog", return_value={}):
        register_all_adapters()
        yield {
            "tmp": tmp_path,
            "artifacts_dir": art_dir,
            "worktrees_dir": wt_dir,
            "vault_dir": vault_dir,
            "programs_dir": progs_dir,
            "scratch_dir": scratch_dir,
        }
    archive_graph.clear()
    unregister_adapter_provider("sebile")
    invalidate_archive_cache()


def _start_mock_v1_server() -> tuple[ThreadingHTTPServer, str, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path.rstrip("/").endswith("/models"):
                body = json.dumps({"object": "list", "data": [{"id": "mock-sebile"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            req = json.loads(raw.decode("utf-8"))
            calls.append(req)
            turn_idx = len(calls)

            if turn_idx == 1:
                tool_args = json.dumps({"path": "hello_acp.txt", "content": "hello from sebile acp\n"})
                chunk = {
                    "id": "chatcmpl-1",
                    "model": "mock-sebile",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_write_1",
                                        "type": "function",
                                        "function": {"name": "write_file", "arguments": tool_args},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 14, "total_tokens": 26},
                }
            else:
                chunk = {
                    "id": "chatcmpl-2",
                    "model": "mock-sebile",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "Created hello_acp.txt via ACP."},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
                }

            sse_payload = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(sse_payload)))
            self.end_headers()
            self.wfile.write(sse_payload)
            self.wfile.flush()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    return httpd, f"http://{host}:{port}/v1", calls


def test_acp_server_has_no_regex_import() -> None:
    src = (PACKAGES_DIR / "sebile" / "acp_server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert "re" not in imported


def test_acp_module_subprocess_stdio_handshake(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    art_dir = tmp_path / "subproc_artifacts"
    wt_dir = tmp_path / "subproc_worktrees"
    scratch_dir = tmp_path / "subproc_scratch"
    httpd, mock_v1_url, v1_calls = _start_mock_v1_server()

    env = os.environ.copy()
    env["SEBILE_ACP_SCRATCH_DIR"] = str(scratch_dir)
    env["PYTHONUTF8"] = "1"

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "packages.sebile.acp_server",
            "--cwd",
            str(repo),
            "--base-url",
            mock_v1_url,
            "--api-key",
            "test-acp-key",
            "--artifacts-dir",
            str(art_dir),
            "--worktrees-dir",
            str(wt_dir),
        ],
        cwd=str(REPO_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    frames: list[dict[str, Any]] = []
    try:
        def _send(msg: dict[str, Any]) -> None:
            raw = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
            proc.stdin.write(raw)
            proc.stdin.flush()

        def _read_until_id(target_id: int) -> dict[str, Any]:
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                assert line, f"EOF before id={target_id}; stderr={proc.stderr.read().decode('utf-8', 'replace')}"
                parsed = json.loads(line.decode("utf-8"))
                frames.append(parsed)
                if parsed.get("id") == target_id:
                    return parsed
            raise TimeoutError(f"Timed out waiting for response id={target_id}")

        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": 2,
                    "info": {"name": "zed-test", "version": "1.0.0"},
                    "capabilities": {"session": {"streaming": True}},
                },
            }
        )
        init_resp = _read_until_id(1)
        assert init_resp["result"]["protocolVersion"] == 2
        assert init_resp["result"]["info"]["name"] == "sebile"
        assert init_resp["result"]["capabilities"]["session"]["streaming"] is True

        _send({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}})
        new_resp = _read_until_id(2)
        sid = new_resp["result"]["sessionId"]
        assert sid.startswith("acp_")

        _send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": "Create hello_acp.txt using write_file."}],
                },
            }
        )
        prompt_resp = _read_until_id(3)
        assert prompt_resp["result"]["stopReason"] == "end_turn"
        assert "hello_acp.txt" in prompt_resp["result"]["diff"]
        assert (repo / "hello_acp.txt").read_text(encoding="utf-8") == "hello from sebile acp\n"
        assert len(v1_calls) == 2

        updates = [
            f["params"]["update"]
            for f in frames
            if f.get("method") == "session/update" and f.get("params", {}).get("sessionId") == sid
        ]
        tool_updates = [u for u in updates if u.get("sessionUpdate") == "tool_call"]
        chunk_updates = [u for u in updates if u.get("sessionUpdate") == "agent_message_chunk"]
        idle_updates = [u for u in updates if u.get("sessionUpdate") == "state_update" and u.get("state") == "idle"]

        assert any(u.get("title") == "write_file" and u.get("status") == "completed" for u in tool_updates)
        assert "".join(u["content"]["text"] for u in chunk_updates) == "Created hello_acp.txt via ACP."
        assert idle_updates and idle_updates[-1]["stopReason"] == "end_turn"

        proc.stdin.close()
        rc = proc.wait(timeout=10.0)
        assert rc == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)


def test_acp_stdio_content_length_framing_and_worktree_artifact_archive_roundtrip(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    art_dir = shell_paths.ARTIFACTS_DIR
    wt_dir = shell_paths.WORKTREES_DIR

    def _stub_runner(payload: ProgramPayload, task_prompt: str, workdir: Path, **kwargs: Any) -> RunResult:
        on_tc = kwargs.get("on_tool_call")
        target = Path(workdir) / "feature_acp.py"
        target.write_text("FLAG = 'from_acp_worktree'\n", encoding="utf-8")
        if callable(on_tc):
            on_tc({"id": "tc_1", "name": "write_file", "args": {"path": "feature_acp.py"}, "output": "ok", "ok": True})
        return RunResult(status="completed", summary=f"Implemented {payload.id}: {task_prompt.splitlines()[0]}", program_id=payload.id)

    server = SebileACPServer(
        default_cwd=repo,
        artifacts_dir=art_dir,
        worktrees_dir=wt_dir,
        runner_fn=_stub_runner,
    )

    def _encode_lsp(msg: dict[str, Any]) -> bytes:
        body = json.dumps(msg, separators=(",", ":")).encode("utf-8")
        return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    raw_in = io.BytesIO(
        _encode_lsp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 2}})
        + _encode_lsp({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"sessionId": "acp_wt_1", "useWorktree": True, "mergeOnClose": True}})
        + _encode_lsp({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": "acp_wt_1", "mode": "plan", "useScheduler": True, "prompt": "/plan\n1. Create feature module [verify:none]"}})
    )
    raw_out = io.BytesIO()
    asyncio.run(acp_server.serve_stdio(server, stdin=raw_in, stdout=raw_out))

    # Worktree was edited & merged cleanly on EOF server.aclose(), and pruned from WORKTREES_DIR.
    assert (repo / "feature_acp.py").read_text(encoding="utf-8") == "FLAG = 'from_acp_worktree'\n"
    assert not (wt_dir / "acp_wt_1__step_1").exists()

    # Decode LSP Content-Length frames written to stdout.
    out_buf = raw_out.getvalue()
    pos = 0
    lsp_frames: list[dict[str, Any]] = []
    while pos < len(out_buf):
        sep = out_buf.find(b"\r\n\r\n", pos)
        assert sep != -1
        hdr = out_buf[pos:sep].decode("ascii")
        assert hdr.startswith("Content-Length:")
        clen = int(hdr.split(":", 1)[1].strip())
        body_start = sep + 4
        lsp_frames.append(json.loads(out_buf[body_start : body_start + clen].decode("utf-8")))
        pos = body_start + clen

    plan_updates = [
        f["params"]["update"]
        for f in lsp_frames
        if f.get("method") == "session/update" and f["params"]["update"].get("sessionUpdate") == "plan"
    ]
    assert len(plan_updates) >= 2
    assert any(entry["status"] == "completed" for entry in plan_updates[-1]["entries"])

    # Artifact Markdown + Universal Archive projection + checkbox/comment round-trip + promotion.
    plan_file = art_dir / "acp_wt_1" / "plan.md"
    task_file = art_dir / "acp_wt_1" / "task.md"
    wt_file = art_dir / "acp_wt_1" / "walkthrough.md"
    assert plan_file.is_file() and task_file.is_file() and wt_file.is_file()
    assert f"[[{artifacts.artifact_entry_id('acp_wt_1', 'plan')}]]" in wt_file.read_text(encoding="utf-8")

    archive_task = artifacts.get_archive_artifact(artifacts.artifact_entry_id("acp_wt_1", "task"), artifacts_dir=art_dir)
    assert archive_task is not None
    assert archive_task["kind"] == "artifact"

    edited_entry = dict(archive_task)
    edited_entry["blocks"] = list(archive_task["blocks"]) + [
        {"id": "usr_note_1", "kind": "callout", "text": "Keep this flag"},
    ]
    artifacts.write_archive_artifact_edit(edited_entry, artifacts_dir=art_dir)
    parsed_fb = artifacts.parse_artifact_feedback(read_artifact("acp_wt_1", "task", artifacts_dir=art_dir))
    assert "Keep this flag" in parsed_fb["user_comments"]

    promoted = promote_artifact("acp_wt_1", "walkthrough", remove_working=True, artifacts_dir=art_dir)
    assert promoted["id"] == "archive:promoted:acp_wt_1:walkthrough"
    assert not wt_file.exists()


def test_acp_websocket_transport_and_session_cancel(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    started = threading.Event()

    def _cancellable_runner(payload: ProgramPayload, task_prompt: str, workdir: Path, **kwargs: Any) -> RunResult:
        cancel_ev = kwargs["cancel_event"]
        started.set()
        cancel_ev.wait(timeout=5.0)
        return RunResult(
            status="cancelled" if cancel_ev.is_set() else "completed",
            summary="Cancelled cleanly.",
            program_id=payload.id,
        )

    server = SebileACPServer(
        default_cwd=repo,
        artifacts_dir=shell_paths.ARTIFACTS_DIR,
        worktrees_dir=shell_paths.WORKTREES_DIR,
        runner_fn=_cancellable_runner,
    )

    async def _exercise_ws() -> list[dict[str, Any]]:
        ready_q: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
        stop_ev = asyncio.Event()
        srv_task = asyncio.create_task(
            acp_server.serve_websocket(
                server,
                host="127.0.0.1",
                port=0,
                ready_queue=ready_q,
                stop_event=stop_ev,
            )
        )
        host, port = await asyncio.wait_for(ready_q.get(), timeout=5.0)
        received: list[dict[str, Any]] = []

        try:
            async with websockets.connect(f"ws://{host}:{port}") as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 2}}))
                init_frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert init_frame["result"]["protocolVersion"] == 2

                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}}))
                new_frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                sid = new_frame["result"]["sessionId"]

                await ws.send(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "session/prompt",
                            "params": {"sessionId": sid, "prompt": "Long running task", "async": True},
                        }
                    )
                )

                # Wait for async ack (running notification may precede or follow ack)
                deadline = time.monotonic() + 5.0
                got_ack = False
                while time.monotonic() < deadline and not got_ack:
                    pkt = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                    received.append(pkt)
                    if pkt.get("id") == 3:
                        got_ack = True
                        assert pkt["result"] == {"accepted": True, "sessionId": sid}

                assert await asyncio.to_thread(started.wait, 5.0)
                await ws.send(json.dumps({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}}))

                while time.monotonic() < deadline:
                    pkt = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                    received.append(pkt)
                    upd = pkt.get("params", {}).get("update", {})
                    if pkt.get("method") == "session/update" and upd.get("sessionUpdate") == "state_update" and upd.get("state") == "idle":
                        break
        finally:
            stop_ev.set()
            await asyncio.wait_for(srv_task, timeout=5.0)
        return received

    frames = asyncio.run(_exercise_ws())
    idle_states = [
        f["params"]["update"]
        for f in frames
        if f.get("method") == "session/update"
        and f.get("params", {}).get("update", {}).get("sessionUpdate") == "state_update"
        and f.get("params", {}).get("update", {}).get("state") == "idle"
    ]
    assert idle_states and idle_states[-1]["stopReason"] == "cancelled"


def test_acp_worktree_session_isolates_edits_until_close(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt_dir = shell_paths.WORKTREES_DIR

    def _edit_inside_workdir(payload: ProgramPayload, task_prompt: str, workdir: Path, **kwargs: Any) -> RunResult:
        (Path(workdir) / "isolated.txt").write_text("isolated worktree content\n", encoding="utf-8")
        return RunResult(status="completed", summary="Edited inside worktree.", program_id=payload.id)

    server = SebileACPServer(
        default_cwd=repo,
        artifacts_dir=shell_paths.ARTIFACTS_DIR,
        worktrees_dir=wt_dir,
        runner_fn=_edit_inside_workdir,
    )

    async def _run() -> dict[str, Any]:
        notes: list[dict[str, Any]] = []

        async def _send(msg: dict[str, Any]) -> None:
            notes.append(msg)

        await server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 2}}, _send)
        new_res = await server.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"sessionId": "acp_iso_1", "useWorktree": True}},
            _send,
        )
        wt_cwd = Path(new_res["result"]["cwd"])
        assert wt_cwd.parent == wt_dir.resolve()
        prompt_res = await server.handle_message(
            {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": "acp_iso_1", "prompt": "Write isolated.txt"}},
            _send,
        )
        assert prompt_res["result"]["stopReason"] == "end_turn"
        assert "isolated.txt" in prompt_res["result"]["diff"]
        # Main repo remains clean before merge/close!
        assert not (repo / "isolated.txt").exists()
        assert (wt_cwd / "isolated.txt").is_file()

        close_res = await server.handle_message(
            {"jsonrpc": "2.0", "id": 4, "method": "session/close", "params": {"sessionId": "acp_iso_1", "merge": True}},
            _send,
        )
        return {"wt_cwd": wt_cwd, "close": close_res}

    out = asyncio.run(_run())
    assert out["close"]["result"]["closed"] is True
    assert out["close"]["result"]["merge"]["merged"] is True
    assert (repo / "isolated.txt").read_text(encoding="utf-8") == "isolated worktree content\n"
    assert not out["wt_cwd"].exists()


def test_acp_rejects_non_loopback_ws_by_default(tmp_path: Path) -> None:
    server = SebileACPServer(default_cwd=tmp_path)
    with pytest.raises(ValueError, match="loopback"):
        asyncio.run(acp_server.serve_websocket(server, host="0.0.0.0", port=0))
