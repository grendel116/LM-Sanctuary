"""JSON-RPC 2.0 Agent Client Protocol v2 (ACP v2) server for Sebile (stdio & loopback WebSocket, zero regex)."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from contextlib import redirect_stdout
from dataclasses import dataclass, field
import inspect
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any
import uuid

_PACKAGES_DIR = str(Path(__file__).resolve().parents[1])
if _PACKAGES_DIR not in sys.path:
    sys.path.insert(0, _PACKAGES_DIR)

from sebile.artifacts import (
    _resolve_artifacts_dir,
    artifact_entry_id,
    parse_artifact_feedback,
    read_artifact,
    validate_artifact_session_id,
    write_artifact,
)
from sebile.scheduler import SebileScheduler, decompose_plan_to_subtasks
from sebile.types import ProgramPayload, RunResult
from sebile.worktrees import WorktreeSandbox
from shell import paths as _shell_paths

_shell_paths.ensure_packages_path()

ACP_PROTOCOL_VERSION = 2
SERVER_NAME = "sebile"
SERVER_TITLE = "Sebile"
SERVER_VERSION = "2.0.0"

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603
JSONRPC_SESSION_BUSY = -32000
JSONRPC_SESSION_NOT_FOUND = -32002

_VALID_MODES = frozenset({"code", "plan"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _JSONRPCError(Exception):
    """Structured JSON-RPC 2.0 error mapped to an error response frame."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


@dataclass(slots=True)
class _ACPSession:
    """In-memory state for an active ACP client session."""

    session_id: str
    repo_dir: Path
    active_workdir: Path
    payload: ProgramPayload
    mode: str = "code"
    use_worktree: bool = False
    merge_on_close: bool = False
    sandbox: WorktreeSandbox | None = None
    state: str = "idle"
    cancel_event: threading.Event | None = None
    active_task: asyncio.Task[Any] | None = None
    history: list[dict[str, str]] = field(default_factory=list)
    last_diff: str = ""
    touched_paths: list[str] = field(default_factory=list)


def _jsonrpc_error_frame(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _jsonrpc_result_frame(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_notification(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def _negotiate_protocol_version(raw_version: Any) -> int:
    if raw_version is None:
        return ACP_PROTOCOL_VERSION
    if isinstance(raw_version, bool):
        raise _JSONRPCError(JSONRPC_INVALID_PARAMS, "protocolVersion must be an integer")
    if isinstance(raw_version, int):
        return 1 if raw_version <= 1 else ACP_PROTOCOL_VERSION
    if isinstance(raw_version, str):
        stripped = raw_version.strip()
        if stripped.startswith("v"):
            stripped = stripped[1:]
        major = stripped.split(".", 1)[0]
        if major.isdigit():
            return 1 if int(major) <= 1 else ACP_PROTOCOL_VERSION
    raise _JSONRPCError(JSONRPC_INVALID_PARAMS, f"Unsupported protocolVersion: {raw_version!r}")


def _resolve_program_payload(program_id: str) -> ProgramPayload:
    clean_id = str(program_id or "sebile").strip() or "sebile"
    try:
        from sanctuary.core import program_config

        payload = program_config.load_program(clean_id)
    except Exception:
        payload = ProgramPayload(id=clean_id, allowed_tools=["*"])
    if not payload.allowed_tools:
        payload = ProgramPayload(
            id=payload.id,
            name=payload.name,
            description=payload.description,
            persona_prompt=payload.persona_prompt,
            model_tier=payload.model_tier,
            allowed_tools=["*"],
            skills=payload.skills,
            max_iterations=payload.max_iterations,
            token_budget=payload.token_budget,
            requires_worktree=payload.requires_worktree,
        )
    return payload


def _extract_prompt_inputs(params: dict[str, Any]) -> tuple[str, str | None]:
    raw_prompt = params.get("prompt")
    if raw_prompt is None:
        raw_prompt = params.get("content", params.get("text"))

    if isinstance(raw_prompt, str):
        text = raw_prompt.strip()
        if not text:
            raise _JSONRPCError(JSONRPC_INVALID_PARAMS, "prompt must be non-empty")
        raw_img = params.get("imageDataUrl") or params.get("image_data_url")
        return text, str(raw_img).strip() if raw_img else None

    if not isinstance(raw_prompt, list):
        raise _JSONRPCError(JSONRPC_INVALID_PARAMS, "prompt must be a string or list of ACP content blocks")

    text_parts: list[str] = []
    image_data_url: str | None = None
    for block in raw_prompt:
        if isinstance(block, str):
            if block.strip():
                text_parts.append(block.strip())
            continue
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "text").strip().lower()
        if btype == "text":
            val = str(block.get("text") or "").strip()
            if val:
                text_parts.append(val)
        elif btype == "resource":
            res = block.get("resource") if isinstance(block.get("resource"), dict) else block
            uri = str(res.get("uri") or "").strip()
            body = str(res.get("text") or "").strip()
            if body:
                label = f"[{uri}]\n" if uri else ""
                text_parts.append(f"{label}{body}")
            elif uri:
                text_parts.append(f"[Resource: {uri}]")
        elif btype == "resource_link":
            uri = str(block.get("uri") or block.get("name") or "").strip()
            if uri:
                text_parts.append(f"[Resource: {uri}]")
        elif btype == "image" and image_data_url is None:
            mime = str(block.get("mimeType") or "image/png").strip() or "image/png"
            data = str(block.get("data") or "").strip()
            url = str(block.get("uri") or block.get("url") or "").strip()
            if data:
                image_data_url = data if data.startswith("data:") else f"data:{mime};base64,{data}"
            elif url:
                image_data_url = url

    joined = "\n\n".join(p for p in text_parts if p).strip()
    if not joined:
        raise _JSONRPCError(JSONRPC_INVALID_PARAMS, "prompt content contains no text")
    return joined, image_data_url


def _chunk_text(text: str, size: int = 240) -> list[str]:
    if not text:
        return []
    return [text[i : i + size] for i in range(0, len(text), size)]


def _map_run_status_to_stop_reason(status: str, *, cancelled: bool) -> str:
    if cancelled or status == "cancelled":
        return "cancelled"
    if status in ("max_iterations", "token_budget"):
        return "max_turn_requests"
    if status == "completed":
        return "end_turn"
    return "error"


def _map_step_status_to_acp(status: str) -> str:
    clean = str(status or "pending").strip().lower()
    if clean in ("done", "merged", "completed"):
        return "completed"
    if clean in ("in_progress", "running"):
        return "in_progress"
    if clean in ("failed", "error"):
        return "failed"
    return "pending"


class SebileACPServer:
    """Async JSON-RPC 2.0 Agent Client Protocol v2 server backed by Sebile runner, worktrees, and Archive artifacts."""

    def __init__(
        self,
        *,
        default_cwd: str | os.PathLike[str] | None = None,
        default_program: str = "sebile",
        artifacts_dir: str | os.PathLike[str] | None = None,
        worktrees_dir: str | os.PathLike[str] | None = None,
        scratch_dir: str | os.PathLike[str] | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        runner_fn: Callable[..., RunResult] | None = None,
        scheduler_cls: type[SebileScheduler] = SebileScheduler,
        chunk_size: int = 240,
    ) -> None:
        raw_cwd = default_cwd if default_cwd is not None else _shell_paths.ROOT_DIR
        self.default_cwd = Path(raw_cwd).expanduser().resolve()
        self.default_program = str(default_program or "sebile").strip() or "sebile"

        env_art = os.getenv("SEBILE_ACP_ARTIFACTS_DIR", "").strip()
        env_wt = os.getenv("SEBILE_ACP_WORKTREES_DIR", "").strip()
        env_scratch = os.getenv("SEBILE_ACP_SCRATCH_DIR", "").strip()
        env_base_url = os.getenv("SEBILE_ACP_BASE_URL", "").strip()
        env_api_key = os.getenv("SEBILE_ACP_API_KEY", "").strip()

        eff_art = artifacts_dir if artifacts_dir is not None else (env_art or None)
        eff_wt = worktrees_dir if worktrees_dir is not None else (env_wt or None)
        eff_scratch = scratch_dir if scratch_dir is not None else (env_scratch or None)

        self.artifacts_dir = Path(eff_art).expanduser().resolve() if eff_art is not None else None
        self.worktrees_dir = Path(eff_wt).expanduser().resolve() if eff_wt is not None else None
        self.scratch_dir = Path(eff_scratch).expanduser().resolve() if eff_scratch is not None else None
        self.base_url = base_url if base_url is not None else (env_base_url or None)
        self.api_key = api_key if api_key is not None else (env_api_key or None)
        self._runner_fn = runner_fn
        self._scheduler_cls = scheduler_cls
        self.chunk_size = max(16, int(chunk_size or 240))

        self.initialized = False
        self.negotiated_version = ACP_PROTOCOL_VERSION
        self.client_info: dict[str, Any] = {}
        self.client_capabilities: dict[str, Any] = {}
        self._sessions: dict[str, _ACPSession] = {}

    def _effective_artifacts_dir(self) -> Path:
        return _resolve_artifacts_dir(self.artifacts_dir).expanduser().resolve()

    def _resolve_runner_callable(self) -> Callable[..., RunResult]:
        if self._runner_fn is not None:
            return self._runner_fn
        from sebile import runner as sebile_runner

        return sebile_runner.run_program

    def _invoke_runner(self, payload: ProgramPayload, task_prompt: str, workdir: Path, **kwargs: Any) -> RunResult:
        fn = self._resolve_runner_callable()
        try:
            sig = inspect.signature(fn)
            accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if not accepts_var_kw:
                kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        except (TypeError, ValueError):
            pass
        return fn(payload, task_prompt, workdir, **kwargs)

    @staticmethod
    def _session_modes_payload(current_mode: str) -> dict[str, Any]:
        return {
            "currentModeId": current_mode,
            "availableModes": [
                {"id": "code", "name": "Code", "description": "Direct coding/editing execution loop"},
                {"id": "plan", "name": "Plan", "description": "Decompose goals into task.md & parallel WorktreeSandbox workers"},
            ],
        }

    def _session_descriptor(self, session: _ACPSession) -> dict[str, Any]:
        return {
            "sessionId": session.session_id,
            "cwd": str(session.active_workdir),
            "repoDir": str(session.repo_dir),
            "programId": session.payload.id,
            "useWorktree": session.use_worktree,
            "state": session.state,
            "modes": self._session_modes_payload(session.mode),
        }

    def _require_session(self, params: dict[str, Any]) -> _ACPSession:
        sid = str(params.get("sessionId") or "").strip()
        if not sid or sid not in self._sessions:
            raise _JSONRPCError(JSONRPC_SESSION_NOT_FOUND, f"Session not found: {sid!r}")
        return self._sessions[sid]

    async def handle_raw(
        self,
        raw_payload: str | bytes,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Decode raw JSON-RPC 2.0 text/bytes and dispatch a single request or batch."""
        text = raw_payload.decode("utf-8", errors="replace") if isinstance(raw_payload, (bytes, bytearray)) else str(raw_payload)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            return _jsonrpc_error_frame(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc.msg}")

        if isinstance(parsed, list):
            if not parsed:
                return _jsonrpc_error_frame(None, JSONRPC_INVALID_REQUEST, "Empty JSON-RPC batch")
            responses: list[dict[str, Any]] = []
            for item in parsed:
                resp = await self.handle_message(item, send_fn)
                if resp is not None:
                    responses.append(resp)
            return responses or None

        return await self.handle_message(parsed, send_fn)

    async def handle_message(
        self,
        msg: Any,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any] | None:
        """Validate and dispatch one decoded JSON-RPC 2.0 message."""
        if not isinstance(msg, dict):
            return _jsonrpc_error_frame(None, JSONRPC_INVALID_REQUEST, "Invalid Request: expected JSON object")

        has_id = "id" in msg
        req_id = msg.get("id")
        if msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str) or not msg["method"].strip():
            return _jsonrpc_error_frame(req_id if has_id else None, JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC 2.0 Request")

        method = msg["method"].strip()
        params = msg.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if has_id:
                return _jsonrpc_error_frame(req_id, JSONRPC_INVALID_PARAMS, "params must be a JSON object")
            return None

        try:
            result = await self._dispatch_method(method, params, send_fn)
        except _JSONRPCError as exc:
            if has_id:
                return _jsonrpc_error_frame(req_id, exc.code, exc.message, exc.data)
            return None
        except Exception as exc:
            if has_id:
                return _jsonrpc_error_frame(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")
            return None

        if not has_id:
            return None
        return _jsonrpc_result_frame(req_id, result)

    async def _dispatch_method(
        self,
        method: str,
        params: dict[str, Any],
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> Any:
        if method == "initialize":
            return self._handle_initialize(params)
        if method == "session/new":
            return await self._handle_session_new(params)
        if method == "session/list":
            return {"sessions": [self._session_descriptor(s) for s in self._sessions.values()]}
        if method in ("session/resume", "session/load"):
            return self._handle_session_resume(params)
        if method == "session/set_mode":
            return await self._handle_session_set_mode(params, send_fn)
        if method == "session/prompt":
            return await self._handle_session_prompt(params, send_fn)
        if method == "session/cancel":
            return await self._handle_session_cancel(params)
        if method == "session/worktree_merge":
            return await self._handle_session_worktree_merge(params)
        if method == "session/close":
            return await self._handle_session_close(params)
        if method in ("shutdown", "exit"):
            await self.aclose()
            return {"closed": True}
        raise _JSONRPCError(JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")

    def _handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        negotiated = _negotiate_protocol_version(params.get("protocolVersion"))
        self.negotiated_version = negotiated
        raw_info = params.get("info") if isinstance(params.get("info"), dict) else params.get("clientInfo")
        raw_caps = params.get("capabilities") if isinstance(params.get("capabilities"), dict) else params.get("clientCapabilities")
        self.client_info = dict(raw_info) if isinstance(raw_info, dict) else {}
        self.client_capabilities = dict(raw_caps) if isinstance(raw_caps, dict) else {}
        self.initialized = True
        info = {"name": SERVER_NAME, "title": SERVER_TITLE, "version": SERVER_VERSION}
        return {
            "protocolVersion": negotiated,
            "info": info,
            "agentInfo": info,
            "capabilities": {
                "loadSession": True,
                "session": {
                    "streaming": True,
                    "worktrees": True,
                    "artifacts": True,
                    "modes": ["code", "plan"],
                },
                "promptCapabilities": {
                    "image": True,
                    "embeddedContext": True,
                },
            },
        }

    async def _handle_session_new(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_sid = params.get("sessionId")
        if raw_sid is not None:
            try:
                sid = validate_artifact_session_id(str(raw_sid))
            except ValueError as exc:
                raise _JSONRPCError(JSONRPC_INVALID_PARAMS, str(exc)) from exc
            if sid in self._sessions:
                raise _JSONRPCError(JSONRPC_INVALID_PARAMS, f"Session already exists: {sid!r}")
        else:
            sid = f"acp_{uuid.uuid4().hex[:12]}"

        raw_cwd = params.get("cwd")
        cwd_path = Path(raw_cwd).expanduser().resolve() if raw_cwd else self.default_cwd
        if not cwd_path.is_dir():
            raise _JSONRPCError(JSONRPC_INVALID_PARAMS, f"cwd directory does not exist: {cwd_path}")

        program_id = str(params.get("programId") or params.get("program") or self.default_program).strip() or self.default_program
        payload = _resolve_program_payload(program_id)

        mode = str(params.get("mode") or "code").strip().lower() or "code"
        if mode not in _VALID_MODES:
            raise _JSONRPCError(JSONRPC_INVALID_PARAMS, f"Unsupported mode {mode!r}; expected one of {sorted(_VALID_MODES)}")

        use_worktree = bool(params.get("useWorktree", payload.requires_worktree))
        merge_on_close = bool(params.get("mergeOnClose", False))

        sandbox: WorktreeSandbox | None = None
        active_workdir = cwd_path
        if use_worktree:
            sandbox = WorktreeSandbox(
                f"acp_{sid}",
                repo_dir=cwd_path,
                worktrees_dir=self.worktrees_dir,
                session_id=sid,
                merge_on_verify=True,
                merge_on_close=merge_on_close,
            )
            await sandbox.__aenter__()
            active_workdir = sandbox.path

        session = _ACPSession(
            session_id=sid,
            repo_dir=cwd_path,
            active_workdir=active_workdir,
            payload=payload,
            mode=mode,
            use_worktree=use_worktree,
            merge_on_close=merge_on_close,
            sandbox=sandbox,
        )
        self._sessions[sid] = session
        return self._session_descriptor(session)

    def _handle_session_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "").strip()
        if not sid:
            raise _JSONRPCError(JSONRPC_INVALID_PARAMS, "sessionId is required")
        existing = self._sessions.get(sid)
        if existing is not None:
            desc = self._session_descriptor(existing)
            desc["history"] = list(existing.history)
            return desc

        raw_cwd = params.get("cwd")
        cwd_path = Path(raw_cwd).expanduser().resolve() if raw_cwd else self.default_cwd
        art_dir = self._effective_artifacts_dir()
        has_artifacts = any(bool(read_artifact(sid, t, artifacts_dir=art_dir)) for t in ("plan", "task", "walkthrough"))
        if not has_artifacts:
            raise _JSONRPCError(JSONRPC_SESSION_NOT_FOUND, f"Session not found: {sid!r}")

        payload = _resolve_program_payload(str(params.get("programId") or self.default_program))
        session = _ACPSession(
            session_id=sid,
            repo_dir=cwd_path,
            active_workdir=cwd_path,
            payload=payload,
            mode="plan" if read_artifact(sid, "task", artifacts_dir=art_dir) else "code",
        )
        self._sessions[sid] = session
        desc = self._session_descriptor(session)
        desc["history"] = []
        return desc

    async def _handle_session_set_mode(
        self,
        params: dict[str, Any],
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        session = self._require_session(params)
        mode = str(params.get("modeId") or params.get("mode") or "").strip().lower()
        if mode not in _VALID_MODES:
            raise _JSONRPCError(JSONRPC_INVALID_PARAMS, f"Unsupported modeId: {mode!r}")
        session.mode = mode
        await send_fn(
            _jsonrpc_notification(
                "session/update",
                {
                    "sessionId": session.session_id,
                    "update": {"sessionUpdate": "current_mode_update", "currentModeId": mode},
                },
            )
        )
        return {"sessionId": session.session_id, "currentModeId": mode}

    async def _handle_session_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._require_session(params)
        if session.cancel_event is not None:
            session.cancel_event.set()
        try:
            from sebile.runner import cancel_program_session

            cancel_program_session(session.session_id)
        except Exception:
            pass
        return {"cancelled": True, "sessionId": session.session_id}

    async def _handle_session_worktree_merge(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._require_session(params)
        if session.sandbox is None:
            raise _JSONRPCError(JSONRPC_INVALID_PARAMS, f"Session {session.session_id!r} does not use a WorktreeSandbox")
        return await session.sandbox.merge()

    async def _handle_session_close(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._require_session(params)
        return await self._close_session(session, merge_override=params.get("merge"))

    async def _close_session(self, session: _ACPSession, *, merge_override: Any = None) -> dict[str, Any]:
        if session.cancel_event is not None:
            session.cancel_event.set()
        if session.active_task is not None and not session.active_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(session.active_task), timeout=2.0)
            except Exception:
                session.active_task.cancel()
        merged_info: dict[str, Any] | None = None
        if session.sandbox is not None:
            if merge_override is True:
                session.sandbox.merge_on_close = True
            elif merge_override is False:
                session.sandbox.merge_on_close = False
                session.sandbox.merge_on_verify = False
            await session.sandbox.__aexit__(None, None, None)
            merged_info = getattr(session.sandbox, "_merge_result", None)
        self._sessions.pop(session.session_id, None)
        return {"closed": True, "sessionId": session.session_id, "merge": merged_info}

    async def _handle_session_prompt(
        self,
        params: dict[str, Any],
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        session = self._require_session(params)
        if session.active_task is not None and not session.active_task.done():
            raise _JSONRPCError(JSONRPC_SESSION_BUSY, f"Session {session.session_id!r} already has an active turn")

        prompt_text, image_data_url = _extract_prompt_inputs(params)
        use_async = bool(params.get("async", False))
        write_artifacts = bool(params.get("writeArtifacts", False))
        promote_on_complete = bool(params.get("promoteOnComplete", False))
        use_scheduler = bool(
            params.get("useScheduler", False)
            or session.mode == "plan"
            or prompt_text.startswith("/plan ")
        )

        cancel_ev = threading.Event()
        session.cancel_event = cancel_ev
        session.state = "running"

        turn_task = asyncio.create_task(
            self._run_prompt_turn(
                session=session,
                prompt_text=prompt_text,
                image_data_url=image_data_url,
                cancel_ev=cancel_ev,
                use_scheduler=use_scheduler,
                write_artifacts=write_artifacts,
                promote_on_complete=promote_on_complete,
                send_fn=send_fn,
            )
        )
        session.active_task = turn_task

        if use_async:
            return {"accepted": True, "sessionId": session.session_id}

        return await turn_task

    async def _run_prompt_turn(
        self,
        *,
        session: _ACPSession,
        prompt_text: str,
        image_data_url: str | None,
        cancel_ev: threading.Event,
        use_scheduler: bool,
        write_artifacts: bool,
        promote_on_complete: bool,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        sid = session.session_id
        loop = asyncio.get_running_loop()
        update_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def _emit(update: dict[str, Any]) -> None:
            await send_fn(
                _jsonrpc_notification(
                    "session/update",
                    {"sessionId": sid, "update": update},
                )
            )

        async def _pump_queued_updates() -> None:
            while True:
                item = await update_queue.get()
                try:
                    if item.get("__stop__"):
                        break
                    await _emit(item)
                finally:
                    update_queue.task_done()

        def _enqueue_tool_call(entry: dict[str, Any]) -> None:
            update = {
                "sessionUpdate": "tool_call",
                "toolCallId": str(entry.get("id") or f"tc_{uuid.uuid4().hex[:8]}"),
                "title": str(entry.get("name") or "tool"),
                "status": "completed" if entry.get("ok", True) else "failed",
                "rawInput": entry.get("args") or {},
                "content": [{"type": "text", "text": str(entry.get("output") or "")}],
            }
            loop.call_soon_threadsafe(update_queue.put_nowait, update)

        pump_task = asyncio.create_task(_pump_queued_updates())
        summary = ""
        diff_text = ""
        stop_reason = "error"

        try:
            await _emit({"sessionUpdate": "state_update", "state": "running"})

            if use_scheduler:
                goal_text = prompt_text[6:].strip() if prompt_text.startswith("/plan ") else prompt_text
                specs = decompose_plan_to_subtasks(goal_text, default_program=session.payload.id)
                await _emit(
                    {
                        "sessionUpdate": "plan",
                        "entries": [
                            {"id": sp.id, "content": sp.title, "status": _map_step_status_to_acp(sp.status)}
                            for sp in specs
                        ],
                    }
                )
                scheduler = self._scheduler_cls(
                    repo_dir=session.repo_dir,
                    artifacts_dir=self.artifacts_dir,
                    worktrees_dir=self.worktrees_dir,
                    runner_fn=lambda pl, tp, wp, **kw: self._invoke_runner(
                        pl,
                        tp,
                        wp,
                        cancel_event=cancel_ev,
                        on_tool_call=_enqueue_tool_call,
                        base_url=self.base_url,
                        api_key=self.api_key,
                        scratch_dir=self.scratch_dir,
                        **kw,
                    ),
                )
                sched_res = await scheduler.execute_plan(
                    sid,
                    prompt_text,
                    subtasks=specs,
                    default_program=session.payload.id,
                    promote_on_complete=promote_on_complete,
                )
                await _emit(
                    {
                        "sessionUpdate": "plan",
                        "entries": [
                            {"id": oc.id, "content": oc.title, "status": _map_step_status_to_acp(oc.status)}
                            for oc in sched_res.subtasks
                        ],
                    }
                )
                summary = sched_res.walkthrough_path.read_text(encoding="utf-8") if sched_res.walkthrough_path.is_file() else ""
                diff_text = "\n".join(oc.diff for oc in sched_res.subtasks if oc.diff).strip()
                stop_reason = "cancelled" if cancel_ev.is_set() else ("end_turn" if sched_res.ok else "error")
            else:
                art_dir = self._effective_artifacts_dir()
                raw_feedback_src = read_artifact(sid, "task", artifacts_dir=art_dir) or read_artifact(
                    sid, "plan", artifacts_dir=art_dir
                )
                feedback = parse_artifact_feedback(raw_feedback_src) if raw_feedback_src.strip() else {}
                compiled_task = self._build_turn_prompt(session, prompt_text, feedback)

                run_res = await asyncio.to_thread(
                    self._invoke_runner,
                    session.payload,
                    compiled_task,
                    session.active_workdir,
                    session_id=sid,
                    cancel_event=cancel_ev,
                    on_tool_call=_enqueue_tool_call,
                    base_url=self.base_url,
                    api_key=self.api_key,
                    scratch_dir=self.scratch_dir,
                    image_data_url=image_data_url,
                )
                summary = str(run_res.summary or run_res.error or "").strip()
                if session.sandbox is not None:
                    diff_text = await session.sandbox.extract_diff()
                else:
                    diff_text = str(run_res.diff or "")
                stop_reason = _map_run_status_to_stop_reason(run_res.status, cancelled=cancel_ev.is_set())

                if write_artifacts or session.use_worktree:
                    plan_ref = artifact_entry_id(sid, "plan")
                    wt_body = f"# Walkthrough: {prompt_text[:100]}\n\nLinked artifacts: [[{plan_ref}]]\n\n{summary}\n"
                    write_artifact(sid, "walkthrough", wt_body, artifacts_dir=art_dir, preserve_user_edits=False)

        except Exception as exc:
            summary = f"Error: {exc}"
            stop_reason = "cancelled" if cancel_ev.is_set() else "error"
        finally:
            await update_queue.put({"__stop__": True})
            await pump_task

        if summary:
            msg_id = f"msg_{uuid.uuid4().hex[:10]}"
            for chunk in _chunk_text(summary, self.chunk_size):
                await _emit(
                    {
                        "sessionUpdate": "agent_message_chunk",
                        "messageId": msg_id,
                        "content": {"type": "text", "text": chunk},
                    }
                )

        session.history.append({"role": "user", "text": prompt_text})
        if summary:
            session.history.append({"role": "assistant", "text": summary})
        session.history = session.history[-20:]
        session.last_diff = diff_text
        session.state = "idle"
        session.active_task = None

        await _emit({"sessionUpdate": "state_update", "state": "idle", "stopReason": stop_reason})
        return {
            "accepted": True,
            "sessionId": sid,
            "stopReason": stop_reason,
            "diff": diff_text,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": summary}],
            },
        }

    @staticmethod
    def _build_turn_prompt(session: _ACPSession, prompt_text: str, feedback: dict[str, Any]) -> str:
        sections: list[str] = []
        if session.history:
            hist_lines = [f"{m['role']}: {m['text'][:800]}" for m in session.history[-6:]]
            sections.append("# RECENT CONTEXT\n" + "\n".join(hist_lines))
        comments = feedback.get("user_comments") or []
        if comments:
            sections.append("# USER COMMENTS\n" + "\n".join(f"- {c}" for c in comments))
        if not sections:
            return prompt_text
        sections.append(f"# CURRENT TASK\n{prompt_text}")
        return "\n\n".join(sections)

    async def aclose(self) -> None:
        """Cancel active tasks and close/prune any open session worktrees."""
        for session in list(self._sessions.values()):
            await self._close_session(session)


def _read_stdio_frame(raw_in: Any) -> tuple[bytes, str] | None:
    """Read one NDJSON line or `Content-Length:` framed JSON-RPC message synchronously."""
    while True:
        line = raw_in.readline()
        if not line:
            return None
        if isinstance(line, str):
            line_bytes = line.encode("utf-8")
        else:
            line_bytes = bytes(line)
        stripped = line_bytes.strip()
        if not stripped:
            continue

        low = stripped.lower()
        if low.startswith(b"content-length:"):
            try:
                content_len = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                content_len = -1
            while True:
                hdr = raw_in.readline()
                if not hdr:
                    return None
                hdr_bytes = hdr.encode("utf-8") if isinstance(hdr, str) else bytes(hdr)
                if not hdr_bytes.strip():
                    break
                hlow = hdr_bytes.strip().lower()
                if hlow.startswith(b"content-length:") and content_len < 0:
                    try:
                        content_len = int(hdr_bytes.split(b":", 1)[1].strip())
                    except ValueError:
                        content_len = -1
            if content_len <= 0:
                continue
            buf = bytearray()
            while len(buf) < content_len:
                chunk = raw_in.read(content_len - len(buf))
                if not chunk:
                    break
                buf.extend(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
            if not buf:
                return None
            return bytes(buf), "lsp"

        return stripped, "ndjson"


def _write_stdio_frame(raw_out: Any, payload: Any, mode: str) -> None:
    """Serialize JSON-RPC frame onto `raw_out` using either NDJSON or `Content-Length` framing."""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if mode == "lsp":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        frame = header + encoded
    else:
        frame = encoded + b"\n"

    if hasattr(raw_out, "write"):
        try:
            raw_out.write(frame)
        except TypeError:
            raw_out.write(frame.decode("utf-8"))
        if hasattr(raw_out, "flush"):
            raw_out.flush()


_CONCURRENT_METHODS = frozenset({"session/prompt"})


def _is_concurrent_method(raw_payload: str | bytes) -> bool:
    """Return True when a JSON-RPC frame invokes a long-running method (`session/prompt`)."""
    try:
        text = raw_payload.decode("utf-8", errors="replace") if isinstance(raw_payload, (bytes, bytearray)) else str(raw_payload)
        parsed = json.loads(text)
    except Exception:
        return False
    if isinstance(parsed, dict):
        return str(parsed.get("method") or "").strip() in _CONCURRENT_METHODS
    if isinstance(parsed, list):
        return any(isinstance(item, dict) and str(item.get("method") or "").strip() in _CONCURRENT_METHODS for item in parsed)
    return False


def _open_isolated_stdin() -> tuple[Any, Callable[[], None]]:
    """Duplicate process `fd 0` onto a private non-inheritable reader and point `fd 0` to `os.devnull`.

    Prevents child processes spawned during ACP turns (e.g., `git.exe` on Windows) from inheriting
    and blocking on the JSON-RPC stdin pipe while the reader thread is blocked in `readline()`.
    """
    fallback = getattr(sys.stdin, "buffer", sys.stdin)
    try:
        stdin_fd = sys.stdin.fileno()
        dup_fd = os.dup(stdin_fd)
    except Exception:
        return fallback, (lambda: None)

    try:
        os.set_inheritable(dup_fd, False)
    except Exception:
        pass
    dup_stream = os.fdopen(dup_fd, "rb", buffering=0)

    devnull_fd: int | None = None
    saved_std_handle: int | None = None
    try:
        devnull_fd = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull_fd, stdin_fd)
        if os.name == "nt":
            import ctypes
            import msvcrt

            kernel32 = ctypes.windll.kernel32
            saved_std_handle = kernel32.GetStdHandle(-10)
            kernel32.SetStdHandle(-10, msvcrt.get_osfhandle(stdin_fd))
    except Exception:
        if devnull_fd is not None:
            try:
                os.close(devnull_fd)
            except OSError:
                pass
            devnull_fd = None

    def _cleanup() -> None:
        if os.name == "nt" and saved_std_handle is not None:
            try:
                import ctypes

                ctypes.windll.kernel32.SetStdHandle(-10, saved_std_handle)
            except Exception:
                pass
        if devnull_fd is not None:
            try:
                os.close(devnull_fd)
            except OSError:
                pass
        try:
            dup_stream.close()
        except Exception:
            pass

    return dup_stream, _cleanup


async def serve_stdio(
    server: SebileACPServer,
    *,
    stdin: Any = None,
    stdout: Any = None,
) -> None:
    """Serve ACP v2 over stdio while keeping JSON-RPC output isolated from library `print()` calls."""
    if stdin is None:
        raw_in, cleanup_stdin = _open_isolated_stdin()
    else:
        raw_in, cleanup_stdin = stdin, (lambda: None)
    raw_out = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)

    loop = asyncio.get_running_loop()
    in_queue: asyncio.Queue[tuple[bytes, str] | None] = asyncio.Queue()
    send_lock = asyncio.Lock()
    in_flight: set[asyncio.Task[Any]] = set()
    active_mode = "ndjson"

    async def _send(frame: Any, mode: str | None = None) -> None:
        eff_mode = mode or active_mode
        async with send_lock:
            _write_stdio_frame(raw_out, frame, eff_mode)

    def _reader_worker() -> None:
        try:
            while True:
                item = _read_stdio_frame(raw_in)
                if item is None:
                    break
                loop.call_soon_threadsafe(in_queue.put_nowait, item)
        finally:
            loop.call_soon_threadsafe(in_queue.put_nowait, None)

    reader_thread = threading.Thread(target=_reader_worker, name="sebile-acp-stdin", daemon=True)

    async def _dispatch_frame(raw_bytes: bytes, mode: str) -> None:
        resp = await server.handle_raw(raw_bytes, lambda note: _send(note, mode))
        if resp is not None:
            await _send(resp, mode)

    with redirect_stdout(sys.stderr):
        reader_thread.start()
        try:
            while True:
                item = await in_queue.get()
                if item is None:
                    break
                raw_bytes, mode = item
                active_mode = mode
                if _is_concurrent_method(raw_bytes):
                    task = asyncio.create_task(_dispatch_frame(raw_bytes, mode))
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                else:
                    await _dispatch_frame(raw_bytes, mode)

            if in_flight:
                await asyncio.gather(*list(in_flight), return_exceptions=True)
        finally:
            await server.aclose()
            cleanup_stdin()


async def serve_websocket(
    server: SebileACPServer,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    allow_remote: bool = False,
    ready_queue: asyncio.Queue[tuple[str, int]] | queue.Queue[tuple[str, int]] | None = None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Serve ACP v2 over loopback WebSocket (`127.0.0.1` / `localhost` / `::1` unless `allow_remote`)."""
    clean_host = str(host or "127.0.0.1").strip() or "127.0.0.1"
    if not allow_remote and clean_host.lower() not in _LOOPBACK_HOSTS:
        raise ValueError(f"Refusing non-loopback WebSocket host {clean_host!r} without allow_remote=True")

    try:
        from websockets.asyncio.server import serve as ws_serve
    except ImportError:
        import websockets

        ws_serve = websockets.serve

    async def _ws_handler(ws: Any, *_extra: Any) -> None:
        send_lock = asyncio.Lock()
        in_flight: set[asyncio.Task[Any]] = set()

        async def _ws_send(frame: Any) -> None:
            text = json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
            async with send_lock:
                await ws.send(text)

        async def _dispatch(raw_msg: str | bytes) -> None:
            resp = await server.handle_raw(raw_msg, _ws_send)
            if resp is not None:
                await _ws_send(resp)

        try:
            async for message in ws:
                if _is_concurrent_method(message):
                    task = asyncio.create_task(_dispatch(message))
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                else:
                    await _dispatch(message)
        finally:
            if in_flight:
                await asyncio.gather(*list(in_flight), return_exceptions=True)

    async with ws_serve(_ws_handler, clean_host, int(port)) as ws_server:
        actual_port = int(port)
        socks = getattr(ws_server, "sockets", None) or ()
        if socks:
            first = next(iter(socks), None)
            if first is not None:
                actual_port = int(first.getsockname()[1])
        if ready_queue is not None:
            if isinstance(ready_queue, asyncio.Queue):
                await ready_queue.put((clean_host, actual_port))
            else:
                ready_queue.put((clean_host, actual_port))
        if stop_event is not None:
            await stop_event.wait()
        else:
            await asyncio.Future()

    await server.aclose()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="packages.sebile.acp_server",
        description="Sebile Agent Client Protocol v2 (ACP v2) JSON-RPC 2.0 server",
    )
    parser.add_argument("--stdio", action="store_true", help="Serve ACP v2 over stdio (default)")
    parser.add_argument("--ws", action="store_true", help="Serve ACP v2 over local WebSocket")
    parser.add_argument("--host", default="127.0.0.1", help="WebSocket bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="WebSocket bind port (default: 8765)")
    parser.add_argument("--allow-remote", action="store_true", help="Allow non-loopback WebSocket bind host")
    parser.add_argument("--cwd", default=None, help="Default repository/workspace directory")
    parser.add_argument("--program", default="sebile", help="Default Sanctuary Program id (default: sebile)")
    parser.add_argument("--base-url", default=None, help="Override OpenAI-compatible /v1 base URL")
    parser.add_argument("--api-key", default=None, help="Override /v1 API key")
    parser.add_argument("--artifacts-dir", default=None, help="Override working artifacts directory")
    parser.add_argument("--worktrees-dir", default=None, help="Override ephemeral worktrees directory")
    parser.add_argument("--version", action="store_true", help="Print server version and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"sebile-acp {SERVER_VERSION}")
        return 0

    server = SebileACPServer(
        default_cwd=args.cwd,
        default_program=args.program,
        artifacts_dir=args.artifacts_dir,
        worktrees_dir=args.worktrees_dir,
        base_url=args.base_url,
        api_key=args.api_key,
    )
    try:
        if args.ws:
            asyncio.run(
                serve_websocket(
                    server,
                    host=args.host,
                    port=args.port,
                    allow_remote=bool(args.allow_remote),
                )
            )
        else:
            asyncio.run(serve_stdio(server))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
