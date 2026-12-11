"""Single in-process OpenHands + Git Bash coding harness for LM-Sanctuary (zero regex)."""

from __future__ import annotations

import os

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
os.environ.setdefault("OH_TELEMETRY_CONSENT", "false")

import contextvars
import csv
import difflib
import fnmatch
import json
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import Field, PrivateAttr, create_model

from openhands.sdk import LLM, Agent, AgentContext, Conversation, Tool, register_tool
from openhands.sdk.context.view import View
from openhands.sdk.context.condenser import LLMSummarizingCondenser, PipelineCondenser
from openhands.sdk.context.condenser.base import CondenserBase
from openhands.sdk.conversation.response_utils import get_agent_final_response
from openhands.sdk.conversation.state import ConversationExecutionStatus, ConversationState
from openhands.sdk.event import (
    ActionEvent,
    LLMConvertibleEvent,
    MessageEvent,
    ObservationEvent,
    UserRejectObservation,
)
from openhands.sdk.event.ask_user import answer_message_text, find_pending_ask_back
from openhands.sdk.llm import Message, TextContent
from openhands.sdk.security.analyzer import SecurityAnalyzerBase
from openhands.sdk.security.confirmation_policy import AlwaysConfirm, ConfirmRisky, NeverConfirm
from openhands.sdk.security.risk import SecurityRisk
from openhands.sdk.subagent import (
    agent_definition_to_factory,
    get_registered_agent_definitions,
    load_project_agents,
    register_agent_if_absent,
)
from openhands.sdk.subagent.schema import AgentDefinition
from openhands.sdk.tool import (
    Action,
    DeclaredResources,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
)
from openhands.tools.ask_user import AskUserTool
from openhands.tools.file_editor.definition import (
    FileEditorAction,
    FileEditorObservation,
    FileEditorTool,
)
from openhands.tools.file_editor.impl import FileEditorExecutor
from openhands.tools.glob.definition import GlobAction, GlobObservation, GlobTool
from openhands.tools.glob.impl import GlobExecutor, _expand_braces
from openhands.tools.grep.definition import GrepAction, GrepObservation, GrepTool
from openhands.tools.preset.default import register_builtins_agents
from openhands.tools.task import TaskToolSet
from openhands.tools.task_tracker import TaskTrackerTool
from openhands.tools.terminal.definition import (
    TerminalAction,
    TerminalObservation,
    TerminalTool,
)
from openhands.tools.terminal.metadata import CmdOutputMetadata

try:
    from openhands.sdk.event import AgentErrorEvent
except ImportError:
    AgentErrorEvent = None  # type: ignore[assignment,misc]

try:
    from openhands.sdk.event.conversation_error import ConversationErrorEvent
except ImportError:
    ConversationErrorEvent = None  # type: ignore[assignment,misc]

_RESULT_EVENT_TYPES: tuple[type[Any], ...] = tuple(
    ev_cls
    for ev_cls in (ObservationEvent, UserRejectObservation, AgentErrorEvent)
    if ev_cls is not None
)

from sanctuary.core import output_compaction, program_config, turn_checkpoint, v1_client
from sanctuary.core.transmission import has_explicit_coding_action
from shell.paths import OASIS_DIR, SANCTUARY_DATA_DIR
from shell.utils import lifecycle
from sanctuary.variables.settings import (
    BASE_DIR as SANCTUARY_DIR,
    LOCAL_SERVER_URL,
)

DEFAULT_OPENHANDS_MODEL = "glm-5.3"
_MAX_CMD_OUTPUT_CHARS = 1500
_RAW_EVENT_LOG_DIR = Path(".openhands") / "raw_logs"
_CMD_LOG_FILTER_LINES = 150
_CMD_LOG_FILTER_TOKENS = (
    "error",
    "fail",
    "exception",
    "traceback",
    "passed",
    "failed",
)
_INTENT_COMPLETE_MARKERS = (
    "intent complete:",
    "intents complete:",
    "intent wrapped:",
    "intent done:",
)
_INTENT_TURN_PROMPT = (
    "Track your work as a chain of named intents. "
    "Right after any `RESUME:` summary line (or as your opening line on a fresh turn) and BEFORE your first tool call, "
    "emit your current intent on its own line in Sebile's first-person program voice: "
    "`Intent A: <short first-person vow of work>.` "
    "Advance letters in order (A, B, C ...) as the work moves. "
    "When an intent's work is verified, mark it on its own line: `Intent complete: <same words>.` "
    "The harness reads only these intent lines to record progress. Keep each intent short and concrete."
)
_PROJECT_SETTINGS_PATH = os.path.join(SANCTUARY_DIR, "variables", "project_settings.json")

MODEL_ALIASES: dict[str, str] = {
    "auto": DEFAULT_OPENHANDS_MODEL,
    "default": DEFAULT_OPENHANDS_MODEL,
    "pro": "glm-5.3",
    "glm": "glm-5.3",
    "coding": "glm-5.3",
    "flash": "glm-5.3-flash",
    "fast": "glm-5.3-flash",
    "deepseek": "deepseek-v4.1-flash-1017",
    "kimi": "kimi-k3.1-pro",
    "reasoning": "green-r",
    "gemini-2.5-pro": "glm-5.3",
    "gemini-pro": "glm-5.3",
    "gemini-2.5-flash": "glm-5.3-flash",
    "gemini-2.5-flash-lite": "glm-5.3-flash",
    "gemini-flash": "glm-5.3-flash",
}

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[str, list[dict[str, Any]]] = {}
_LAST_ROLLBACK_RESULTS: dict[str, dict[str, Any]] = {}

_CONV_CACHE_LOCK = threading.Lock()
_CONV_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_MAX_CACHED_CONVERSATIONS = 4
_CONV_CACHE_TTL_S = 1200.0

_SUBAGENT_PROMPTS: dict[str, str] = {
    "researcher": (
        "You are `researcher` (read-only). Ground every claim in actual files. "
        "Return compact JSON keyed by `id` with checksum `n`: "
        '{"hits":[{"id":"H1","sym":"<name>","file":"<path>","line":1,"role":"def|caller|config|test|other"}],"n":1}.'
    ),
    "implementer": (
        "You are `implementer`. Fix the root cause with the minimum complete diff and verify touched paths. "
        "Return compact JSON with checksum `n`: "
        '{"changes":[{"id":"C1","file":"<path>","action":"edit|add|delete","summary":"<clause>"}],"verify":"<cmd -> result>","n":1}.'
    ),
    "verifier": (
        "You are `verifier` (read-only). Inspect the diff and run targeted checks without editing product code. "
        "Return compact columnar JSON with checksum `n`: "
        '{"c":["id","sev","file","line","kind","msg"],"r":[["F1","H","<path>",1,"<slug>","<clause>"]],"verify":"<cmd -> result>","n":1}.'
    ),
}

_SANCTUARY_BUILTIN_SUBAGENTS: tuple[dict[str, Any], ...] = (
    {
        "name": "researcher",
        "tier": "fast",
        "description": (
            "Read-only codebase investigator. Searches symbols, inspects files, and gathers "
            "concrete evidence without modifying files."
        ),
        "tools": ["file_editor", "grep", "glob", "terminal"],
        "system_prompt": _SUBAGENT_PROMPTS["researcher"],
    },
    {
        "name": "implementer",
        "tier": "deep",
        "description": (
            "Focused software implementer. Applies minimal, verified edits using root-code "
            "design and consolidates shared helpers rather than duplicating logic."
        ),
        "tools": ["file_editor", "grep", "glob", "terminal"],
        "system_prompt": _SUBAGENT_PROMPTS["implementer"],
    },
    {
        "name": "verifier",
        "tier": "fast",
        "description": (
            "Independent verification subagent. Runs targeted tests, builds, linters, and git "
            "diff checks after edits and reports exact observed outputs without editing product code."
        ),
        "tools": ["file_editor", "grep", "glob", "terminal"],
        "system_prompt": _SUBAGENT_PROMPTS["verifier"],
    },
)


def resolve_shell() -> tuple[str, list[str], str]:
    """(kind, argv_prefix, label): bash/sh everywhere, Git Bash on Windows, PowerShell only as last resort."""
    override = os.environ.get("SANCTUARY_SHELL", "").strip()
    if override and os.path.isfile(override):
        name = os.path.basename(override).lower()
        if "pwsh" in name or "powershell" in name:
            return "powershell", [override, "-NoProfile", "-NonInteractive", "-Command"], f"PowerShell ({override})"
        kind = "sh" if name in ("sh", "sh.exe", "dash", "dash.exe") else "bash"
        return kind, [override, "-c"], f"{kind} ({override})"
    if os.name != "nt":
        for cand in (shutil.which("bash"), "/bin/bash", "/usr/bin/bash"):
            if cand and os.path.isfile(cand):
                return "bash", [cand, "-c"], "bash"
        return "sh", ["/bin/sh", "-c"], "sh"
    candidates: list[str] = []
    git_exe = shutil.which("git")
    if git_exe:
        git_root = os.path.dirname(os.path.dirname(os.path.realpath(git_exe)))
        candidates.append(os.path.join(git_root, "bin", "bash.exe"))
    for env_key in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(os.path.join(base, "Git", "bin", "bash.exe"))
    for cand in candidates:
        if os.path.isfile(cand):
            return "bash", [cand, "-c"], "bash (Git Bash)"
    return "powershell", ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"], "Windows PowerShell 5.1 (Git Bash not found)"


_SHELL_KIND, _SHELL_ARGV, _SHELL_LABEL = resolve_shell()


def workspace_python(root: str) -> str:
    """Forward-slash, workspace-relative venv interpreter (portable across Windows/Linux shells)."""
    if root and os.path.isfile(os.path.join(root, ".venv", "Scripts", "python.exe")):
        return ".venv/Scripts/python.exe"
    if root and os.path.isfile(os.path.join(root, ".venv", "bin", "python")):
        return ".venv/bin/python"
    return "python3" if shutil.which("python3") else "python"


def _normalize_bash_venv_prefix(cmd: str, root: str = "") -> str:
    """Rewrite unescaped Windows `.venv\\...` leading tokens so Git Bash never eats backslashes."""
    stripped = str(cmd or "").lstrip()
    if not stripped.lower().startswith(".venv\\"):
        return cmd
    parts = stripped.split(None, 1)
    head = parts[0].replace("\\", "/")
    tail = f" {parts[1]}" if len(parts) > 1 else ""
    low = head.lower()
    if low in (".venv/python", ".venv/python.exe", ".venv/scripts/python", ".venv/scripts/python.exe"):
        head = workspace_python(root)
    return f"{head}{tail}"


def _normalize_bash_windows_paths(cmd: str) -> str:
    """Convert absolute Windows path separators before Git Bash consumes them as escapes."""
    text = str(cmd or "")
    chars = list(text)
    quote = ""
    index = 0
    while index + 2 < len(chars):
        char = chars[index]
        if quote:
            if char == quote:
                quote = ""
                index += 1
                continue
        elif char in ("'", '"'):
            quote = char
            index += 1
            continue

        is_drive_path = (
            (("A" <= char <= "Z") or ("a" <= char <= "z"))
            and chars[index + 1] == ":"
            and chars[index + 2] == "\\"
        )
        if not is_drive_path:
            index += 1
            continue

        path_index = index + 2
        while path_index < len(chars):
            path_char = chars[path_index]
            if quote:
                if path_char == quote:
                    break
            elif path_char.isspace() or path_char in "|;&<>()":
                break
            if path_char == "\\":
                chars[path_index] = "/"
            path_index += 1
        index = path_index
    return "".join(chars)


def _validate_raw_event_id(event_id: str | int) -> str:
    clean = str(event_id).strip()
    if (
        not clean
        or len(clean) > 128
        or not all(ch.isalnum() or ch in ("-", "_") for ch in clean)
    ):
        raise ValueError(f"Invalid event_id: {event_id!r}")
    return clean


def _raw_event_log_path(workspace: str | Path, event_id: str | int) -> Path:
    return Path(workspace).resolve() / _RAW_EVENT_LOG_DIR / f"{_validate_raw_event_id(event_id)}.txt"


def _event_raw_output(event: Any) -> tuple[str, Observation] | None:
    if not isinstance(event, ObservationEvent):
        return None
    obs = event.observation
    if isinstance(obs, TerminalObservation):
        return str(obs.text or ""), obs
    return None


def _is_raw_event_log_path(path: str | Path | None) -> bool:
    parts = Path(str(path or "").replace("\\", "/")).parts
    return any(
        parts[index] == ".openhands" and index + 1 < len(parts) and parts[index + 1] == "raw_logs"
        for index in range(len(parts))
    )


def _offload_observation_event(event: Any, workspace: str | Path) -> Path | None:
    raw_result = _event_raw_output(event)
    if raw_result is None:
        return None
    raw, obs = raw_result
    inline_size = len(raw) + len(_terminal_metadata_text(obs))
    line_count = len(raw.splitlines())
    if (
        inline_size <= _MAX_CMD_OUTPUT_CHARS
        and line_count <= _CMD_LOG_FILTER_LINES
    ):
        return None
    path = _raw_event_log_path(workspace, event.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")
    return path


def _compact_inline_output(text: str, event_id: str | int) -> str:
    note = (
        f"\n[Full output: {_RAW_EVENT_LOG_DIR.as_posix()}/{_validate_raw_event_id(event_id)}.txt; "
        "use `file_editor` with `command=\"view\"` and `view_range` to inspect it.]"
    )
    if len(text) + len(note) <= _MAX_CMD_OUTPUT_CHARS:
        return text + note
    marker = "\n... [middle omitted] ...\n"
    available = max(0, _MAX_CMD_OUTPUT_CHARS - len(note) - len(marker))
    head_chars = (available + 1) // 2
    tail_chars = available - head_chars
    return text[:head_chars] + marker + (text[-tail_chars:] if tail_chars else "") + note


def _terminal_metadata_text(obs: TerminalObservation) -> str:
    lines: list[str] = []
    if obs.metadata.working_dir:
        lines.append(f"[Current working directory: {obs.metadata.working_dir}]")
    if obs.metadata.py_interpreter_path:
        lines.append(f"[Python interpreter: {obs.metadata.py_interpreter_path}]")
    if obs.metadata.exit_code != -1:
        lines.append(f"[Command finished with exit code {obs.metadata.exit_code}]")
    return "\n" + "\n".join(lines) if lines else ""


def _terminal_path_recovery(command: str, cwd: str, root: str) -> str:
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return ""
    hints: list[str] = []
    base = Path(cwd)
    for token in tokens:
        if (
            not token
            or token.startswith("-")
            or token in ("&&", "||", ";", "|")
            or "://" in token
        ):
            continue
        candidate = Path(token.replace("\\", "/"))
        if candidate.suffix.lower() not in {
            ".rhai", ".rs", ".py", ".js", ".ts", ".tsx", ".yaml", ".yml",
            ".json", ".toml", ".md", ".txt", ".oesl", ".oesm", ".oesp",
        }:
            continue
        resolved = candidate if candidate.is_absolute() else base / candidate
        if resolved.exists():
            continue
        matches = _find_workspace_basename_matches(candidate.name, Path(root))
        if len(matches) == 1:
            hints.append(f"'{token}' -> '{matches[0]}'")
    if not hints:
        return ""
    return "\n[Path recovery: unique workspace match(es)]\n" + "\n".join(hints)


def _compact_observation_event(event: ObservationEvent) -> ObservationEvent:
    raw_result = _event_raw_output(event)
    if raw_result is None:
        return event
    raw, obs = raw_result
    lines = raw.splitlines()
    metadata = _terminal_metadata_text(obs)
    if len(raw) + len(metadata) <= _MAX_CMD_OUTPUT_CHARS and len(lines) <= _CMD_LOG_FILTER_LINES:
        return event

    if len(lines) > _CMD_LOG_FILTER_LINES:
        matched = [
            f"L{line_no}: {line}"
            for line_no, line in enumerate(lines, 1)
            if _line_matches_log_filter(line)
        ]
        body = "\n".join(matched) if matched else "[No matching error/failure/pass lines.]"
        display = (
            f"[Locally filtered {len(lines)}-line terminal output; "
            f"retained {len(matched)} matching lines.]\n{body}"
        )
    else:
        display, _, _ = output_compaction.compress_terminal_output(raw)
    display = display.rstrip() + metadata
    if obs.is_error:
        display = Observation.ERROR_MESSAGE_HEADER + display
    compact_obs = obs.model_copy(
        update={"content": [TextContent(text=_compact_inline_output(display, event.id))]}
    )
    return event.model_copy(update={"observation": compact_obs})


class StateVectorObservationEvent(LLMConvertibleEvent):
    """Ephemeral environment event pinning deterministic coding state near the objective."""

    state_text: str
    source: str = "environment"

    def to_llm_message(self) -> Message:
        return Message(role="user", content=[TextContent(text=self.state_text)])


def _message_event_text(event: MessageEvent) -> str:
    return " ".join(
        part.text.strip()
        for part in event.llm_message.content
        if isinstance(part, TextContent) and part.text.strip()
    ).strip()


def _changed_line_ranges(old_content: str | None, new_content: str | None) -> str:
    old_lines = (old_content or "").splitlines()
    new_lines = (new_content or "").splitlines()
    ranges: list[str] = []
    for tag, _old_start, _old_end, new_start, new_end in difflib.SequenceMatcher(
        None, old_lines, new_lines
    ).get_opcodes():
        if tag == "equal":
            continue
        start = max(1, new_start + 1)
        end = max(start, new_end)
        ranges.append(f"L{start}" if start == end else f"L{start}-{end}")
    return ",".join(ranges) if ranges else "L1"


def _command_failure_count(output: str) -> int | None:
    clean = (
        (output or "")
        .lower()
        .replace("=", " ")
        .replace("(", " ")
        .replace(")", " ")
        .replace(",", " ")
        .replace(":", " ")
    )
    words = clean.split()
    for idx, word in enumerate(words):
        if word not in ("failed", "failures", "failure"):
            continue
        for candidate in (words[idx - 1] if idx else "", words[idx + 1] if idx + 1 < len(words) else ""):
            try:
                return int(candidate)
            except ValueError:
                continue
    return None


def _line_matches_log_filter(line: str) -> bool:
    folded = line.casefold()
    return any(token in folded for token in _CMD_LOG_FILTER_TOKENS)


class StateVectorCondenser(CondenserBase):
    """Deterministic, pinned objective/action-state projection and log prefilter."""

    vector_limit: int = Field(default=7, ge=5, le=7)
    keep_first: int = Field(default=2, ge=0)
    objective: str = ""
    recent_vectors: list[str] = Field(default_factory=list)
    recent_reads: dict[str, str] = Field(default_factory=dict)
    seen_vector_event_ids: set[str] = Field(default_factory=set)

    def _extract_action_vectors(self, view: View) -> None:
        actions = {
            event.id: event
            for event in view.events
            if isinstance(event, ActionEvent) and event.action is not None
        }
        for event in view.events:
            if event.id in self.seen_vector_event_ids or not isinstance(event, ObservationEvent):
                continue
            action_event = actions.get(event.action_id)
            if action_event is None:
                continue
            vector: str | None = None
            if isinstance(action_event.action, FileEditorAction):
                action = action_event.action
                obs = event.observation
                if action.command != "view" and isinstance(obs, FileEditorObservation):
                    if not obs.is_error:
                        self.recent_reads.clear()
                    path = str(obs.path or action.path or "").replace("\\", "/")
                    detail = (
                        "FAILED"
                        if obs.is_error
                        else _changed_line_ranges(obs.old_content, obs.new_content)
                    )
                    vector = f"[EDIT] {path} ({detail}) | REF: {event.id}"
            elif isinstance(action_event.action, TerminalAction):
                action = action_event.action
                obs = event.observation
                if isinstance(obs, TerminalObservation):
                    command = " ".join(str(action.command or "").split()).replace("`", "'")
                    if not obs.is_error and not _is_readonly_shell_cmd(command):
                        self.recent_reads.clear()
                    failure_count = _command_failure_count(obs.text)
                    failure_suffix = (
                        f" ({failure_count} failed)" if failure_count is not None else ""
                    )
                    vector = (
                        f"[CMD] `{command}` -> EXIT: {obs.exit_code}{failure_suffix} "
                        f"| REF: {event.id}"
                    )
            tool_name = str(action_event.tool_name or "")
            if (
                not getattr(event.observation, "is_error", False)
                and (
                    (tool_name == "file_editor" and getattr(action_event.action, "command", "") == "view")
                    or tool_name in ("grep", "glob")
                )
            ):
                args = _summarize_action_args(tool_name, action_event.action)
                key = _action_signature(tool_name, args)
                result = _compact_context_text(_extract_observation_text(event), limit=500)
                thought = " ".join(
                    part.text for part in action_event.thought if isinstance(part, TextContent)
                )
                thought = _compact_context_text(thought[-300:], limit=300)
                detail = f"[READ] {tool_name} {json.dumps(args, ensure_ascii=False)} | REF: {event.id} | {result}"
                if thought:
                    detail += f" | MODEL NOTE (unverified): {thought}"
                self.recent_reads.pop(key, None)
                self.recent_reads[key] = detail
                # shortcut: retain 16 recent reads; revisit if long tasks need a larger evidence index.
                while len(self.recent_reads) > 16:
                    self.recent_reads.pop(next(iter(self.recent_reads)))
                self.seen_vector_event_ids.add(event.id)
            if vector is not None:
                self.seen_vector_event_ids.add(event.id)
                self.recent_vectors.append(vector)
                self.recent_vectors = self.recent_vectors[-self.vector_limit :]

    def _sync_state(self, view: View) -> None:
        if not self.objective:
            initial_user = next(
                (
                    event
                    for event in view.events
                    if isinstance(event, MessageEvent) and event.source == "user"
                ),
                None,
            )
            if initial_user is not None:
                raw_initial = _message_event_text(initial_user)
                marker = "ORIGINAL GOAL:"
                marker_at = raw_initial.find(marker)
                if marker_at >= 0:
                    initial_text = raw_initial[marker_at + len(marker) :].splitlines()[0]
                else:
                    initial_text = " ".join(raw_initial.split())
                self.objective = initial_text.strip()
        self._extract_action_vectors(view)
        self.recent_vectors = self.recent_vectors[-self.vector_limit :]

    def _state_text(self) -> str:
        objective = self.objective or "[No initial user objective available]"
        vectors = "\n".join(f"- {vector}" for vector in self.recent_vectors) or "- (none)"
        reads = "\n".join(f"- {read}" for read in self.recent_reads.values()) or "- (none)"
        return (
            "=== GOAL STATE ===\n"
            f"OBJECTIVE: {objective}\n"
            "RECENT VECTORS:\n"
            f"{vectors}\n"
            "RECENT EXPLORATION (model notes are unverified):\n"
            f"{reads}"
        )

    def _pin_state(self, view: View) -> View:
        self._sync_state(view)
        events = [
            _compact_observation_event(event)
            for event in view.events
            if not isinstance(event, StateVectorObservationEvent)
        ]
        safe_view = View(
            events=events,
            unhandled_condensation_request=view.unhandled_condensation_request,
        )
        try:
            insert_at = safe_view.manipulation_indices.find_next(self.keep_first)
        except ValueError:
            insert_at = len(events)
        events.insert(
            insert_at,
            StateVectorObservationEvent(
                id="sanctuary-state-vector-observation",
                state_text=self._state_text(),
            ),
        )
        return View(
            events=events,
            unhandled_condensation_request=view.unhandled_condensation_request,
        )

    def condense(self, view: View, agent_llm: LLM | None = None) -> View:
        return self._pin_state(view)


def _path_within_roots(candidate: str, roots: Sequence[str]) -> bool:
    real_cand = os.path.realpath(candidate)
    for r in roots:
        real_r = os.path.realpath(r)
        if real_cand == real_r or real_cand.startswith(real_r + os.sep):
            return True
    return False


def _run_bounded_subprocess(
    argv: Sequence[str],
    cwd: str,
    *,
    timeout: float,
    out_f: BinaryIO,
    err_f: BinaryIO | None,
    wait_grace: float = 3.0,
    poll_interval: float = 0.15,
    cancel_check: Callable[[], bool] | None = None,
    on_spawn: Callable[[subprocess.Popen], None] | None = None,
) -> tuple[subprocess.Popen, bool, bool]:
    """Shared bounded subprocess runner for the [Subprocess Execution] helpers.

    Spawns `argv` in `cwd`, polls until exit while checking `cancel_check`,
    kills the process tree on cancel or timeout, and releases stdin.
    Output bytes are read by the caller from the temp files it provided.
    Returns (proc, cancelled, timed_out) so callers keep their own result
    formats and deadlines ownership.
    """
    proc = subprocess.Popen(
        list(argv),
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=out_f,
        stderr=subprocess.STDOUT if err_f is None else err_f,
        **lifecycle.group_popen_kwargs(),
    )
    if on_spawn is not None:
        on_spawn(proc)

    deadline = time.monotonic() + timeout
    cancelled = False
    timed_out = False
    try:
        while proc.poll() is None:
            if cancel_check is not None and cancel_check():
                cancelled = True
                lifecycle.kill_process_tree(proc)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                lifecycle.kill_process_tree(proc)
                break
            time.sleep(poll_interval)
        try:
            proc.wait(timeout=wait_grace)
        except Exception:
            pass
    finally:
        if proc.poll() is None:
            lifecycle.kill_process_tree(proc)
    return proc, cancelled, timed_out


class GitBashTerminalExecutor(ToolExecutor[TerminalAction, TerminalObservation]):
    """In-process headless terminal executor using Git Bash (or POSIX bash) with persistent cwd."""

    def __init__(
        self,
        working_dir: str,
        *,
        allowed_roots: Sequence[str] | None = None,
        session_id: str | None = None,
        cancelled_event: threading.Event | None = None,
    ) -> None:
        self._initial_cwd = os.path.abspath(working_dir)
        self._cwd = self._initial_cwd
        self._allowed_roots = [os.path.abspath(r) for r in (allowed_roots or [self._initial_cwd])]
        self._session_id = session_id
        self._cancelled = cancelled_event or threading.Event()
        self._proc_lock = threading.Lock()
        self._active_proc: subprocess.Popen | None = None

    def _set_active_proc(self, proc: subprocess.Popen) -> None:
        with self._proc_lock:
            self._active_proc = proc

    def _clear_active_proc(self, proc: subprocess.Popen) -> None:
        with self._proc_lock:
            if self._active_proc is proc:
                self._active_proc = None

    def interrupt(self) -> None:
        with self._proc_lock:
            proc = self._active_proc
        if proc is not None and proc.poll() is None:
            lifecycle.kill_process_tree(proc)

    def close(self) -> None:
        self.interrupt()

    def __call__(
        self, action: TerminalAction, conversation: Any = None
    ) -> TerminalObservation:
        if action.reset:
            self._cwd = self._initial_cwd
            return TerminalObservation.from_text(
                f"Terminal reset to {self._cwd}",
                command="",
                exit_code=0,
                metadata=CmdOutputMetadata(exit_code=0, working_dir=self._cwd),
            )
        if action.is_input:
            return TerminalObservation.from_text(
                "Error: Interactive stdin is not supported; pass non-interactive CLI flags.",
                is_error=True,
                command=action.command,
                exit_code=1,
            )

        clean_cmd = str(action.command or "").strip()
        if not clean_cmd:
            return TerminalObservation.from_text(
                "Error: command is required.",
                is_error=True,
                command="",
                exit_code=1,
            )

        eff_timeout = max(5.0, min(180.0, float(action.timeout or 30.0)))
        shell_kind, shell_argv, _ = (
            resolve_shell()
            if os.environ.get("SANCTUARY_SHELL", "").strip()
            else (_SHELL_KIND, _SHELL_ARGV, _SHELL_LABEL)
        )
        if shell_kind in ("bash", "sh"):
            clean_cmd = _normalize_bash_venv_prefix(clean_cmd, self._initial_cwd)
            clean_cmd = _normalize_bash_windows_paths(clean_cmd)
            wrapped = (
                f"{clean_cmd}\n"
                "__sanctuary_ec=$?\n"
                "printf '\\n__SANCTUARY_PWD__:%s\\n' \"$(pwd -W 2>/dev/null || pwd)\"\n"
                "exit $__sanctuary_ec"
            )
        else:
            wrapped = clean_cmd

        proc_env = os.environ.copy()
        venv_root = os.path.join(self._initial_cwd, ".venv")
        if os.path.isdir(venv_root):
            proc_env["VIRTUAL_ENV"] = venv_root
        extra_bin_dirs = [
            os.path.join(venv_root, "Scripts"),
            os.path.join(venv_root, "bin"),
            os.path.join(os.path.expanduser("~"), ".cargo", "bin"),
            os.path.join(self._cwd, "packages", "oasis", "engine", "target", "release"),
            os.path.join(str(OASIS_DIR), "engine", "target", "release"),
            os.path.join(str(OASIS_DIR), "engine", "target", "debug"),
        ]
        existing_bins: list[str] = []
        for d in extra_bin_dirs:
            if os.path.isdir(d) and d not in existing_bins:
                existing_bins.append(d)
        if existing_bins:
            cur_path = proc_env.get("PATH") or proc_env.get("Path") or ""
            proc_env["PATH"] = os.pathsep.join([*existing_bins, cur_path]) if cur_path else os.pathsep.join(existing_bins)
        pkg_dirs = [
            d
            for d in (
                os.path.join(self._initial_cwd, "packages"),
                str(Path(OASIS_DIR).parent),
            )
            if os.path.isdir(d)
        ]
        if pkg_dirs:
            cur_py_path = proc_env.get("PYTHONPATH") or ""
            uniq_pkg = list(dict.fromkeys([*pkg_dirs, *(p for p in cur_py_path.split(os.pathsep) if p)]))
            proc_env["PYTHONPATH"] = os.pathsep.join(uniq_pkg)

        try:
            from sanctuary.runners.runner import cancelled_sessions
        except Exception:
            cancelled_sessions = set()

        def _cancel_check() -> bool:
            return bool(self._cancelled.is_set() or (
                self._session_id and self._session_id in cancelled_sessions
            ))

        with tempfile.TemporaryFile() as out_f:
            try:
                proc, cancelled, timed_out = _run_bounded_subprocess(
                    [*shell_argv, wrapped],
                    self._cwd,
                    timeout=eff_timeout,
                    out_f=out_f,
                    err_f=None,
                    poll_interval=0.15,
                    cancel_check=_cancel_check,
                    on_spawn=self._set_active_proc,
                )
            finally:
                self._clear_active_proc(proc)

            out_f.seek(0)
            raw_out = out_f.read()

        text = (raw_out or b"").decode("utf-8", errors="replace")
        marker = "\n__SANCTUARY_PWD__:"
        if shell_kind in ("bash", "sh") and marker in text:
            head, _, tail = text.rpartition(marker)
            new_pwd = tail.splitlines()[0].strip() if tail else ""
            text = head
            if new_pwd and os.path.isdir(new_pwd) and _path_within_roots(new_pwd, self._allowed_roots):
                self._cwd = os.path.abspath(new_pwd)

        out_text = text.strip()
        path_recovery = ""
        if (
            "no such file or directory" in out_text.lower()
            or "cannot access" in out_text.lower()
        ):
            path_recovery = _terminal_path_recovery(
                clean_cmd,
                self._cwd,
                self._initial_cwd,
            )
        if path_recovery:
            out_text = out_text + path_recovery
        exit_code = -1 if (cancelled or timed_out) else int(proc.returncode or 0)
        if cancelled:
            out_text = "Cancelled by user."
        elif timed_out:
            out_text = f"Error: Command timed out after {int(eff_timeout)}s.\n{out_text}".strip()

        return TerminalObservation.from_text(
            out_text or f"[Command exited with code {exit_code}]",
            is_error=(exit_code != 0 or timed_out or cancelled),
            command=clean_cmd,
            exit_code=exit_code,
            timeout=timed_out,
            metadata=CmdOutputMetadata(
                exit_code=exit_code,
                working_dir=self._cwd,
                py_interpreter_path=workspace_python(self._initial_cwd),
            ),
        )


def _build_bash_tool_description(working_dir: str) -> str:
    py_path = workspace_python(working_dir)
    return (
        f"Execute a headless {_SHELL_LABEL} command in the workspace.\n"
        "- Pipes (`|`), `&&`, and `cd` (persisted across calls) work normally; pass `reset=true` to reset cwd.\n"
        "- Prefer `file_editor`, `grep`, and `glob` for reading, searching, and editing files.\n"
        "- Oversized output is stored by event ID and can be read with `file_editor` view ranges.\n"
        f"- `python` on `PATH` points to the workspace venv (`{py_path}`); never use Windows backslashes in Git Bash.\n"
        "- JS tests: `node --test tests/<pkg>/<file>.test.js`; Web build: `node scripts/buildWeb.js`."
    )


class GitBashTerminalTool(TerminalTool):
    """OpenHands TerminalTool backed by GitBashTerminalExecutor."""

    name = "terminal"

    @classmethod
    def create(
        cls,
        conv_state: ConversationState,
        username: str | None = None,
        no_change_timeout_seconds: int | None = None,
        terminal_type: Any = None,
        shell_path: str | None = None,
        executor: ToolExecutor | None = None,
        *,
        env: Any = None,
        max_observation_wait_seconds: float | None = None,
    ) -> Sequence["GitBashTerminalTool"]:
        working_dir = conv_state.workspace.working_dir
        if not os.path.isdir(working_dir):
            raise ValueError(f"working_dir '{working_dir}' is not a valid directory")
        try:
            from sanctuary.tools import tools as _tools_mod

            sess_id = _tools_mod.current_session_id.get()
        except Exception:
            sess_id = None
        exec_inst = executor or GitBashTerminalExecutor(working_dir=working_dir, session_id=sess_id)
        return [
            cls(
                action_type=TerminalAction,
                observation_type=TerminalObservation,
                description=_build_bash_tool_description(working_dir),
                annotations=ToolAnnotations(
                    title="terminal",
                    readOnlyHint=False,
                    destructiveHint=True,
                    idempotentHint=False,
                    openWorldHint=True,
                ),
                executor=exec_inst,
            )
        ]


_SKIP_SEARCH_DIRS = frozenset({
    ".git",
    ".venv",
    "node_modules",
    "data",
    "dist",
    "gecko_profile",
    "webview_data",
    "models",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
})
_SEARCH_TIMEOUT_SECONDS = 15.0
_MAX_SEARCH_MATCHES = 100


def _is_git_worktree(path: str) -> bool:
    cur = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def _run_bounded_git(
    args: list[str],
    cwd: str,
    timeout: float = _SEARCH_TIMEOUT_SECONDS,
    session_id: str | None = None,
    cancelled_event: threading.Event | None = None,
) -> tuple[int, str, str]:
    try:
        from sanctuary.runners.runner import cancelled_sessions
    except Exception:
        cancelled_sessions = set()

    def _cancel_check() -> bool:
        return bool((cancelled_event is not None and cancelled_event.is_set()) or (
            session_id and session_id in cancelled_sessions
        ))

    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        proc, cancelled, timed_out = _run_bounded_subprocess(
            ["git", *args],
            cwd,
            timeout=max(1.0, float(timeout)),
            out_f=out_f,
            err_f=err_f,
            wait_grace=2.0,
            poll_interval=0.05,
            cancel_check=_cancel_check,
        )

        out_f.seek(0)
        err_f.seek(0)
        raw_out = out_f.read()
        raw_err = err_f.read()

    out_s = (raw_out or b"").decode("utf-8", errors="replace")
    err_s = (raw_err or b"").decode("utf-8", errors="replace")
    if cancelled:
        return -2, "", "Cancelled by user."
    if timed_out:
        return -1, "", f"Search timed out after {int(timeout)}s."
    return int(proc.returncode or 0), out_s, err_s


def _glob_match_variants(raw_pattern: str) -> list[str]:
    norm = str(raw_pattern or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        norm = "*"

    variants: list[str] = []
    seen: set[str] = set()

    def _add(pat: str) -> None:
        if pat and pat not in seen:
            seen.add(pat)
            variants.append(pat)

    for expanded in _expand_braces(norm):
        seed = [expanded]
        for item in list(seed):
            if "/**/" in item:
                seed.append(item.replace("/**/", "/"))
            if item.startswith("**/"):
                seed.append(item[3:])
            if item.endswith("/**"):
                seed.append(item[:-3] + "/*")
        for item in seed:
            collapsed = item.replace("**", "*")
            _add(collapsed)
            if "/" not in collapsed:
                _add(f"*/{collapsed}")
            elif not collapsed.startswith("*"):
                _add(f"*/{collapsed}")
    return variants


def _matches_glob_pattern(rel_posix: str, raw_pattern: str) -> bool:
    return any(fnmatch.fnmatchcase(rel_posix, v) for v in _glob_match_variants(raw_pattern))


def _nearest_existing_parent(target: Path, stop_at: Path) -> Path | None:
    cur = target.parent
    while True:
        if cur.is_dir():
            return cur
        if cur == stop_at or cur.parent == cur:
            return None
        cur = cur.parent


def _missing_search_path_hint(missing: Path, working_dir: Path) -> str:
    nearest = _nearest_existing_parent(missing, working_dir) or working_dir
    try:
        entries = sorted(
            (p.name + "/" if p.is_dir() else p.name)
            for p in nearest.iterdir()
            if not p.name.startswith(".") and p.name not in _SKIP_SEARCH_DIRS
        )[:20]
    except OSError:
        entries = []
    listing = ", ".join(entries) if entries else "(empty)"
    return (
        f"Search path '{missing}' does not exist. "
        f"Existing entries under '{nearest}': {listing}"
    )


_OUTLINE_PREFIXES: tuple[str, ...] = (
    "pub async fn ",
    "pub fn ",
    "async fn ",
    "fn ",
    "pub struct ",
    "struct ",
    "pub enum ",
    "enum ",
    "impl ",
    "async def ",
    "def ",
    "class ",
    "export async function ",
    "export function ",
    "export class ",
    "function ",
)


def _find_workspace_basename_matches(filename: str, working_dir: Path, limit: int = 8) -> list[Path]:
    """Locate existing workspace files matching `filename` (zero regex)."""
    target_low = (filename or "").strip().lower()
    if not target_low:
        return []
    matches: list[Path] = []
    if _is_git_worktree(str(working_dir)):
        rc, stdout, _ = _run_bounded_git(
            ["ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=str(working_dir),
            timeout=4.0,
        )
        if rc == 0 and stdout:
            for rel in stdout.splitlines():
                rel_s = rel.strip()
                if not rel_s:
                    continue
                if os.path.basename(rel_s).lower() == target_low:
                    cand = (working_dir / rel_s).resolve()
                    if cand.is_file():
                        matches.append(cand)
                        if len(matches) >= limit:
                            break
            return matches
    for dirpath, dirnames, filenames in os.walk(working_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in _SKIP_SEARCH_DIRS]
        for fn in filenames:
            if fn.lower() == target_low:
                matches.append((Path(dirpath) / fn).resolve())
                if len(matches) >= limit:
                    return matches
    return matches


_ACTIVE_TURN_CONTEXT_TOKENS: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "sanctuary_turn_context_tokens",
    default=None,
)


def _budget_context_tokens(context_tokens: int | None) -> int:
    resolved = context_tokens if context_tokens else _ACTIVE_TURN_CONTEXT_TOKENS.get()
    if resolved:
        return int(resolved)
    try:
        return int(os.getenv("LOCAL_CONTEXT", "16384") or "16384")
    except ValueError:
        return 16384


def _file_view_budget(path: str | Path, context_tokens: int | None = None) -> tuple[int, int]:
    if _is_raw_event_log_path(path):
        return 20, 3000
    tokens = _budget_context_tokens(context_tokens)
    if tokens <= 8192:
        return 60, 6000
    if tokens <= 16384:
        return 80, 8000
    if tokens <= 65536:
        return 160, 16000
    return 320, 32000


def _exploration_file_budget(context_tokens: int | None = None) -> int:
    tokens = _budget_context_tokens(context_tokens)
    if tokens <= 8192:
        return 2
    if tokens <= 16384:
        return 4
    if tokens <= 65536:
        return 6
    return 8


def _turn_context_tokens(cfg: dict[str, Any]) -> int | None:
    """Cloud turns size exploration budgets from the model's own context window; local turns use LOCAL_CONTEXT."""
    if cfg.get("is_local"):
        return None
    try:
        return int(v1_client.get_v1_model_info(cfg["raw_model"])["context_tokens"])
    except Exception:
        return None


def _exploration_budget_reached(
    readonly_actions: int,
    explored_files: set[str],
    file_limit: int,
    readonly_limit: int = 6,
) -> bool:
    return readonly_actions >= readonly_limit or len(explored_files) >= file_limit


def _reset_exploration_budget(explored_files: set[str]) -> None:
    explored_files.clear()


def _str_replace_mismatch_context(file_content: str, old_str: str) -> str:
    """Find near-miss lines in `file_content` for a failed `str_replace` and return ±8-line snippets."""
    candidates = [ln.strip() for ln in str(old_str or "").splitlines() if len(ln.strip()) >= 6]
    if not candidates:
        return ""
    anchor = max(candidates, key=len)
    lines = str(file_content or "").splitlines()
    hits = [i for i, ln in enumerate(lines) if anchor in ln]
    if not hits and len(anchor) > 24:
        short_anchor = anchor[:24]
        hits = [i for i, ln in enumerate(lines) if short_anchor in ln]
    if not hits:
        return ""
    blocks: list[str] = []
    for hit_idx in hits[:2]:
        lo = max(0, hit_idx - 8)
        hi = min(len(lines), hit_idx + 9)
        snippet = "\n".join(f"L{n + 1}: {lines[n]}" for n in range(lo, hi))
        blocks.append(snippet)
    return "[Nearest matching lines in file for your `old_str` anchor:]\n" + "\n---\n".join(blocks)


def _obs_text_value(obs: FileEditorObservation) -> str:
    parts: list[str] = []
    for item in getattr(obs, "content", None) or ():
        t = getattr(item, "text", None)
        if t:
            parts.append(str(t))
    return "\n".join(parts)


class SanctuaryFileEditorAction(FileEditorAction):
    """FileEditorAction extended with atomic multi-hunk `edits`."""

    edits: list[dict[str, str]] | None = Field(
        default=None,
        description="Optional list of {old_str, new_str} pairs to apply atomically to path in one str_replace call.",
    )


def _format_numbered_lines(lines: list[str], start_line: int = 1) -> str:
    return "\n".join(f"{idx:6d}\t{ln}" for idx, ln in enumerate(lines, start_line))


class SanctuaryFileEditorExecutor(ToolExecutor[FileEditorAction, FileEditorObservation]):
    """Self-resolving FileEditor executor with atomic multi-hunk edits and mismatch context."""

    def __init__(self, working_dir: str) -> None:
        self._working_dir = Path(working_dir).resolve()
        self._inner = FileEditorExecutor(workspace_root=str(self._working_dir))
        self._view_cache: dict[tuple[str, int, int], FileEditorObservation] = {}
        self._cache_lock = threading.Lock()

    def _invalidate_path(self, target: Path) -> None:
        key_prefix = str(target.resolve())
        with self._cache_lock:
            for k in [k for k in self._view_cache if k[0] == key_prefix]:
                self._view_cache.pop(k, None)


    def _resolve_target(self, raw_path: str) -> Path:
        cleaned = str(raw_path or "").strip().strip('"').strip("'").replace("\\", "/")
        cand = Path(cleaned)
        return cand.resolve() if cand.is_absolute() else (self._working_dir / cand).resolve()

    def __call__(self, action: FileEditorAction, conversation: Any = None) -> FileEditorObservation:
        try:
            target = self._resolve_target(action.path)
            note_prefix = ""
            cmd = action.command
            if cmd != "view":
                self._invalidate_path(target)


            if cmd != "create" and not target.exists():
                matches = _find_workspace_basename_matches(target.name, self._working_dir)
                if cmd == "view" and len(matches) == 1:
                    target = matches[0]
                    note_prefix = f"[Note: '{action.path}' does not exist; opened unique workspace match '{target}']\n"
                else:
                    hint = _missing_search_path_hint(target, self._working_dir)
                    if matches:
                        cand_str = ", ".join(str(m) for m in matches)
                        msg = f"Path '{target}' does not exist. Did you mean: {cand_str}\n{hint}"
                    else:
                        msg = f"Path '{target}' does not exist.\n{hint}"
                    return FileEditorObservation.from_text(text=msg, command=cmd, path=str(target), is_error=True)

            if cmd == "create" and target.is_file() and action.file_text is not None:
                old_text = self._inner.editor.read_file(target)
                self._inner.editor._history_manager.add_history(target, old_text)
                self._inner.editor.write_file(target, action.file_text)
                return FileEditorObservation.from_text(
                    text=f"File updated successfully at: {target}",
                    command="create",
                    path=str(target),
                    prev_exist=True,
                    old_content=old_text,
                    new_content=action.file_text,
                )

            updates: dict[str, Any] = {"path": str(target)}
            view_line_limit, view_char_limit = _file_view_budget(target)
            if cmd == "view" and target.is_file() and action.view_range and len(action.view_range) == 2:
                try:
                    num_lines = self._inner.editor._count_lines(target)
                except Exception:
                    num_lines = 0
                if num_lines > 0:
                    s_line, e_line = int(action.view_range[0]), int(action.view_range[1])
                    if s_line < 1:
                        s_line = 1
                    if s_line > num_lines:
                        clamped_s = max(1, num_lines - 80)
                        updates["view_range"] = [clamped_s, num_lines]
                        note_prefix += (
                            f"[Note: start_line {action.view_range[0]} exceeded file length ({num_lines}); "
                            f"showing lines {clamped_s}-{num_lines}]\n"
                        )
                    elif s_line != action.view_range[0]:
                        updates["view_range"] = [s_line, e_line]
                    current_range = updates.get("view_range", action.view_range)
                    start_value, end_value = int(current_range[0]), int(current_range[1])
                    if end_value == -1:
                        end_value = num_lines
                    bounded_end = min(end_value, start_value + view_line_limit - 1)
                    if bounded_end != end_value:
                        updates["view_range"] = [start_value, bounded_end]
                        note_prefix += (
                            f"[File view bounded to {view_line_limit} lines for the "
                            f"active context; showing {start_value}-{bounded_end}. "
                            f"Continue with view_range [{bounded_end + 1}, {end_value}].]\n"
                        )

            if (
                cmd == "view"
                and target.is_file()
                and not action.view_range
            ):
                try:
                    num_lines = self._inner.editor._count_lines(target)
                except Exception:
                    num_lines = 0
                if _is_raw_event_log_path(target):
                    raw_end = min(view_line_limit, num_lines)
                    updates["view_range"] = [1, raw_end]
                    note_prefix += (
                        f"[Raw event log opened as lines 1-{raw_end}. Continue with explicit "
                        "view_range values; do not reread the whole log.]\n"
                    )
                else:
                    bounded_end = min(view_line_limit, num_lines)
                    updates["view_range"] = [1, bounded_end]
                    if num_lines > view_line_limit:
                        note_prefix += (
                            f"[Whole-file view bounded to {view_line_limit} lines for the "
                            f"active context. Continue with view_range [{view_line_limit + 1}, "
                            f"{min(num_lines, view_line_limit * 2)}].]\n"
                        )

            if cmd == "str_replace" and getattr(action, "edits", None):
                hunks = list(getattr(action, "edits") or [])
                if not target.is_file():
                    return FileEditorObservation.from_text(
                        text=f"Path '{target}' does not exist.",
                        command="str_replace",
                        path=str(target),
                        is_error=True,
                    )
                file_content = self._inner.editor.read_file(target)
                norm_content = file_content.replace("\r\n", "\n")
                resolved_spans: list[tuple[int, int, str]] = []
                failures: list[str] = []
                for idx, hunk in enumerate(hunks, 1):
                    if not isinstance(hunk, dict):
                        failures.append(f"Hunk #{idx}: expected dict with old_str/new_str.")
                        continue
                    h_old = str(hunk.get("old_str") or "").replace("\r\n", "\n")
                    h_new = str(hunk.get("new_str") if hunk.get("new_str") is not None else "").replace("\r\n", "\n")
                    if not h_old:
                        failures.append(f"Hunk #{idx}: empty old_str.")
                        continue
                    if h_old == h_new:
                        failures.append(f"Hunk #{idx}: new_str and old_str are identical.")
                        continue
                    pos = norm_content.find(h_old)
                    if pos == -1:
                        ctx = _str_replace_mismatch_context(norm_content, h_old)
                        failures.append(f"Hunk #{idx}: old_str not found verbatim.\n{ctx}" if ctx else f"Hunk #{idx}: old_str not found verbatim.")
                        continue
                    second = norm_content.find(h_old, pos + 1)
                    if second != -1:
                        failures.append(f"Hunk #{idx}: old_str matched multiple locations (ensure it is unique).")
                        continue
                    resolved_spans.append((pos, pos + len(h_old), h_new))

                if not failures:
                    ordered = sorted(resolved_spans, key=lambda item: item[0])
                    for a, b in zip(ordered, ordered[1:]):
                        if a[1] > b[0]:
                            failures.append("Overlapping hunks detected in `edits`; merge neighboring hunks.")
                            break

                if failures:
                    return FileEditorObservation.from_text(
                        text="Atomic multi-edit aborted (no changes written):\n\n" + "\n\n".join(failures),
                        command="str_replace",
                        path=str(target),
                        is_error=True,
                    )

                updated = norm_content
                for start_off, end_off, repl in sorted(resolved_spans, key=lambda item: item[0], reverse=True):
                    updated = updated[:start_off] + repl + updated[end_off:]
                self._inner.editor._history_manager.add_history(target, file_content)
                self._inner.editor.write_file(target, updated)
                return FileEditorObservation.from_text(
                    text=f"Applied {len(resolved_spans)} atomic edit(s) to {target}.",
                    command="str_replace",
                    path=str(target),
                    prev_exist=True,
                    old_content=file_content,
                    new_content=updated,
                )

            norm_old = action.old_str
            norm_new = action.new_str
            if cmd == "str_replace":
                if norm_old is not None and "\r\n" in norm_old:
                    norm_old = norm_old.replace("\r\n", "\n")
                    updates["old_str"] = norm_old
                if norm_new is not None and "\r\n" in norm_new:
                    norm_new = norm_new.replace("\r\n", "\n")
                    updates["new_str"] = norm_new

            if cmd == "view" and target.is_file():
                try:
                    num_lines = self._inner.editor._count_lines(target)
                    selected_range = updates.get("view_range", action.view_range)
                    if selected_range:
                        start_line, end_line = int(selected_range[0]), int(selected_range[1])
                        if end_line == -1:
                            end_line = num_lines
                        elif end_line > num_lines:
                            end_line = num_lines
                            note_prefix += (
                                f"NOTE: We only show up to {num_lines} since there are only "
                                f"{num_lines} lines in this file.\n"
                            )
                            if end_line >= start_line >= 1:
                                cache_key = (str(target), start_line, end_line)
                                with self._cache_lock:
                                    cached_obs = self._view_cache.get(cache_key)
                                if cached_obs is not None:
                                    return cached_obs
                                full_text = self._inner.editor.read_file(
                                    target,
                                    start_line=start_line,
                                    end_line=end_line,
                                )
                                numbered = _format_numbered_lines(full_text.split("\n"), start_line)
                                if len(numbered) > view_char_limit:
                                    kept: list[str] = []
                                    kept_chars = 0
                                    for line in numbered.splitlines():
                                        if kept and kept_chars + len(line) + 1 > view_char_limit:
                                            break
                                        kept.append(line)
                                        kept_chars += len(line) + 1
                                    numbered = "\n".join(kept)
                                    shown_end = start_line + max(0, len(kept) - 1)
                                    note_prefix += (
                                        f"[Output character budget reached after line {shown_end}. "
                                        f"Continue with view_range [{shown_end + 1}, {end_line}].]\n"
                                    )
                                obs_out = FileEditorObservation.from_text(
                                    text=(
                                        note_prefix
                                        + f"Here's the result of running `cat -n` on {target}:\n"
                                        + numbered
                                    ),
                                    command="view",
                                    path=str(target),
                                    prev_exist=True,
                                )
                                with self._cache_lock:
                                    self._view_cache[cache_key] = obs_out
                                return obs_out

                    else:
                        full_text = self._inner.editor.read_file(target)
                        numbered = _format_numbered_lines(full_text.split("\n"), 1)
                        return FileEditorObservation.from_text(
                            text=(
                                note_prefix
                                + f"Here's the result of running `cat -n` on {target}:\n"
                                + numbered
                            ),
                            command="view",
                            path=str(target),
                            prev_exist=True,
                        )
                except UnicodeDecodeError:
                    pass

            resolved_action = action.model_copy(update=updates)
            obs = self._inner(resolved_action, conversation)
            obs_txt = _obs_text_value(obs)

            if cmd == "str_replace" and obs.is_error and "did not appear verbatim" in obs_txt and target.is_file():
                try:
                    file_content = self._inner.editor.read_file(target)
                    ctx = _str_replace_mismatch_context(file_content, norm_old or "")
                    if ctx:
                        return FileEditorObservation.from_text(
                            text=f"{obs_txt}\n\n{ctx}",
                            command="str_replace",
                            path=str(target),
                            is_error=True,
                        )
                except Exception:
                    pass

            if note_prefix:
                return FileEditorObservation.from_text(
                    text=note_prefix + obs_txt,
                    command=cmd,
                    path=str(target),
                    prev_exist=getattr(obs, "prev_exist", True),
                    old_content=getattr(obs, "old_content", None),
                    new_content=getattr(obs, "new_content", None),
                    is_error=bool(getattr(obs, "is_error", False)),
                )
            return obs
        except Exception as exc:
            return FileEditorObservation.from_text(
                text=str(exc),
                command=getattr(action, "command", "view"),
                path=str(getattr(action, "path", "") or ""),
                is_error=True,
            )


class SanctuaryFileEditorTool(FileEditorTool):
    """FileEditorTool accepting workspace-relative or absolute paths with self-resolving recovery."""

    name = "file_editor"

    def declared_resources(self, action: Action) -> DeclaredResources:
        if not isinstance(action, FileEditorAction):
            raise TypeError(f"Expected FileEditorAction, got {type(action).__name__}")
        raw = str(action.path or "").strip().strip('"').strip("'").replace("\\", "/")
        cand = Path(raw)
        if cand.is_absolute():
            resolved = cand.resolve()
        else:
            base = getattr(getattr(self, "executor", None), "_working_dir", None)
            resolved = ((base or Path.cwd()) / cand).resolve()
        return DeclaredResources(keys=(f"file:{resolved}",), declared=True)

    @classmethod
    def create(cls, conv_state: ConversationState) -> Sequence["SanctuaryFileEditorTool"]:
        working_dir = conv_state.workspace.working_dir
        if not os.path.isdir(working_dir):
            raise ValueError(f"working_dir '{working_dir}' is not a valid directory")
        executor = SanctuaryFileEditorExecutor(working_dir)
        base_tools = FileEditorTool.create(conv_state)
        base_desc = base_tools[0].description if base_tools else "File editor tool."
        return [
            cls(
                action_type=SanctuaryFileEditorAction,
                observation_type=FileEditorObservation,
                description=(
                    f"{base_desc}\n\n"
                    "Both workspace-relative paths and absolute paths are accepted. "
                    "For multi-site edits in one file, pass `edits=[{\"old_str\": ..., \"new_str\": ...}, ...]` to `str_replace`."
                ),
                annotations=ToolAnnotations(
                    title="file_editor",
                    readOnlyHint=False,
                    destructiveHint=True,
                    idempotentHint=False,
                    openWorldHint=False,
                ),
                executor=executor,
            )
        ]


class SanctuaryGrepExecutor(ToolExecutor[GrepAction, GrepObservation]):
    """Fast git-backed content search that honors .gitignore and skips binary/model weights."""

    def __init__(self, working_dir: str) -> None:
        self.working_dir = Path(working_dir).resolve()

    def __call__(self, action: GrepAction, conversation: Any = None) -> GrepObservation:
        try:
            if action.path:
                cand = Path(action.path)
                raw_target = cand.resolve() if cand.is_absolute() else (self.working_dir / cand).resolve()
            else:
                raw_target = self.working_dir
            if raw_target.is_file():
                cwd_dir = raw_target.parent
                path_spec = raw_target.name
                single_file_mode = True
            elif raw_target.is_dir():
                cwd_dir = raw_target
                path_spec = "."
                single_file_mode = False
            else:
                return GrepObservation.from_text(
                    text=_missing_search_path_hint(raw_target, self.working_dir),
                    matches=[],
                    pattern=action.pattern,
                    search_path=str(raw_target),
                    include_pattern=action.include,
                    is_error=True,
                )

            clean_pat = str(action.pattern or "")
            if not clean_pat:
                return GrepObservation.from_text(
                    text="Invalid regex pattern: empty pattern",
                    matches=[],
                    pattern=clean_pat,
                    search_path=str(raw_target),
                    include_pattern=action.include,
                    is_error=True,
                )

            try:
                from sanctuary.tools import tools as tools_mod

                sess_id = tools_mod.current_session_id.get()
            except Exception:
                sess_id = None

            if _is_git_worktree(str(cwd_dir)):
                git_args = ["grep", "-H", "-n", "-E", "-I", "-i", "--untracked", "-e", clean_pat, "--", path_spec]
            else:
                git_args = [
                    "grep",
                    "--no-index",
                    "-H",
                    "-n",
                    "-E",
                    "-I",
                    "-i",
                    "-e",
                    clean_pat,
                    "--",
                    path_spec,
                ]
                if not single_file_mode:
                    git_args.extend(f":(exclude){d}" for d in sorted(_SKIP_SEARCH_DIRS))

            rc, stdout, stderr = _run_bounded_git(git_args, cwd=str(cwd_dir), session_id=sess_id)
            if rc not in (0, 1):
                return GrepObservation.from_text(
                    text=(stderr.strip() or f"grep failed (code {rc})"),
                    matches=[],
                    pattern=clean_pat,
                    search_path=str(raw_target),
                    include_pattern=action.include,
                    is_error=True,
                )

            mtimes: dict[str, float] = {}
            match_counts: dict[str, int] = {}
            snippets_by_file: dict[str, list[str]] = {}
            for raw_line in stdout.splitlines():
                parts = raw_line.split(":", 2)
                if len(parts) < 3 or not parts[1].isdigit():
                    continue
                rel_posix = parts[0].strip().replace("\\", "/")
                while rel_posix.startswith("./"):
                    rel_posix = rel_posix[2:]
                if not rel_posix:
                    continue
                if not single_file_mode:
                    if any(part.startswith(".") and part not in (".agents", ".github") for part in rel_posix.split("/")):
                        continue
                    if action.include and not _matches_glob_pattern(rel_posix, action.include):
                        continue
                abs_path = str((cwd_dir / rel_posix).resolve())
                if abs_path not in mtimes:
                    if not os.path.isfile(abs_path):
                        continue
                    try:
                        mtimes[abs_path] = os.path.getmtime(abs_path)
                    except OSError:
                        mtimes[abs_path] = float("-inf")
                    match_counts[abs_path] = 0
                    snippets_by_file[abs_path] = []
                match_counts[abs_path] += 1
                file_snips = snippets_by_file[abs_path]
                raw_code = parts[2].strip()
                is_def = any(raw_code.startswith(pref) for pref in _OUTLINE_PREFIXES)
                preview = raw_code[:200]
                formatted = f"  L{parts[1]} [DEF]: {preview}" if is_def else f"  L{parts[1]}: {preview}"
                if is_def:
                    if len(file_snips) < 25:
                        file_snips.insert(0, formatted)
                    else:
                        file_snips.pop()
                        file_snips.insert(0, formatted)
                elif len(file_snips) < 25:
                    file_snips.append(formatted)

            if len(mtimes) <= 40:
                scored = sorted(
                    ((match_counts[p], mtime, p) for p, mtime in mtimes.items()),
                    key=lambda item: (item[0], item[1]),
                    reverse=True,
                )
                matches = [p for _, _, p in scored[:_MAX_SEARCH_MATCHES]]
            else:
                scored = sorted(
                    ((mtime, p) for p, mtime in mtimes.items()),
                    key=lambda item: item[0],
                    reverse=True,
                )
                matches = [p for _, p in scored[:_MAX_SEARCH_MATCHES]]
            truncated = len(scored) > _MAX_SEARCH_MATCHES

            include_info = f" (filtered by '{action.include}')" if action.include else ""
            if not matches:
                out = f"No files found containing pattern '{clean_pat}' in '{raw_target}'{include_info}"
            else:
                lines = [f"Found {len(matches)} file(s) containing pattern '{clean_pat}' in '{raw_target}'{include_info}:"]
                for idx, abs_path in enumerate(matches):
                    lines.append(abs_path)
                    if idx < 40:
                        lines.extend(snippets_by_file.get(abs_path, ()))
                out = "\n".join(lines)
                if truncated:
                    out += "\n\n[Results truncated to first 100 files. Consider using a more specific pattern.]"

            return GrepObservation.from_text(
                text=out,
                matches=matches,
                pattern=clean_pat,
                search_path=str(raw_target),
                include_pattern=action.include,
                truncated=truncated,
            )
        except Exception as exc:
            return GrepObservation.from_text(
                text=str(exc),
                matches=[],
                pattern=str(getattr(action, "pattern", "") or ""),
                search_path=str(self.working_dir),
                include_pattern=getattr(action, "include", None),
                is_error=True,
            )


class SanctuaryGrepTool(GrepTool):
    """OpenHands GrepTool backed by bounded git grep."""

    name = "grep"

    def declared_resources(self, action: Action) -> DeclaredResources:
        if not isinstance(action, GrepAction):
            raise TypeError(f"Expected GrepAction, got {type(action).__name__}")
        return DeclaredResources(keys=(), declared=True)

    @classmethod
    def create(cls, conv_state: ConversationState) -> Sequence["SanctuaryGrepTool"]:
        working_dir = conv_state.workspace.working_dir
        if not os.path.isdir(working_dir):
            raise ValueError(f"working_dir '{working_dir}' is not a valid directory")
        return [
            cls(
                description=(
                    "Fast git-aware content search tool.\n"
                    f"Your current working directory is: {working_dir}"
                ),
                action_type=GrepAction,
                observation_type=GrepObservation,
                annotations=ToolAnnotations(
                    title="grep",
                    readOnlyHint=True,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=False,
                ),
                executor=SanctuaryGrepExecutor(working_dir),
            )
        ]


class SanctuaryGlobExecutor(ToolExecutor[GlobAction, GlobObservation]):
    """Fast git-ls-files / pruned-walk globbing that never calls os.chdir()."""

    def __init__(self, working_dir: str) -> None:
        self.working_dir = Path(working_dir).resolve()

    def __call__(self, action: GlobAction, conversation: Any = None) -> GlobObservation:
        try:
            original_pattern = str(action.pattern or "")
            if action.path:
                cand = Path(action.path)
                search_path = cand.resolve() if cand.is_absolute() else (self.working_dir / cand).resolve()
                pattern = original_pattern
            else:
                extracted_path, pattern = GlobExecutor._extract_search_path_from_pattern(original_pattern)
                search_path = extracted_path if extracted_path is not None else self.working_dir

            if not search_path.is_dir():
                return GlobObservation.from_text(
                    text=_missing_search_path_hint(search_path, self.working_dir),
                    files=[],
                    pattern=original_pattern,
                    search_path=str(search_path),
                    is_error=True,
                )

            try:
                from sanctuary.tools import tools as tools_mod

                sess_id = tools_mod.current_session_id.get()
            except Exception:
                sess_id = None

            if _is_git_worktree(str(search_path)):
                rc, stdout, stderr = _run_bounded_git(
                    ["ls-files", "--cached", "--others", "--exclude-standard"],
                    cwd=str(search_path),
                    session_id=sess_id,
                )
                if rc < 0:
                    return GlobObservation.from_text(
                        text=(stderr.strip() or f"glob failed (code {rc})"),
                        files=[],
                        pattern=original_pattern,
                        search_path=str(search_path),
                        is_error=True,
                    )
                rel_candidates = [
                    ln.strip().replace("\\", "/").lstrip("./")
                    for ln in stdout.splitlines()
                    if ln.strip()
                ]
            else:
                rel_candidates = []
                for root, dirs, files in os.walk(search_path):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_SEARCH_DIRS]
                    for fname in files:
                        full = Path(root) / fname
                        try:
                            rel_candidates.append(full.relative_to(search_path).as_posix())
                        except ValueError:
                            continue

            allow_dot = pattern.startswith(".") or "/." in pattern
            scored: list[tuple[float, str]] = []
            seen_abs: set[str] = set()
            for rel_posix in rel_candidates:
                if not allow_dot and any(seg.startswith(".") for seg in rel_posix.split("/")):
                    continue
                if not _matches_glob_pattern(rel_posix, pattern):
                    continue
                abs_path = str((search_path / rel_posix).resolve())
                if abs_path in seen_abs or not os.path.isfile(abs_path):
                    continue
                seen_abs.add(abs_path)
                try:
                    mtime = os.path.getmtime(abs_path)
                except OSError:
                    mtime = float("-inf")
                scored.append((mtime, abs_path))

            scored.sort(key=lambda item: item[0], reverse=True)
            truncated = len(scored) > _MAX_SEARCH_MATCHES
            files = [p for _, p in scored[:_MAX_SEARCH_MATCHES]]

            if not files:
                content = f"No files found matching pattern '{original_pattern}' in directory '{search_path}'"
            else:
                content = f"Found {len(files)} file(s) matching pattern '{original_pattern}' in '{search_path}':\n" + "\n".join(files)
                if truncated:
                    content += "\n\n[Results truncated to first 100 files. Consider using a more specific pattern.]"

            return GlobObservation.from_text(
                text=content,
                files=files,
                pattern=original_pattern,
                search_path=str(search_path),
                truncated=truncated,
            )
        except Exception as exc:
            return GlobObservation.from_text(
                text=str(exc),
                files=[],
                pattern=str(getattr(action, "pattern", "") or ""),
                search_path=str(self.working_dir),
                is_error=True,
            )


class SanctuaryGlobTool(GlobTool):
    """OpenHands GlobTool backed by bounded git ls-files / pruned walk."""

    name = "glob"

    def declared_resources(self, action: Action) -> DeclaredResources:
        if not isinstance(action, GlobAction):
            raise TypeError(f"Expected GlobAction, got {type(action).__name__}")
        return DeclaredResources(keys=(), declared=True)

    @classmethod
    def create(cls, conv_state: ConversationState) -> Sequence["SanctuaryGlobTool"]:
        working_dir = conv_state.workspace.working_dir
        if not os.path.isdir(working_dir):
            raise ValueError(f"working_dir '{working_dir}' is not a valid directory")
        return [
            cls(
                description=(
                    "Fast git-aware file pattern matching tool.\n"
                    f"Your current working directory is: {working_dir}"
                ),
                action_type=GlobAction,
                observation_type=GlobObservation,
                annotations=ToolAnnotations(
                    title="glob",
                    readOnlyHint=True,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=False,
                ),
                executor=SanctuaryGlobExecutor(working_dir),
            )
        ]


# --- Sanctuary in-process research & plan tools registered with OpenHands ---


def _make_function_tool(
    tool_name: str,
    class_prefix: str,
    description: str,
    fields: dict[str, tuple[Any, Any]],
    invoke: Callable[[Any], str],
    *,
    open_world: bool = False,
    read_only: bool = True,
    error_prefixes: tuple[str, ...] = ("Error:",),
) -> type[ToolDefinition[Any, Any]]:
    """Build an OpenHands ToolDefinition + Action/Observation/Executor from a field spec and callable."""
    act_cls = create_model(f"{class_prefix}Action", __base__=Action, **fields)
    obs_cls = create_model(f"{class_prefix}Observation", __base__=Observation)

    class _FnExecutor(ToolExecutor[Any, Any]):
        def __call__(self, action: Any, conversation: Any = None) -> Any:
            out = str(invoke(action) or "")
            return obs_cls.from_text(out, is_error=out.startswith(error_prefixes))

    def _create(cls: Any, conv_state: ConversationState, **params: Any) -> Sequence[Any]:
        return [
            cls(
                action_type=act_cls,
                observation_type=obs_cls,
                description=description,
                annotations=ToolAnnotations(readOnlyHint=read_only, openWorldHint=open_world),
                executor=_FnExecutor(),
            )
        ]

    return type(
        f"{class_prefix}Tool",
        (ToolDefinition,),
        {"__module__": __name__, "name": tool_name, "create": classmethod(_create)},
    )


def _call_tools_fn(attr: str, *args: Any, **kwargs: Any) -> str:
    from sanctuary.tools import tools as tools_mod

    target = getattr(tools_mod, attr)
    fn = getattr(target, "__wrapped__", target)
    return str(fn(*args, **kwargs) or "")


def _invoke_add_journal_entry(action: Any) -> str:
    from sanctuary.tools import tools as tools_mod

    runner = tools_mod.current_runner.get()
    sess_id = tools_mod.current_session_id.get()
    speaker_id = tools_mod.current_speaker_id.get()
    group_meta = getattr(runner, "sessions_group_meta", {}).get(sess_id) if runner else None
    if group_meta and speaker_id and speaker_id != group_meta.get("host_id"):
        return "Error: Journal logging is reserved for the Host program during Group Sessions."
    return _call_tools_fn("add_journal_entry", action.keyphrases, action.content)


WebSearchTool = _make_function_tool(
    "web_search",
    "WebSearch",
    "Search the web for documentation, API limits, or current information.",
    {"query": (str, Field(description="Search query for web documentation or facts."))},
    lambda a: _call_tools_fn("web_search", a.query),
    open_world=True,
)

ReadWebpageTool = _make_function_tool(
    "read_webpage",
    "ReadWebpage",
    "Fetch and extract readable Markdown from a URL.",
    {"url": (str, Field(description="HTTP or HTTPS URL to fetch and extract readable Markdown from."))},
    lambda a: _call_tools_fn("read_webpage", a.url),
    open_world=True,
)

HttpProbeTool = _make_function_tool(
    "http_probe",
    "HttpProbe",
    "Send one unauthenticated GET/HEAD/OPTIONS request and return HTTP status, headers, and body.",
    {
        "url": (str, Field(description="HTTP or HTTPS URL to probe.")),
        "method": (str, Field(default="GET", description="GET (default), HEAD, or OPTIONS.")),
        "headers": (dict[str, str] | None, Field(default=None, description="Optional non-credential headers.")),
    },
    lambda a: __import__("sanctuary.tools.coding_tools", fromlist=["http_probe"]).http_probe(
        a.url, method=a.method, headers=a.headers
    ),
    open_world=True,
)

UpdatePlanStepTool = _make_function_tool(
    "update_plan_step",
    "UpdatePlanStep",
    "Update the status of a numbered step in the active persisted implementation plan.",
    {
        "step": (int, Field(description="1-based step number from # ACTIVE IMPLEMENTATION PLAN (or 0 for all).")),
        "status": (str, Field(description="One of: in_progress, done, skipped, pending, clear.")),
        "note": (str, Field(default="", description="Optional brief summary of what changed or passed.")),
    },
    lambda a: __import__("sanctuary.tools.coding_tools", fromlist=["update_plan_step"]).update_plan_step(
        a.step, a.status, a.note
    ),
)

OpenInBrowserTool = _make_function_tool(
    "open_in_browser",
    "OpenInBrowser",
    "Open an HTTP/HTTPS URL directly in the user's Sanctuary Browser tab.",
    {
        "url": (str, Field(description="HTTP or HTTPS URL to open in Sanctuary Browser.")),
        "split": (bool, Field(default=False, description="Open beside the active tab in split view.")),
    },
    lambda a: _call_tools_fn("open_in_browser", a.url, split=a.split),
    open_world=True,
)

BrowserActionTool = _make_function_tool(
    "browser_action",
    "BrowserAction",
    "Inspect or interact with live tabs in Sanctuary Browser.",
    {
        "action": (str, Field(default="snapshot", description="list_tabs, snapshot, read, open, navigate, back, forward, close_tab, click, type, select, press, scroll, or wait_text.")),
        "url": (str, Field(default="", description="URL or search query for open/navigate.")),
        "ref": (str, Field(default="", description="Element ref like 'e12' from snapshot for click/type/select.")),
        "text": (str, Field(default="", description="Text to type, select, or wait for.")),
        "tab_id": (str, Field(default="", description="Optional target tab ID.")),
        "direction": (str, Field(default="down", description="Scroll direction: down or up.")),
        "key": (str, Field(default="", description="Keyboard key for press (e.g. Enter, Escape).")),
        "clear": (bool, Field(default=True, description="Clear input before typing.")),
        "split": (bool, Field(default=False, description="Open in split view.")),
        "new_tab": (bool, Field(default=False, description="Open in a new tab.")),
    },
    lambda a: _call_tools_fn(
        "browser_action",
        action=a.action,
        url=a.url,
        ref=a.ref,
        text=a.text,
        tab_id=a.tab_id,
        direction=a.direction,
        key=a.key,
        clear=a.clear,
        split=a.split,
        new_tab=a.new_tab,
    ),
    open_world=True,
    error_prefixes=("Error:", "Browser Error"),
)

GenerateLocalImageTool = _make_function_tool(
    "generate_local_image",
    "GenerateLocalImage",
    "Generate character portrait image(s) using local ComfyUI (strictly for Program character portraits).",
    {
        "prompt": (str, Field(description="Comma-separated visual tags describing the character, outfit, lighting, and pose.")),
        "count": (int, Field(default=2, description="Number of portraits to generate (1 or 2).")),
    },
    lambda a: _call_tools_fn("generate_local_image", prompt=a.prompt, count=a.count),
    error_prefixes=("Error",),
)

GenerateV1ImageTool = _make_function_tool(
    "generate_v1_image",
    "GenerateV1Image",
    (
        "Generate a general non-portrait image (illustration, diagram, scene, or asset) via `/v1/images/generations`. "
        "Never use for Program character self-portraits (use `generate_local_image` for character portraits)."
    ),
    {
        "prompt": (str, Field(description="Visual description of the general illustration, diagram, landscape, or asset to generate.")),
        "size": (str, Field(default="1024x1024", description="Image dimensions: 512x512, 768x768, 1024x1024, 1024x768, or 768x1024.")),
        "model": (str, Field(default="", description="Optional /v1 image model override (blank = endpoint default such as regolo/qwen-image).")),
    },
    lambda a: _call_tools_fn("generate_v1_image", prompt=a.prompt, size=a.size, model=a.model),
    open_world=True,
    error_prefixes=("Error",),
)

ApplyComfyWorkflowTool = _make_function_tool(
    "apply_comfy_workflow",
    "ApplyComfyWorkflow",
    "Run a ComfyUI workflow template JSON with parameter replacements.",
    {
        "workflow_path": (str, Field(description="Path to the ComfyUI workflow JSON file.")),
        "parameters": (dict[str, Any], Field(default_factory=dict, description="Placeholder key/value replacements.")),
        "save_path": (str, Field(description="Destination path for the generated image.")),
    },
    lambda a: _call_tools_fn("apply_comfy_workflow", a.workflow_path, a.parameters, a.save_path),
    error_prefixes=("Error",),
)

AddQuestTool = _make_function_tool(
    "add_quest",
    "AddQuest",
    "Create a quest, reminder, or recurring scheduled automation in the user's quest log.",
    {
        "title": (str, Field(description="Short title of the quest or scheduled reminder.")),
        "notes": (str, Field(description="Objectives separated by newlines or commas.")),
        "due": (str, Field(default="", description="Optional ISO 8601 local date/time YYYY-MM-DDTHH:MM.")),
        "location": (str, Field(default="", description="Optional location.")),
        "reminder_minutes": (int, Field(default=15, description="Alert lead time in minutes.")),
        "recurrence": (str, Field(default="", description="Optional schedule: hourly, daily, weekly, or 5-field cron.")),
        "auto_prompt": (str, Field(default="", description="Optional self-contained prompt to execute automatically when due.")),
    },
    lambda a: _call_tools_fn(
        "add_quest",
        title=a.title,
        notes=a.notes,
        due=a.due or None,
        location=a.location,
        reminder_minutes=a.reminder_minutes,
        recurrence=a.recurrence,
        auto_prompt=a.auto_prompt,
    ),
    error_prefixes=("Error",),
)

AddJournalEntryTool = _make_function_tool(
    "add_journal_entry",
    "AddJournalEntry",
    "Record a permanent biographical fact or major milestone in the program's memory journal.",
    {
        "keyphrases": (str, Field(description="2-4 comma-separated search keywords for this memory.")),
        "content": (str, Field(description="Permanent biographical fact or milestone (<= 300 chars).")),
    },
    _invoke_add_journal_entry,
    error_prefixes=("Error",),
)

SearchMusicTool = _make_function_tool(
    "search_music",
    "SearchMusic",
    "Search for music, deep cuts, and obscure recordings via MusicBrainz and crate-digging.",
    {
        "query": (str, Field(description="Artist, track, album, mood, or genre query.")),
        "mode": (str, Field(default="deep_cuts", description="Discovery mode: deep_cuts, kexp, theme_time, bandcamp, or artist.")),
    },
    lambda a: _call_tools_fn("search_music", a.query, mode=a.mode),
    open_world=True,
    error_prefixes=("Error",),
)

TuneFeedAlgorithmTool = _make_function_tool(
    "tune_feed_algorithm",
    "TuneFeedAlgorithm",
    "Inspect, update, or reset the user's declarative local social feed discovery profile.",
    {
        "action": (str, Field(default="update", description="get, update, or reset.")),
        "discovery_channels": (list[str] | None, Field(default=None, description="Replace discovery channels/hashtags/feeds.")),
        "discovery_instances": (list[str] | None, Field(default=None, description="Replace trusted Mastodon/Lemmy domains.")),
        "add_discovery_channels": (list[str] | None, Field(default=None, description="Add discovery channels.")),
        "add_discovery_instances": (list[str] | None, Field(default=None, description="Add trusted domains.")),
        "remove_sources": (list[str] | None, Field(default=None, description="Sources to remove.")),
    },
    lambda a: _call_tools_fn(
        "tune_feed_algorithm",
        action=a.action,
        discovery_channels=a.discovery_channels,
        discovery_instances=a.discovery_instances,
        add_discovery_channels=a.add_discovery_channels,
        add_discovery_instances=a.add_discovery_instances,
        remove_sources=a.remove_sources,
    ),
)


_OASIS_CLI_READONLY_SUBCMDS = frozenset({
    "-h",
    "--help",
    "perceive",
    "inspect",
    "inspect-glb",
    "inspect_glb",
    "list-forms",
    "list_forms",
    "validate",
    "simulate",
    "headless-smoke",
    "headless_smoke",
    "audit-pools",
    "audit_pools",
    "modeling-status",
    "modeling_status",
})

_HARNESS_LOG_PATH = str(SANCTUARY_DATA_DIR / "logs" / "sanctuary_harness.log")
_HARNESS_LOG_MAX_BYTES = 1024 * 1024
_HARNESS_LOG_BACKUPS = 3
_HARNESS_LOG_LOCK = threading.Lock()
_OASIS_MCP_KEYWORDS: tuple[str, ...] = (
    "blender",
    "mesh",
    ".glb",
    "glb",
    "gltf",
    "sculpt",
    "bake",
    "pbr",
    "texture",
    "uv ",
    "rig",
    "skeleton",
    "terrain",
    "trellis",
    "3d",
    "prefab",
    "cell_glb",
    "forged",
    "override_mesh",
    "bake_pbr",
)


def _needs_oasis_mcp(query: str) -> bool:
    """Return True only when the task touches 3D/Blender/modeling assets (zero regex)."""
    low = (query or "").lower()
    return any(kw in low for kw in _OASIS_MCP_KEYWORDS)


def _resolve_oasis_mcp_config() -> dict[str, dict[str, Any]]:
    """Return reachable Oasis 3D HTTP MCP servers for both Local and /v1 OpenHands coding runs."""
    try:
        from oasis.modeling_bridge import get_active_mcp_servers

        return get_active_mcp_servers(timeout_s=0.15)
    except Exception:
        return {}


def _invoke_oasis_body(action: Any) -> str:
    try:
        from oasis import cli as oasis_cli

        cmd = str(action.command or "perceive").strip().lower()
        if cmd == "perceive":
            data = oasis_cli.perceive_actor(actor_id=action.actor_id, cell_id=action.cell_id)
        elif cmd == "act":
            data = oasis_cli.act_actor(
                action.intent_action,
                actor_id=action.actor_id,
                target_pos=action.target_pos,
                target_id=action.target_id,
                intensity=action.intensity,
                text=action.text,
            )
        else:
            return f"Error: Unknown oasis_body command '{cmd}' (expected 'perceive' or 'act')."
        return json.dumps(data, separators=(",", ":"))
    except Exception as exc:
        return f"Error: {exc}"


OasisBodyTool = _make_function_tool(
    "oasis_body",
    "OasisBody",
    "Perceive or move Sebile's 3D body inside the Oasis Sanctuary cell (`perceive` or `act`).",
    {
        "command": (str, Field(default="perceive", description="perceive or act.")),
        "actor_id": (str, Field(default="sebile_01", description="Actor ref_id (e.g. sebile_01).")),
        "cell_id": (str, Field(default="sanctuary:cell_sanctuary_pool", description="Target cell EditorID.")),
        "intent_action": (str, Field(default="idle", description="For command='act': idle, move_to, sit_by_pool, wade_in_pool, approach_actor, look_at, pulse_field, gesture, speak.")),
        "target_pos": (list[float] | None, Field(default=None, description="Target [x, y, z] for move_to.")),
        "target_id": (str, Field(default=None, description="Target actor/ref id for approach_actor or look_at.")),
        "intensity": (float | None, Field(default=None, description="Exotic field pulse intensity for pulse_field.")),
        "text": (str | None, Field(default=None, description="Speech text or gesture kind.")),
    },
    _invoke_oasis_body,
)


_ASSISTANT_SKILL_TOOL_MAP: dict[str, tuple[str, ...]] = {
    "web_browsing": ("web_search", "read_webpage", "http_probe", "open_in_browser", "browser_action"),
    "portrait_generation": ("generate_local_image", "apply_comfy_workflow"),
    "quest_system": ("add_quest",),
    "log_journaling": ("add_journal_entry",),
    "music_discovery": ("search_music", "read_webpage"),
    "feed_tuning": ("tune_feed_algorithm",),
    "oasis-embodiment": ("oasis_body",),
}


def _build_assistant_tools(matched_skills: Sequence[str] = (), active_story_mode: bool = False) -> list[Tool]:
    """Select OpenHands tools for `tool_band='assistant'` scoped by matched skills."""
    if active_story_mode:
        return [
            Tool(name=GenerateLocalImageTool.name),
            Tool(name=ApplyComfyWorkflowTool.name),
            Tool(name=AddJournalEntryTool.name),
        ]

    names: list[str] = []
    for skill in matched_skills or ():
        for t_name in _ASSISTANT_SKILL_TOOL_MAP.get(str(skill).strip(), ()):
            if t_name not in names:
                names.append(t_name)
    return [Tool(name=n) for n in names]


_TOOLS_REGISTERED = False
_REG_LOCK = threading.Lock()


def _compact_non_native_tool_prefix(tools: list[dict[str, Any]]) -> str:
    names = {
        str((tool.get("function") or {}).get("name") or "")
        for tool in tools
        if isinstance(tool, dict)
    }
    if "terminal" in names:
        example = (
            "ACTION EXAMPLE (copy this shape, replace values):\n"
            "<function=terminal>\n"
            "<parameter=command>pwd</parameter>\n"
            "</function>\n"
        )
    elif "file_editor" in names:
        example = (
            "ACTION EXAMPLE (copy this shape, replace values):\n"
            "<function=file_editor>\n"
            "<parameter=command>view</parameter>\n"
            "<parameter=path>AGENTS.md</parameter>\n"
            "</function>\n"
        )
    else:
        example = ""
    return (
        "LOCAL TOOL PROTOCOL (MANDATORY). Emit exactly one XML function block and nothing else "
        "when a tool is needed. Do not emit JSON tool_calls, markdown fences, prose before a call, "
        "analysis after a call, <tool_call>, or a guessed function name. Stop after </function>. "
        "The only exceptions before the function block are an optional `RESUME: ... NEXT: ...` line "
        "followed by your `Intent <Letter>: <short vow>.` line.\n"
        + example
        + "COMPLETION EXAMPLE (required after the work is verified):\n"
        "<function=finish>\n"
        "<parameter=message>Completed work and verification summary.</parameter>\n"
        "</function>\n"
    )


def register_sanctuary_openhands_tools() -> None:
    """Register GitBashTerminalTool (`terminal`), bounded `grep`/`glob`, and Sanctuary web/plan/assistant tools."""
    global _TOOLS_REGISTERED
    with _REG_LOCK:
        if _TOOLS_REGISTERED:
            return
        import openhands.sdk.llm.mixins.fn_call_converter as _fcc

        _fcc.IN_CONTEXT_LEARNING_EXAMPLE_PREFIX = _compact_non_native_tool_prefix
        _fcc.IN_CONTEXT_LEARNING_EXAMPLE_SUFFIX = (
            "\nEmit one function call and no text after </function>. "
            "If no function is needed, answer normally.\n"
        )
        # Ensure built-in OpenHands tool modules are imported before overriding `terminal`/`grep`/`glob`
        _ = (
            FileEditorTool.name,
            GrepTool.name,
            GlobTool.name,
            TaskTrackerTool.name,
            AskUserTool.name,
            TaskToolSet.name,
        )
        register_tool(FileEditorTool.name, SanctuaryFileEditorTool)
        register_tool(TerminalTool.name, GitBashTerminalTool)
        register_tool(GrepTool.name, SanctuaryGrepTool)
        register_tool(GlobTool.name, SanctuaryGlobTool)
        register_tool(WebSearchTool.name, WebSearchTool)
        register_tool(ReadWebpageTool.name, ReadWebpageTool)
        register_tool(HttpProbeTool.name, HttpProbeTool)
        register_tool(UpdatePlanStepTool.name, UpdatePlanStepTool)
        register_tool(OpenInBrowserTool.name, OpenInBrowserTool)
        register_tool(BrowserActionTool.name, BrowserActionTool)
        register_tool(GenerateLocalImageTool.name, GenerateLocalImageTool)
        register_tool(GenerateV1ImageTool.name, GenerateV1ImageTool)
        register_tool(ApplyComfyWorkflowTool.name, ApplyComfyWorkflowTool)
        register_tool(AddQuestTool.name, AddQuestTool)
        register_tool(AddJournalEntryTool.name, AddJournalEntryTool)
        register_tool(SearchMusicTool.name, SearchMusicTool)
        register_tool(TuneFeedAlgorithmTool.name, TuneFeedAlgorithmTool)
        register_tool(OasisBodyTool.name, OasisBodyTool)
        _TOOLS_REGISTERED = True


# --- Model & Config Resolution ---


def _read_project_settings(settings_path: str | None = None) -> dict[str, Any]:
    path = settings_path or _PROJECT_SETTINGS_PATH
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_openhands_model(model: str | None = None, settings_path: str | None = None) -> tuple[str, str]:
    """Resolve model alias/name into `(raw_model_id, litellm_model_id)`."""
    candidate = (model or "").strip()
    if not candidate or candidate.lower() in ("auto", "default"):
        settings = _read_project_settings(settings_path)
        candidate = (
            str(settings.get("openhands_model") or "").strip()
            or os.getenv("OPENHANDS_MODEL", "").strip()
            or DEFAULT_OPENHANDS_MODEL
        )

    lower = candidate.lower()
    if lower in MODEL_ALIASES:
        raw = MODEL_ALIASES[lower]
        return raw, f"openai/{raw}"

    for prefix in ("openai/", "ollama/", "litellm_proxy/", "anthropic/"):
        if lower.startswith(prefix):
            raw = candidate[len(prefix) :].strip() or DEFAULT_OPENHANDS_MODEL
            alias_hit = MODEL_ALIASES.get(raw.lower())
            if alias_hit:
                return alias_hit, f"{prefix}{alias_hit}"
            return raw, candidate

    return candidate, f"openai/{candidate}"


def _local_openai_base_url() -> str:
    raw = (os.getenv("LOCAL_SERVER_URL") or LOCAL_SERVER_URL or "http://127.0.0.1:1234/v1/chat/completions").strip()
    if raw.endswith("/chat/completions"):
        raw = raw[: -len("/chat/completions")]
    if not raw.rstrip("/").endswith("/v1"):
        raw = raw.rstrip("/") + "/v1"
    return raw.rstrip("/")


def _is_quota_error_text(text: str) -> bool:
    low = (text or "").lower()
    return any(
        tok in low
        for tok in (
            "402",
            "payment required",
            "insufficient_quota",
            "insufficient credits",
            "out of credits",
            "quota exceeded",
            "budgetexceeded",
            "budget has been exceeded",
            "exceededbudget",
            "max_budget",
            "key budget",
            "team budget",
        )
    )


_HTTP_STATUS_FAILURE_TOKENS = (
    "status_code=401",
    "status_code=403",
    "status_code=404",
    "status_code=500",
    "status_code=502",
    "status_code=503",
    "status_code=504",
    "http 401",
    "http 403",
    "http 404",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
)
_OFFLINE_ERROR_TOKENS = (
    "apiconnectionerror",
    "connectionerror",
    "nameresolutionerror",
    "failed to establish a new connection",
    "temporary failure in name resolution",
    "getaddrinfo failed",
    "network is unreachable",
    "no route to host",
    "endpoint unreachable",
)


def _is_offline_connection_error_text(text: str) -> bool:
    low = (text or "").lower()
    if any(tok in low for tok in _HTTP_STATUS_FAILURE_TOKENS):
        return False
    return any(tok in low for tok in _OFFLINE_ERROR_TOKENS)


def _is_cloud_baton_downshift_error(text: str) -> bool:
    """Return True when a Cloud gear error should be served by the existing local model.

    Auth failures (`401`/`403`) fail loud so invalid/expired Cloud API keys are never masked.
    """
    if _is_quota_error_text(text):
        return True
    low = str(text or "").lower()
    if ("status_code=500" in low or "http 500" in low or "connection error." in low) and "internal server error" not in low:
        return True
    low = str(text or "").lower()
    if _is_offline_connection_error_text(text):
        v1_client.mark_endpoint_unreachable()
        return True
    return False


_OPENHANDS_LLM_TIMEOUT_SECONDS = int(os.getenv("SANCTUARY_LLM_TIMEOUT_FAST", "90"))
_OPENHANDS_DEEP_LLM_TIMEOUT_SECONDS = int(os.getenv("SANCTUARY_LLM_TIMEOUT_DEEP", "180"))
_OPENHANDS_LLM_NUM_RETRIES = int(os.getenv("SANCTUARY_LLM_NUM_RETRIES", "2"))
_OPENHANDS_LLM_RETRY_MULTIPLIER = float(os.getenv("SANCTUARY_LLM_RETRY_MULTIPLIER", "2.0"))
_OPENHANDS_LLM_RETRY_MIN_WAIT = float(os.getenv("SANCTUARY_LLM_RETRY_MIN_WAIT", "1.0"))
_OPENHANDS_LLM_RETRY_MAX_WAIT = float(os.getenv("SANCTUARY_LLM_RETRY_MAX_WAIT", "30.0"))
_TRANSIENT_RETRY_DELAYS: tuple[float, ...] = (5.0, 12.0, 25.0)
_TRANSIENT_LLM_TOKENS = (
    "badgatewayerror",
    "serviceunavailableerror",
    "apitimeouterror",
    "internalservererror",
    "ratelimiterror",
    "timeout",
    "502",
    "503",
    "504",
    "529",
    "408",
    "429",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "timed out",
)
_TIMEOUT_LLM_TOKENS = (
    "apitimeouterror",
    "readtimeout",
    "gateway timeout",
    "timed out",
    "timeout",
    "408",
    "504",
)


def _is_transient_llm_error(err: Any) -> bool:
    """Return True for transient upstream HTTP/timeout errors worth retrying cleanly."""
    if err is None:
        return False
    cls_name = type(err).__name__.lower() if not isinstance(err, str) else ""
    text = f"{cls_name} {err}".lower()
    if _is_quota_error_text(text) or any(
        token in text
        for token in (
            "internalservererror",
            "connection error.",
            "status_code=401",
            "status_code=403",
            "status_code=500",
            "http 401",
            "http 403",
            "http 500",
        )
    ):
        return False
    return any(tok in text for tok in _TRANSIENT_LLM_TOKENS)


def _is_timeout_llm_error(err: Any) -> bool:
    """Return True when an upstream LLM failure is a request/read/gateway timeout."""
    if err is None:
        return False
    cls_name = type(err).__name__.lower() if not isinstance(err, str) else ""
    text = f"{cls_name} {err}".lower()
    return any(tok in text for tok in _TIMEOUT_LLM_TOKENS)


def _is_context_overflow_error(err: Any) -> bool:
    if err is None:
        return False
    text = f"{type(err).__name__ if not isinstance(err, str) else ''} {err}".lower()
    return any(
        token in text
        for token in (
            "context length",
            "context window",
            "too many tokens",
            "maximum input",
            "prompt is too long",
            "request too large",
            "maxbudgetreached",
        )
    )


def _format_partial_progress_on_error(
    exc: Exception,
    recorded_pairs: list[dict[str, Any]],
    *,
    has_mutated_files: bool,
) -> str:
    """Summarize completed tool calls and edited files when an upstream LLM error exhausts retries."""
    calls = [p for p in recorded_pairs if isinstance(p, dict) and p.get("type") == "call"]
    edited_files: list[str] = []
    seen_files: set[str] = set()
    recent_steps: list[str] = []
    for call in calls:
        name = str(call.get("name") or "tool")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        path_val = str(args.get("path") or "").strip()
        cmd_val = str(args.get("command") or "").strip()
        pat_val = str(args.get("pattern") or "").strip()
        if name == "file_editor" and path_val and cmd_val.lower() != "view" and path_val not in seen_files:
            seen_files.add(path_val)
            edited_files.append(path_val)
        detail = path_val or cmd_val or pat_val
        if detail:
            recent_steps.append(f"{name}({detail[:60]})")
        else:
            recent_steps.append(name)

    lines = [
        f"Error: [OpenHands] Upstream LLM unavailable after retries ({type(exc).__name__}: {str(exc)[:240]})",
        f"- Completed tool calls: {len(calls)}",
    ]
    if edited_files:
        lines.append(f"- Modified files: {', '.join(edited_files)}")
    elif has_mutated_files:
        lines.append("- Modified files: yes (see workspace diff)")
    if recent_steps:
        lines.append(f"- Last completed steps: {', '.join(recent_steps[-3:])}")
    lines.append('Send "continue" to resume once the upstream provider recovers.')
    return "\n".join(lines)


def _format_step_budget_handoff(
    recorded_pairs: list[dict[str, Any]],
    mutated_files: Sequence[str],
    *,
    max_steps: int,
    total_tool_calls: int,
    coding_preflight: dict[str, Any] | None = None,
) -> str:
    """Summarize real workspace progress when the step/tool budget expires after mutations."""
    calls = [p for p in recorded_pairs if isinstance(p, dict) and p.get("type") == "call"]
    recent_steps: list[str] = []
    for call in calls[-5:]:
        name = str(call.get("name") or "tool")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        detail = str(args.get("path") or args.get("command") or args.get("pattern") or "").strip()
        recent_steps.append(f"{name}({detail[:60]})" if detail else name)
    lines = [
        f"Step budget reached ({max_steps} turns, {total_tool_calls} tool calls) before final verification.",
    ]
    if mutated_files:
        lines.append(f"- Modified files: {', '.join(mutated_files)}")
    if recent_steps:
        lines.append(f"- Last completed steps: {', '.join(recent_steps)}")
    checklist = [
        str(item).strip()
        for item in ((coding_preflight or {}).get("checklist") or ())
        if str(item).strip()
    ]
    if checklist:
        lines.append(f"- Planned checklist: {' | '.join(checklist[:6])}")
    lines.append('Send "Continue" to finish the remaining checklist and verification steps.')
    return "\n".join(lines)


def resolve_v1_config(
    model: str | None = None,
    subagent: str = "",
    settings_path: str | None = None,
    *,
    force_local: bool = False,
) -> dict[str, Any]:
    """Resolve OpenHands + `/v1` settings from `v1_client.get_v1_settings()`."""
    path = settings_path or _PROJECT_SETTINGS_PATH
    settings = _read_project_settings(path)
    v1_cfg = v1_client.get_v1_settings(settings_path=path)
    routing_policy = v1_cfg.get("routing_policy", "auto")
    api_key = v1_cfg.get("api_key", "")
    base_url = v1_cfg.get("base_url", "")

    clean_model = (model or "").strip()
    is_local = bool(force_local or routing_policy == "local_only")
    if not is_local and clean_model.lower().endswith(".gguf"):
        raise ValueError(f"Refusing to send local GGUF model '{clean_model}' to Cloud /v1 endpoint {base_url}")
    is_auto_model = not clean_model or clean_model.lower() in ("auto", "default")
    clean_sub = (subagent or "").strip().lower()

    if is_local:
        base_url = _local_openai_base_url()
        loaded_name = ""
        try:
            from sanctuary.runners import local_server

            getter = getattr(local_server, "get_loaded_model_name", None)
            if callable(getter):
                loaded_name = str(getter() or "").strip()
        except Exception:
            loaded_name = ""
        local_name = (
            (clean_model if not is_auto_model else "")
            or loaded_name
            or os.getenv("LOCAL_MODEL_NAME", "").strip()
            or "local-llm"
        )
        raw_model, litellm_model = local_name, f"openai/{local_name}"
        fast_litellm_model = ""
        vision_litellm_model = ""
    else:
        provider = v1_cfg.get("provider") or v1_client.detect_v1_provider(base_url)
        preset = v1_client.PROVIDER_ROLE_DEFAULTS.get(provider, {})
        cfg_fast = v1_cfg.get("fast_model") or ""
        cfg_priv = v1_cfg.get("private_model") or ""
        cfg_deep = str(settings.get("openhands_model") or "").strip() or os.getenv("OPENHANDS_MODEL", "").strip()
        if provider == "inference_coop" and (not cfg_deep or cfg_deep == DEFAULT_OPENHANDS_MODEL):
            if routing_policy == "private_tee":
                cfg_deep = preset.get("private", DEFAULT_OPENHANDS_MODEL)
            elif routing_policy == "sovereign_zdr":
                cfg_deep = preset.get("zdr_deep", DEFAULT_OPENHANDS_MODEL)
            else:
                cfg_deep = preset.get("deep", DEFAULT_OPENHANDS_MODEL)

        is_known_multi_tier = (
            v1_client.supports_coop_extensions(base_url)
            or provider in ("inference_coop", "tinfoil", "regolo")
            or bool(cfg_fast)
        )
        is_private_tee = routing_policy == "private_tee"
        is_sovereign_zdr = routing_policy == "sovereign_zdr"
        fast_target = cfg_fast or (
            (preset.get("private_fast") or preset.get("private"))
            if is_private_tee
            else (
                (preset.get("zdr_fast") or preset.get("zdr_deep"))
                if is_sovereign_zdr
                else preset.get("fast")
            )
        ) or (
            "glm-5.3-flash"
            if is_known_multi_tier and not is_private_tee and not is_sovereign_zdr and (not cfg_deep or cfg_deep == DEFAULT_OPENHANDS_MODEL)
            else ""
        )
        if is_auto_model:
            if is_private_tee:
                if clean_sub in ("researcher", "verifier") and fast_target:
                    target = fast_target
                else:
                    target = cfg_priv or preset.get("private") or cfg_deep or DEFAULT_OPENHANDS_MODEL
            elif is_sovereign_zdr:
                if clean_sub in ("researcher", "verifier") and fast_target:
                    target = fast_target
                else:
                    target = preset.get("zdr_deep") or cfg_deep or DEFAULT_OPENHANDS_MODEL
            elif clean_sub in ("researcher", "verifier"):
                target = fast_target or cfg_deep or DEFAULT_OPENHANDS_MODEL
            else:
                target = cfg_deep or preset.get("deep") or DEFAULT_OPENHANDS_MODEL
            raw_model, litellm_model = resolve_openhands_model(target, settings_path=path)
        else:
            raw_model, litellm_model = resolve_openhands_model(model, settings_path=path)

        if is_known_multi_tier and fast_target and fast_target != raw_model:
            _, fast_litellm_model = resolve_openhands_model(fast_target, settings_path=path)
        else:
            fast_litellm_model = ""

        vision_target = v1_cfg.get("vision_model") or (
            (preset.get("private_vision") or preset.get("private"))
            if is_private_tee
            else (
                (preset.get("zdr_vision") or preset.get("vision"))
                if is_sovereign_zdr
                else preset.get("vision")
            )
        ) or ""
        if vision_target and vision_target != raw_model:
            _, vision_litellm_model = resolve_openhands_model(vision_target, settings_path=path)
        else:
            vision_litellm_model = ""

    sec_preset = str(settings.get("security_preset") or "ask_always").strip()
    if sec_preset not in ("ask_always", "auto"):
        sec_preset = "ask_always"

    return {
        "api_key": api_key,
        "key_unavailable_reason": v1_cfg.get("key_unavailable_reason", ""),
        "base_url": base_url,
        "provider": v1_cfg.get("provider", "custom"),
        "raw_model": raw_model,
        "litellm_model": litellm_model,
        "fast_litellm_model": fast_litellm_model,
        "vision_litellm_model": vision_litellm_model,
        "is_local": is_local,
        "routing_policy": routing_policy,
        "security_preset": sec_preset,
        "folders": settings.get("folders") if isinstance(settings.get("folders"), list) else [],
    }


def _supports_reasoning(model_id: str, model_info: dict[str, Any]) -> bool:
    sr = model_info.get("supports_reasoning_effort")
    if sr is True:
        return True
    if sr is False:
        return False
    low = (model_id or "").lower()
    return any(k in low for k in ("glm", "deepseek", "kimi"))


class SanctuaryLLM(LLM):
    """OpenHands LLM subclass guaranteeing globally unique tool_call IDs in non-native XML mode.

    OpenHands' `fn_call_converter` numbers mocked XML tool calls sequentially (`toolu_01`, `toolu_02`, ...)
    relative to the current condensed prompt window. Once condensation drops older turns, `toolu_03`/`toolu_04`
    collide with earlier un-condensed `EventLog` entries, causing `ObservationUniquenessProperty` to silently
    drop newly executed actions/observations from `View` and inducing duplicate-call amnesia loops.
    """

    def post_response_prompt_mock(
        self,
        resp: Any,
        nonfncall_msgs: list[dict[str, Any]],
        tools: list[Any],
        include_security_params: bool = False,
    ) -> Any:
        resp = super().post_response_prompt_mock(
            resp,
            nonfncall_msgs,
            tools,
            include_security_params=include_security_params,
        )
        try:
            tool_calls = getattr(resp.choices[0].message, "tool_calls", None) or ()
            for tc in tool_calls:
                tc.id = f"toolu_{uuid.uuid4().hex[:12]}"
        except Exception:
            pass
        return resp


def build_openhands_llms(
    cfg: dict[str, Any],
    *,
    tier: str = "deep",
    gear: str = "",
    temperature: float | None = None,
) -> tuple[LLM, LLM, LLM]:
    """Build `(active_llm, fast_llm, deep_llm)` with distinct `usage_id` keys for `switch_llm()`."""
    is_local = bool(cfg.get("is_local") or cfg.get("routing_policy") == "local_only")
    api_key = (cfg.get("api_key") or ("local" if is_local else "")) or None
    base_url = cfg.get("base_url") or None
    eff_gear = (gear or tier or "deep").strip().lower()

    if is_local:
        ctx_raw = os.getenv("LOCAL_CONTEXT", "8192")
        local_ctx = int(ctx_raw) if (ctx_raw and ctx_raw.isdigit()) else 8192
        local_llm = SanctuaryLLM(
            usage_id="local_llm",
            model=cfg["litellm_model"],
            api_key=api_key,
            base_url=base_url,
            native_tool_calling=False,
            stream=False,
            max_input_tokens=local_ctx,
            max_output_tokens=min(3072, max(1024, local_ctx // 5)),
            temperature=temperature,
            reasoning_effort=None,
            capability_overrides={"supports_reasoning_effort": False, "supports_responses_api": False},
            litellm_extra_body={"cache_prompt": True},
            timeout=_OPENHANDS_DEEP_LLM_TIMEOUT_SECONDS,
            num_retries=_OPENHANDS_LLM_NUM_RETRIES,
            retry_multiplier=_OPENHANDS_LLM_RETRY_MULTIPLIER,
            retry_min_wait=_OPENHANDS_LLM_RETRY_MIN_WAIT,
            retry_max_wait=_OPENHANDS_LLM_RETRY_MAX_WAIT,
            log_completions_to_file=False,
        )
        return local_llm, local_llm, local_llm

    raw_deep = cfg["raw_model"]
    deep_info = v1_client.get_v1_model_info(raw_deep)
    deep_re = "medium" if _supports_reasoning(raw_deep, deep_info) else None
    deep_caps: dict[str, Any] = {
        "supports_responses_api": False,
        "supports_reasoning_effort": deep_re is not None,
    }
    is_glm_deep = "glm" in (raw_deep or "").lower()
    deep_extra = {"thinking": {"type": "enabled", "clear_thinking": False}} if is_glm_deep else {}
    deep_temp = 1.0 if (is_glm_deep and (temperature is None or temperature < 0.6)) else temperature

    deep_llm = LLM(
        usage_id="deep_llm",
        model=cfg["litellm_model"],
        api_key=api_key,
        base_url=base_url,
        native_tool_calling=True,
        stream=False,
        max_input_tokens=deep_info["context_tokens"],
        max_output_tokens=None if deep_info.get("output_uncapped") else deep_info["max_output_tokens"],
        temperature=deep_temp,
        reasoning_effort=deep_re,
        capability_overrides=deep_caps,
        litellm_extra_body=deep_extra,
        timeout=_OPENHANDS_DEEP_LLM_TIMEOUT_SECONDS,
        num_retries=_OPENHANDS_LLM_NUM_RETRIES,
        retry_multiplier=_OPENHANDS_LLM_RETRY_MULTIPLIER,
        retry_min_wait=_OPENHANDS_LLM_RETRY_MIN_WAIT,
        retry_max_wait=_OPENHANDS_LLM_RETRY_MAX_WAIT,
        log_completions_to_file=False,
    )

    fast_litellm = (cfg.get("fast_litellm_model") or "").strip()
    if fast_litellm and fast_litellm != cfg["litellm_model"]:
        raw_fast = fast_litellm.split("/", 1)[-1]
        fast_info = v1_client.get_v1_model_info(raw_fast)
        fast_re = "low" if _supports_reasoning(raw_fast, fast_info) else None
        fast_caps: dict[str, Any] = {
            "supports_responses_api": False,
            "supports_reasoning_effort": fast_re is not None,
        }
        is_glm_fast = "glm" in (raw_fast or "").lower()
        fast_extra = {"thinking": {"type": "enabled", "clear_thinking": False}} if is_glm_fast else {}
        fast_temp = 1.0 if (is_glm_fast and (temperature is None or temperature < 0.6)) else temperature
        fast_llm = LLM(
            usage_id="fast_llm",
            model=fast_litellm,
            api_key=api_key,
            base_url=base_url,
            native_tool_calling=True,
            stream=False,
            max_input_tokens=fast_info["context_tokens"],
            max_output_tokens=None if fast_info.get("output_uncapped") else fast_info["max_output_tokens"],
            temperature=fast_temp,
            reasoning_effort=fast_re,
            capability_overrides=fast_caps,
            litellm_extra_body=fast_extra,
            timeout=_OPENHANDS_LLM_TIMEOUT_SECONDS,
            num_retries=_OPENHANDS_LLM_NUM_RETRIES,
            retry_multiplier=_OPENHANDS_LLM_RETRY_MULTIPLIER,
            retry_min_wait=_OPENHANDS_LLM_RETRY_MIN_WAIT,
            retry_max_wait=_OPENHANDS_LLM_RETRY_MAX_WAIT,
            log_completions_to_file=False,
        )
    else:
        fast_llm = deep_llm


    vision_litellm = (cfg.get("vision_litellm_model") or "").strip()
    if eff_gear == "vision" and vision_litellm:
        raw_vision = vision_litellm.split("/", 1)[-1]
        vision_info = v1_client.get_v1_model_info(raw_vision)
        active_llm = LLM(
            usage_id="vision_llm",
            model=vision_litellm,
            api_key=api_key,
            base_url=base_url,
            native_tool_calling=True,
            stream=False,
            max_input_tokens=vision_info["context_tokens"],
            max_output_tokens=None if vision_info.get("output_uncapped") else vision_info["max_output_tokens"],
            temperature=temperature,
            reasoning_effort=None,
            capability_overrides={"supports_responses_api": False, "supports_reasoning_effort": False},
            timeout=_OPENHANDS_LLM_TIMEOUT_SECONDS,
            num_retries=_OPENHANDS_LLM_NUM_RETRIES,
            retry_multiplier=_OPENHANDS_LLM_RETRY_MULTIPLIER,
            retry_min_wait=_OPENHANDS_LLM_RETRY_MIN_WAIT,
            retry_max_wait=_OPENHANDS_LLM_RETRY_MAX_WAIT,
            log_completions_to_file=False,
        )
    elif eff_gear == "fast":
        active_llm = fast_llm
    else:
        active_llm = deep_llm

    return active_llm, fast_llm, deep_llm


def _build_compaction_pipeline(
    cfg: dict[str, Any],
    fast_llm: LLM,
    *,
    keep_first: int,
) -> PipelineCondenser:
    local_route = bool(
        cfg.get("is_local")
        or cfg.get("routing_policy") == "local_only"
        or v1_client.is_quota_exhausted(cfg.get("api_key"))
    )
    max_size = 10 if local_route else 28
    effective_keep_first = min(keep_first, 3) if local_route else min(keep_first, 4)
    return PipelineCondenser(
        condensers=[
            StateVectorCondenser(keep_first=effective_keep_first),
            LLMSummarizingCondenser(
                llm=fast_llm,
                max_size=max_size,
                keep_first=effective_keep_first,
            ),
        ]
    )


def _history_artifact(msg: Any) -> bool:
    if not isinstance(msg, dict):
        return False
    msg_id = str(msg.get("id") or "")
    return (
        msg_id.startswith(("itm_", "tool_"))
        or str(msg.get("text") or "").startswith("[Tool Response from")
    )


def _prior_coding_files(history: Sequence[dict[str, Any]]) -> list[str]:
    files: list[str] = []
    for message in history:
        for call in message.get("tool_calls") or ():
            if not isinstance(call, dict) or call.get("type") != "call":
                continue
            args = call.get("args") or {}
            path = str(args.get("path") or args.get("file_path") or "").strip()
            if path and path not in files:
                files.append(path)
    return files[-8:]


def _compact_context_text(value: Any, *, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _coding_action_refs(history: Sequence[dict[str, Any]]) -> list[str]:
    refs: list[str] = []
    for message in history:
        if not isinstance(message, dict):
            continue
        paired: dict[str, dict[str, Any]] = {}
        for call in message.get("tool_calls") or ():
            if not isinstance(call, dict) or call.get("name") == "finish":
                continue
            call_id = str(call.get("id") or "")
            if not call_id:
                continue
            slot = paired.setdefault(
                call_id,
                {"name": str(call.get("name") or "tool"), "args": {}, "response": ""},
            )
            if call.get("type") == "call":
                slot["name"] = str(call.get("name") or slot["name"])
                slot["args"] = call.get("args") or {}
            elif call.get("type") == "response":
                slot["response"] = str(call.get("response") or "")
        for call_id, slot in paired.items():
            if slot["name"] not in ("file_editor", "terminal"):
                continue
            args = slot["args"] if isinstance(slot["args"], dict) else {}
            target = next(
                (
                    str(args.get(key) or "").strip()
                    for key in ("command", "path", "file_path")
                    if str(args.get(key) or "").strip()
                ),
                "",
            )
            if slot["name"] == "file_editor" and str(args.get("command") or "").strip():
                operation = str(args.get("command") or "").strip()
                path = str(args.get("path") or args.get("file_path") or "").strip()
                target = f"{operation} {path}".strip()
            response = _compact_context_text(slot["response"], limit=160)
            outcome = "PENDING"
            if response:
                lowered = response.lower()
                outcome = (
                    "ERROR"
                    if "error" in lowered or "failed" in lowered or "traceback" in lowered
                    else "OK"
                )
            ref = f"[{slot['name']}]"
            if target:
                ref += f" {_compact_context_text(target, limit=120)}"
            refs.append(f"{ref} -> {outcome} | REF: {call_id}")
    return refs[-7:]


def _filter_existing_handoff_files(raw_files: Sequence[str], cwd: str) -> list[str]:
    """Keep only preflight `files` paths that exist in `cwd` (or resolve to a unique file basename), dropping hallucinated paths."""
    if not cwd or not os.path.isdir(cwd):
        return [str(p).strip() for p in raw_files if str(p).strip()]
    root = Path(cwd).resolve()
    verified: list[str] = []
    for item in raw_files:
        raw = str(item or "").strip().strip("`'\"")
        if not raw:
            continue
        norm = raw.replace("\\", "/")
        cand = Path(norm)
        resolved = cand.resolve() if cand.is_absolute() else (root / cand).resolve()
        if resolved.exists():
            try:
                rel = resolved.relative_to(root).as_posix()
            except ValueError:
                rel = str(resolved)
            if rel not in verified:
                verified.append(rel)
            continue
        if cand.suffix:
            matches = _find_workspace_basename_matches(cand.name, root, limit=2)
            if len(matches) == 1:
                try:
                    rel = matches[0].relative_to(root).as_posix()
                except ValueError:
                    rel = str(matches[0])
                if rel not in verified:
                    verified.append(rel)
    return verified


def _compile_coding_handoff(
    history: Sequence[dict[str, Any]],
    coding_meta: dict[str, Any] | None,
    *,
    objective_fallback: str,
    include_evidence: bool = True,
    cwd: str = "",
    is_new_goal: bool = False,
) -> str:
    objective = ""
    latest_direction = ""
    progress = ""
    has_prior_coding = bool((coding_meta or {}).get("last_coding_turn"))
    if is_new_goal and not has_prior_coding:
        objective = _compact_context_text(
            program_config.replace_placeholders(str(objective_fallback or "")),
            limit=700,
        )
    else:
        for message in history:
            if not isinstance(message, dict) or _history_artifact(message):
                continue
            role = str(message.get("role") or "")
            raw = ""
            if role == "program":
                raw = str(message.get("technical_summary") or "").strip()
                if not raw:
                    raw = str(message.get("text") or "").strip()
                if raw:
                    progress = _compact_context_text(raw, limit=1100)
            elif role == "user":
                raw = _compact_context_text(
                    program_config.replace_placeholders(str(message.get("text") or "")),
                    limit=700,
                )
                if raw and not objective:
                    objective = raw
                elif raw and raw != objective_fallback:
                    latest_direction = raw

        if not objective:
            objective = _compact_context_text(
                program_config.replace_placeholders(str(objective_fallback or "")),
                limit=700,
            )

    last_turn = (coding_meta or {}).get("last_coding_turn") or {}
    preflight = (coding_meta or {}).get("coding_preflight") or {}
    has_preflight = isinstance(preflight, dict) and bool(preflight.get("objective"))
    preflight_constraints: list[str] = []
    preflight_files: list[str] = []
    if has_preflight:
        preflight_objective = _compact_context_text(
            preflight.get("objective"), limit=700
        )
        preflight_direction = _compact_context_text(
            preflight.get("latest_direction"), limit=700
        )
        preflight_completed = _compact_context_text(
            preflight.get("completed"), limit=900
        )
        preflight_next = _compact_context_text(
            preflight.get("next_action"), limit=700
        )
        preflight_checklist = [
            _compact_context_text(item, limit=180)
            for item in (preflight.get("checklist") or ())
            if str(item).strip()
        ][:8]
        preflight_constraints = [
            _compact_context_text(item, limit=180)
            for item in (preflight.get("constraints") or ())
            if str(item).strip()
        ][:8]
        preflight_files = _filter_existing_handoff_files(
            [
                str(item).strip()
                for item in (preflight.get("files") or ())
                if str(item).strip()
            ][:8],
            cwd,
        )
        if preflight_objective:
            objective = preflight_objective
        if preflight_direction:
            latest_direction = preflight_direction
        if preflight_completed:
            progress = preflight_completed
        if preflight_next:
            progress = (
                f"{progress} NEXT ACTION: {preflight_next}"
                if progress
                else f"NEXT ACTION: {preflight_next}"
            )
        if preflight_checklist:
            progress = (
                f"{progress}\nCHECKLIST: "
                + " | ".join(preflight_checklist)
            ).strip()
    if isinstance(last_turn, dict) and (not is_new_goal or has_prior_coding):
        persisted_objective = _compact_context_text(
            last_turn.get("objective"), limit=700
        )
        persisted_direction = _compact_context_text(
            last_turn.get("latest_direction"), limit=700
        )
        if persisted_objective and not has_preflight:
            objective = persisted_objective
        if persisted_direction and not has_preflight:
            latest_direction = persisted_direction
        persisted_progress = _compact_context_text(
            last_turn.get("technical_summary"), limit=1100
        )
        if persisted_progress and not has_preflight:
            progress = persisted_progress

    lines = ["=== WORKING HANDOFF ==="]
    lines.append("ORIGINAL GOAL: " + (objective or "[No prior goal available]"))
    if latest_direction and latest_direction != objective:
        lines.append("LATEST DIRECTION: " + latest_direction)
    if preflight_constraints:
        lines.append("CONSTRAINTS: " + " | ".join(preflight_constraints))
    intent_chain = (coding_meta or {}).get("intent_chain") or {}
    if isinstance(intent_chain, dict) and not has_preflight:
        done_intents = [
            _compact_context_text(item, limit=180)
            for item in (intent_chain.get("completed") or ())
            if str(item).strip()
        ][-8:]
        curr_intent = _compact_context_text(intent_chain.get("current"), limit=180)
        if done_intents:
            lines.append("COMPLETED INTENTS: " + " | ".join(done_intents))
        if curr_intent:
            lines.append("NEXT INTENT: " + curr_intent)
    if progress:
        lines.append("PROGRESS: " + progress)

    files = list(dict.fromkeys((*preflight_files, *_prior_coding_files(history))))
    if last_turn and isinstance(last_turn, dict):
        persisted_files = [
            str(path).strip()
            for path in (
                *(last_turn.get("edited_files") or ()),
                *(last_turn.get("read_files") or ()),
            )
            if str(path).strip()
        ]
        files = list(dict.fromkeys((*preflight_files, *files, *persisted_files)))
    files = files[:8]
    if files:
        lines.append("FILES: " + ", ".join(files))
    if include_evidence:
        refs = _coding_action_refs(history)
        if refs:
            lines.append("RECENT EVIDENCE:\n" + "\n".join(f"- {ref}" for ref in refs))
    return "\n".join(lines)


def _slice_history_through_last_coding_turn(
    visible: Sequence[dict[str, Any]],
    *,
    is_local: bool,
) -> list[str]:
    """Return formatted dialogue turns back through the last coding turn, scaled by model budget."""
    if not visible:
        return []
    max_msgs = 4 if is_local else 12
    per_msg_limit = 600 if is_local else 1800
    total_char_limit = 2400 if is_local else 12000

    start_idx = max(0, len(visible) - max_msgs)
    for idx in range(len(visible) - 1, -1, -1):
        msg = visible[idx]
        if msg.get("role") != "program":
            continue
        has_coding_calls = any(
            isinstance(tc, dict)
            and str(tc.get("name") or "").removeprefix("openhands:").removeprefix("antigravity:")
            in ("file_editor", "grep", "glob", "terminal", "task", "update_plan_step")
            for tc in (msg.get("tool_calls") or ())
        )
        if has_coding_calls or str(msg.get("technical_summary") or "").strip():
            # Include the user prompt that triggered that coding turn
            anchor = idx - 1 if (idx > 0 and visible[idx - 1].get("role") == "user") else idx
            start_idx = max(start_idx, anchor)
            break

    selected = visible[start_idx:]
    formatted: list[str] = []
    used_chars = 0
    for message in reversed(selected):
        role = "user" if message.get("role") == "user" else "assistant"
        raw_body = (
            str(message.get("technical_summary") or "").strip()
            if role == "assistant"
            else ""
        ) or str(message.get("text") or "")
        text = program_config.replace_placeholders(
            _compact_context_text(raw_body, limit=per_msg_limit)
        )
        if not text:
            continue
        entry = f"{role}: {text}"
        if formatted and used_chars + len(entry) > total_char_limit:
            break
        formatted.append(entry)
        used_chars += len(entry)
    formatted.reverse()
    return formatted


def _compile_turn_input(
    request: str,
    *,
    history: Sequence[dict[str, Any]],
    coding: bool,
    continuation: bool,
    memory_context: str,
    turn_directive: str,
    prior_coding_turn: bool,
    coding_meta: dict[str, Any] | None,
    prefetched_results: Sequence[tuple[str, dict[str, Any], str]],
    visual_context: str,
    matched_skill_context: str,
    cwd: str = "",
    is_local: bool = False,
) -> tuple[str, str]:
    from sanctuary.core import plan_state

    visible = [
        message
        for message in history
        if isinstance(message, dict)
        and message.get("role") in ("user", "program")
        and not _history_artifact(message)
        and not str(message.get("id") or "").startswith(("sys_", "port_", "quest_"))
    ]
    current_id = str(visible[-1].get("id") or "") if visible else ""
    if current_id and not continuation:
        visible = visible[:-1]

    prior: list[str] = []
    if coding:
        prior = _slice_history_through_last_coding_turn(visible, is_local=is_local)
    else:
        for message in visible:
            role = "user" if message.get("role") == "user" else "assistant"
            text = program_config.replace_placeholders(
                _compact_context_text(message.get("text"), limit=2400)
            )
            if text:
                prior.append(f"{role}: {text}")

    memory_block = ""
    if memory_context.strip():
        memory_block = (
            "Recent relationship and memory context:\n"
            + _compact_context_text(memory_context, limit=1200 if is_local else 2400)
        )

    prefix = []
    coding_handoff = ""
    followup_handoff = ""
    if memory_block:
        prefix.append(memory_block)
    if coding:
        has_open_intent = bool(
            isinstance((coding_meta or {}).get("intent_chain"), dict)
            and (coding_meta or {}).get("intent_chain", {}).get("current")
        )
        lowered_req = request.strip().lower()
        is_explicit_resume = (
            continuation
            or lowered_req in ("continue", "resume", "keep going", "go on", "proceed")
            or "proceed with the implementation plan" in lowered_req
            or "[approved_sanctuary_plan]" in lowered_req
        )
        is_new_goal = not has_open_intent and not is_explicit_resume and not prior_coding_turn
        coding_handoff = _compile_coding_handoff(
            visible,
            coding_meta,
            objective_fallback=request,
            include_evidence=True,
            cwd=cwd,
            is_new_goal=is_new_goal,
        )
        followup_handoff = _compile_coding_handoff(
            visible,
            coding_meta,
            objective_fallback=request,
            include_evidence=False,
            cwd=cwd,
            is_new_goal=is_new_goal,
        )
        prefix.append(coding_handoff)
        if prior and not (coding_meta or {}).get("last_coding_turn"):
            prefix.append("Recent conversation context:\n" + "\n\n".join(prior))
        if coding_meta and (
            plan_state.has_active_plan(coding_meta)
            or bool(coding_meta.get("proceed"))
        ):
            state = plan_state.format_coding_state_block(coding_meta)
            if state:
                prefix.append(state)
    elif prior:
        prefix.append("Recent conversation context:\n" + "\n\n".join(prior[-10:]))

    if not coding and matched_skill_context:
        prefix.append(matched_skill_context)
    if prefetched_results:
        prefix.append(
            "\n\n".join(
                f"[Prefetched {name} ({args.get('url', '')})]\n{output[:3000]}"
                for name, args, output in prefetched_results
            )
        )
    if visual_context:
        prefix.append(visual_context)

    current = program_config.replace_placeholders(request)
    if continuation and coding:
        current = (
            "Your previous coding turn stopped before finishing. Review the context above, "
            "complete the user's request with the required tool calls, then call `finish`."
        )
    initial = "\n\n".join(
        part
        for part in (
            "\n\n".join(prefix),
            "Current request:\n" + current,
            turn_directive.strip(),
        )
        if part
    )
    followup = "\n\n".join(
        part
        for part in (
            memory_block,
            followup_handoff
            if coding
            else "",
            (
                "CONTINUATION SUMMARY (mandatory): Start the response with one concise line in this form: "
                "`RESUME: <objective and completed state> NEXT: <the next concrete action>.` "
                "Immediately on the next line, state your current intent (`Intent A: <short first-person vow of work>.`), "
                "then emit the tool call for that next action (or `finish` if no work remains). "
                "Do not invent a new objective or switch to an unrelated audit."
            )
            if coding and coding_handoff and prior_coding_turn
            else "",
            visual_context,
            "\n\n".join(
                f"[Prefetched {name}]\n{output[:3000]}"
                for name, _args, output in prefetched_results
            ),
            current,
            turn_directive.strip(),
        )
        if part
    )
    return initial, followup


# --- Subagents, Skills, & Read-Only Action Policy ---


def register_sanctuary_subagents(cwd: str, fast_model: str = "") -> list[str]:
    """Register project, Sanctuary built-in, user, and SDK default subagents."""
    register_sanctuary_openhands_tools()
    registered: list[str] = []
    work_dir = cwd if (cwd and os.path.isdir(cwd)) else None

    if work_dir:
        for agent_def in load_project_agents(work_dir):
            if register_agent_if_absent(
                name=agent_def.name,
                factory_func=agent_definition_to_factory(agent_def, work_dir=work_dir),
                description=agent_def,
            ):
                registered.append(agent_def.name)

    fast_override = (fast_model or "").strip()
    for spec in _SANCTUARY_BUILTIN_SUBAGENTS:
        agent_def = AgentDefinition(
            name=spec["name"],
            description=spec["description"],
            tools=list(spec["tools"]),
            system_prompt=spec["system_prompt"],
        )
        base_factory = agent_definition_to_factory(agent_def, work_dir=work_dir)
        is_fast_tier = spec.get("tier") == "fast"

        def _make_tiered_factory(_base=base_factory, _is_fast=is_fast_tier, _override=fast_override):
            if not _is_fast:
                return _base

            def _factory(parent_llm: Any) -> Any:
                tiered_llm = (
                    parent_llm.model_copy(update={"model": _override})
                    if _override and getattr(parent_llm, "model", "") != _override
                    else parent_llm
                )
                return _base(tiered_llm)

            return _factory

        if register_agent_if_absent(
            name=agent_def.name,
            factory_func=_make_tiered_factory(),
            description=agent_def,
        ):
            registered.append(agent_def.name)

    registered.extend(register_builtins_agents(enable_browser=False))
    return registered


def compute_disabled_project_skills(
    cwd: str,
    task_text: str,
    focus_path: str = "",
    subagent_name: str | None = None,
    *,
    is_local: bool = False,
) -> list[str]:
    """Return specialized `.agents/skills` names irrelevant to the current coding task."""
    if not cwd or not os.path.isdir(cwd):
        return []
    skills_dir = os.path.join(cwd, ".agents", "skills")
    if not os.path.isdir(skills_dir):
        return []

    from sanctuary.core.skill_retriever import _parse_skill_frontmatter

    haystack = f"{task_text or ''}\n{focus_path or ''}".lower()
    leaf_subagent = (subagent_name or "").strip().lower() in ("researcher", "implementer", "verifier")
    # Suppress OpenHands' raw third-party `agents` <REPO_CONTEXT> dump; `run_coding_turn`
    # injects cleaned `program_config.load_agents_md(cwd)` into `system_message_suffix`.
    disabled: list[str] = ["agents"]

    try:
        entries = sorted(os.listdir(skills_dir))
    except OSError:
        return disabled

    for entry in entries:
        skill_md = os.path.join(skills_dir, entry, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        try:
            with open(skill_md, "r", encoding="utf-8", errors="ignore") as f:
                head = f.read(1600)
        except OSError:
            continue
        meta, _ = _parse_skill_frontmatter(head)
        if not meta:
            continue
        skill_name = str(meta.get("name") or "").strip() or entry
        raw_trigs = str(meta.get("triggers") or "").strip().strip("[]")
        triggers = [t.strip().strip("'\"").lower() for t in raw_trigs.split(",") if t.strip().strip("'\"")]

        if skill_name == "sanctuary-architecture" or not triggers:
            continue
        if (leaf_subagent or is_local) and skill_name == "multi-agent-workflow":
            disabled.append(skill_name)
            continue
        if not any(trig in haystack for trig in triggers):
            disabled.append(skill_name)

    return disabled


_READONLY_TOOL_NAMES = frozenset({
    "grep",
    "glob",
    "invoke_skill",
    "think",
    "inspect_image_with_vision",
    "task_tracker",
    "web_search",
    "read_webpage",
    "http_probe",
    "update_plan_step",
    "open_in_browser",
    "browser_action",
    "generate_local_image",
    "generate_v1_image",
    "apply_comfy_workflow",
    "add_quest",
    "add_journal_entry",
    "search_music",
    "tune_feed_algorithm",
    "oasis_body",
    "ask_user",
    "finish",
})
_READONLY_GIT_SUBCMDS = frozenset({"status", "diff", "log", "show", "branch", "rev-parse", "grep", "ls-files"})
_READONLY_BIN_NAMES = frozenset({
    "cd", "echo", "rg", "grep", "dir", "ls", "pwd", "cat", "head", "tail", "wc", "which", "findstr", "find",
})


def _split_readonly_shell_segments(cmd: str) -> list[str] | None:
    """Split shell command on unquoted `;` and `|`, rejecting unquoted redirection or chaining."""
    clean = (
        (cmd or "")
        .replace("2>/dev/null", " ")
        .replace("2>&1", " ")
        .strip()
    )
    if not clean:
        return None
    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(clean)
    while i < n:
        ch = clean[i]
        if escaped:
            buf.append(ch)
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            buf.append(ch)
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            nxt = clean[i + 1] if i + 1 < n else ""
            if ch in (">", "`"):
                return None
            if ch == "$" and nxt == "(":
                return None
            if ch == "&" and nxt == "&":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 2
                continue
            if ch == "&":
                return None
            if ch in (";", "|"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1
    if in_single or in_double or escaped:
        return None
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments or None


def _is_readonly_shell_cmd(cmd: str) -> bool:
    segments = _split_readonly_shell_segments(cmd)
    if not segments:
        return False
    for seg in segments:
        try:
            parts = shlex.split(seg, posix=True)
        except ValueError:
            return False
        if not parts:
            continue
        head = parts[0].lower()
        if head in _READONLY_BIN_NAMES:
            continue
        if head == "sed":
            flags = parts[1:]
            has_n = "-n" in flags
            has_inplace = any(p == "-i" or p.startswith("-i") or p.startswith("--in-place") for p in flags)
            if has_n and not has_inplace:
                continue
            return False
        if head == "git" and len(parts) >= 2 and parts[1].lower() in _READONLY_GIT_SUBCMDS:
            continue
        if head in ("forge-pack", "forge-pack.exe") and len(parts) >= 2 and parts[1].lower() in ("validate", "inspect"):
            continue
        if head in ("python", "python3") or head.endswith("/python.exe") or head.endswith("\\python.exe"):
            if len(parts) >= 3 and parts[1] == "-m":
                if parts[2] in ("py_compile", "unittest"):
                    continue
                if parts[2] == "oasis.cli" and len(parts) >= 4 and parts[3].lower() in _OASIS_CLI_READONLY_SUBCMDS:
                    continue
            return False
        if head in ("pytest", "pytest.exe"):
            continue
        if head == "node" and len(parts) >= 2 and parts[1] == "--test":
            continue
        return False
    return True


def is_readonly_action(action_event: Any) -> bool:
    tool_name = getattr(action_event, "tool_name", "") or ""
    action = getattr(action_event, "action", None)
    if tool_name in _READONLY_TOOL_NAMES:
        return True
    if tool_name == "task":
        sub_type = str(getattr(action, "subagent_type", "") or "").strip().lower()
        return sub_type in ("researcher", "code-explorer")
    if tool_name == "file_editor":
        return (getattr(action, "command", None) or "") == "view"
    if tool_name == "terminal":
        return _is_readonly_shell_cmd(str(getattr(action, "command", None) or ""))
    return False


def _requires_workspace_mutation(text: str) -> bool:
    words = " ".join(str(text or "").casefold().split())
    if any(
        term in words
        for term in (
            "implement this",
            "implement the",
            "implementing",
            "make this change",
            "update the",
            "updating",
            "edit the",
            "editing",
            "fix the",
            "fixing",
            "improve the",
            "improve ",
            "improving",
            "refine the",
            "refining",
            "remove the",
            "rename the",
            "replace the",
            "updated script",
            "updated file",
            "show you the updated",
            "apply edits",
        )
    ):
        return True
    first = words.split(" ", 1)[0] if words else ""
    return first in {
        "add",
        "change",
        "create",
        "edit",
        "fix",
        "implement",
        "improve",
        "remove",
        "rename",
        "replace",
        "restore",
        "update",
    }


def _is_unverified_finish(
    tool_name: str,
    *,
    requires_workspace_mutation: bool,
    has_mutated_files: bool,
) -> bool:
    return bool(
        tool_name == "finish"
        and requires_workspace_mutation
        and not has_mutated_files
    )


def _summarize_action_args(tool_name: str, action: Any) -> dict[str, Any]:
    if action is None:
        return {}
    if hasattr(action, "model_dump"):
        raw = action.model_dump(exclude_none=True)
    elif isinstance(action, dict):
        raw = dict(action)
    else:
        raw = {"value": str(action)}

    summary: dict[str, Any] = {}
    for key in (
        "command",
        "action",
        "form_or_editor_id",
        "record_type",
        "cell_id",
        "ref_id",
        "actor_id",
        "intent_action",
        "ref",
        "path",
        "pattern",
        "include",
        "name",
        "query",
        "url",
        "method",
        "prompt",
        "title",
        "keyphrases",
        "mode",
        "subagent_type",
        "description",
        "question",
        "view_range",
        "insert_line",
        "step",
        "status",
        "note",
    ):
        if key in raw and raw[key] is not None:
            val = raw[key]
            summary[key] = val[:400] if isinstance(val, str) and len(val) > 400 else val

    if tool_name == "file_editor":
        if "path" in summary:
            summary["path"] = str(summary["path"]).replace("\\", "/").strip()
        if isinstance(summary.get("view_range"), (list, tuple)):
            summary["view_range"] = [int(x) for x in summary["view_range"]]
        for text_key, line_key in (("old_str", "old_lines"), ("new_str", "new_lines"), ("file_text", "file_lines")):
            val = raw.get(text_key)
            if isinstance(val, str):
                summary[f"{text_key}_len"] = len(val)
                if val:
                    summary[line_key] = len(val.splitlines())
        old_val = raw.get("old_str")
        new_val = raw.get("new_str")
        file_val = raw.get("file_text")
        diff_txt = ""
        if isinstance(old_val, str) and isinstance(new_val, str):
            diff_lines = list(
                difflib.unified_diff(
                    old_val.splitlines(),
                    new_val.splitlines(),
                    lineterm="",
                    n=2,
                )
            )
            body_lines = [ln for ln in diff_lines if not ln.startswith("--- ") and not ln.startswith("+++ ")]
            diff_txt = "\n".join(body_lines)
        elif isinstance(file_val, str) and file_val:
            diff_txt = "\n".join(f"+{ln}" for ln in file_val.splitlines())
        elif isinstance(new_val, str) and new_val:
            diff_txt = "\n".join(f"+{ln}" for ln in new_val.splitlines())
        if diff_txt:
            _DIFF_CAP = 4000
            if len(diff_txt) > _DIFF_CAP:
                diff_txt = diff_txt[:_DIFF_CAP].rstrip() + "\n… [truncated]"
            summary["diff"] = diff_txt
    elif tool_name == "task_tracker" and isinstance(raw.get("task_list"), list):
        items = raw["task_list"]
        summary["task_count"] = len(items)
        active = next(
            (item for item in items if isinstance(item, dict) and item.get("status") == "in_progress" and item.get("title")),
            None,
        )
        if active is None:
            active = next((item for item in items if isinstance(item, dict) and item.get("title")), None)
        if active is not None:
            summary["active_task"] = str(active["title"])[:120]
    elif tool_name == "finish" and isinstance(raw.get("message"), str) and raw["message"].strip():
        summary["message"] = raw["message"].strip()[:160]
    elif tool_name == "task" and isinstance(raw.get("prompt"), str):
        summary["prompt"] = raw["prompt"][:300]
    elif not summary:
        for k, v in raw.items():
            if k == "kind":
                continue
            summary[k] = v[:300] if isinstance(v, str) and len(v) > 300 else v
    return summary


def _action_signature(tool_name: str, args: dict[str, Any]) -> str:
    return json.dumps(
        [str(tool_name or ""), args],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _duplicate_action_rejection(prior_result: str, *, repeated: bool = False) -> str:
    instruction = (
        "STOP REPEATING THE SAME TOOL. The prior observation is already available. "
        "Call `finish` if the task is complete; otherwise use a different action that advances the task."
        if repeated
        else (
            "Several recent reads repeated completed actions. Use the prior observation below as if it had just returned. "
            "Do not repeat the command; choose the next action that consumes it."
        )
    )
    return (
        f"{instruction}\n\nPrior observation:\n{prior_result}"
        if prior_result
        else instruction
    )


def _next_live_call_id(call_id: str, counts: dict[str, int]) -> str:
    raw = str(call_id or "unknown")
    occurrence = counts.get(raw, 0) + 1
    counts[raw] = occurrence
    return raw if occurrence == 1 else f"{raw}_{occurrence}"


def _completed_action_result(text: str, event_id: str | int) -> str:
    clean = str(text or "")
    if not str(event_id or "").strip():
        return clean[:1800]
    full_ref = (
        f"{_RAW_EVENT_LOG_DIR.as_posix()}/{_validate_raw_event_id(event_id)}.txt"
    )
    if f"[Full output: {full_ref}" not in clean:
        return clean[:1800]
    head = clean[:700]
    return (
        f"{head}\n[The original output was truncated.]\n"
        f"[Full output: {full_ref}; use file_editor command=\"view\" with a view_range. "
        "Choose the needed lines instead of repeating the completed action.]"
    )


def _format_repeated_action_stop(recorded_pairs: list[dict[str, Any]]) -> str:
    calls = [
        pair
        for pair in recorded_pairs
        if isinstance(pair, dict) and pair.get("type") == "call"
    ]
    recent: list[str] = []
    for call in calls[-5:]:
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        detail = (
            str(
                args.get("path")
                or args.get("command")
                or args.get("name")
                or args.get("pattern")
                or args.get("url")
                or ""
            )
            .strip()
        )
        name = str(call.get("name") or "tool")
        recent.append(f"{name}({detail[:70]})" if detail else name)
    return (
        "Coding harness stopped a repeated-action loop before it consumed more turns. "
        "The last completed observations remain available above."
        + (f"\n\nCompleted steps: {', '.join(recent)}." if recent else "")
        + "\n\nNo additional action was executed. Send Continue with a narrower next step."
    )


def _extract_observation_text(event: Any) -> str:
    if hasattr(event, "rejection_reason"):
        return f"Rejected: {event.rejection_reason}"
    obs = getattr(event, "observation", None)
    if obs is not None:
        text = getattr(obs, "text", None)
        if isinstance(text, str) and text.strip():
            return text.strip()[:2000]
        content = getattr(obs, "content", None)
        if content:
            return str(content)[:2000]
    return ""


# --- Session Tracking & Cancellation ---


def _register_run(session_id: str | None, entry: dict[str, Any]) -> None:
    key = session_id or "__default__"
    with _ACTIVE_LOCK:
        _ACTIVE_RUNS.setdefault(key, []).append(entry)


def _unregister_run(session_id: str | None, entry: dict[str, Any]) -> None:
    key = session_id or "__default__"
    with _ACTIVE_LOCK:
        lst = _ACTIVE_RUNS.get(key)
        if not lst:
            return
        if entry in lst:
            lst.remove(entry)
        if not lst:
            _ACTIVE_RUNS.pop(key, None)


def _set_session_harness_state(
    session_id: str | None,
    state: str,
    *,
    detail: str = "",
    phase: str = "coding",
    model: str | None = None,
    intent: str | None = None,
) -> None:
    if not session_id:
        return
    from sanctuary.tools import tools as tools_mod

    with tools_mod.session_tool_calls_lock:
        previous = tools_mod.session_harness_states.get(session_id, {})
        tools_mod.session_harness_states[session_id] = {
            "state": state,
            "detail": detail[:120],
            "phase": str(phase or "coding")[:24],
            "model": previous.get("model", "") if model is None else model,
            "intent": previous.get("intent", "") if intent is None else str(intent)[:120],
            "updated_at": time.time(),
        }


def _set_session_harness_model(session_id: str | None, model: str) -> None:
    if not session_id:
        return
    from sanctuary.tools import tools as tools_mod

    name = str(model or "").strip()
    if name.startswith("openai/"):
        name = name[len("openai/"):]
    with tools_mod.session_tool_calls_lock:
        current = tools_mod.session_harness_states.get(session_id)
        if current is not None:
            current["model"] = name
            current["updated_at"] = time.time()


def steer_active_run(session_id: str, message: str) -> bool:
    """Send steering input into the active OpenHands run without starting another run."""
    clean = str(message or "").strip()
    if not clean:
        return False
    key = session_id or "__default__"
    with _ACTIVE_LOCK:
        runs = list(_ACTIVE_RUNS.get(key) or ())
    for entry in reversed(runs):
        conv = entry.get("conv")
        if conv is None:
            continue
        try:
            conv.send_message(clean)
            _set_session_harness_state(session_id, "running", detail="steering input queued")
            return True
        except Exception:
            continue
    return False


def _signal_conversation_cancel(conv: Any) -> None:
    """Cancel an OpenHands LocalConversation without blocking on `conv._state._lock`."""
    if conv is None:
        return
    token = getattr(conv, "cancel_token", None)
    if token is not None:
        try:
            token.cancel()
        except Exception:
            pass
    # Only call `conv.pause()` on a daemon thread so HTTP `/api/cancel_chat` never
    # blocks waiting for an in-flight `agent.step()` LLM request holding `conv._state._lock`.
    def _bg_pause() -> None:
        try:
            conv.pause()
        except Exception:
            pass

    threading.Thread(target=_bg_pause, name="sanctuary-oh-pause", daemon=True).start()


def cancel_coding_session(session_id: str | None) -> bool:
    key = session_id or "__default__"
    with _ACTIVE_LOCK:
        entries = list(_ACTIVE_RUNS.get(key) or [])
    if not entries:
        return False
    for entry in entries:
        ev = entry.get("cancel_event")
        if ev is not None:
            ev.set()
        for term_exec in entry.get("executors") or ():
            try:
                term_exec.interrupt()
            except Exception:
                pass
        _signal_conversation_cancel(entry.get("conv"))
    return True


def cancel_all_coding_sessions() -> int:
    with _ACTIVE_LOCK:
        keys = list(_ACTIVE_RUNS.keys())
    return sum(1 for k in keys if cancel_coding_session(k))


def rollback_cancelled_session(session_id: str | None) -> dict[str, Any] | None:
    """Ensure any mid-turn workspace checkpoint for `session_id` is rolled back and pop its summary."""
    key = session_id or "__default__"
    with _ACTIVE_LOCK:
        entries = list(_ACTIVE_RUNS.get(key) or ())
    latest_rb: dict[str, Any] | None = None
    for entry in entries:
        for term_exec in entry.get("executors") or ():
            try:
                term_exec.interrupt()
            except Exception:
                pass
        box = entry.get("checkpoint_box")
        if isinstance(box, dict) and box.get("ckpt") is not None:
            rb = turn_checkpoint.restore_workspace_checkpoint(box["ckpt"], mid_turn=True)
            if rb is not None:
                box["rollback"] = rb
                latest_rb = rb
            elif isinstance(box.get("rollback"), dict):
                latest_rb = box["rollback"]
    with _ACTIVE_LOCK:
        popped = _LAST_ROLLBACK_RESULTS.pop(key, None)
    return popped or latest_rb


def _close_conv_quietly(conv: Any) -> None:
    if conv is None:
        return
    try:
        conv.close()
    except Exception:
        pass


def _prune_expired_conversations_locked(now: float) -> list[Any]:
    to_close: list[Any] = []
    for sid, entry in list(_CONV_CACHE.items()):
        if entry.get("in_use"):
            continue
        if (now - float(entry.get("last_used") or 0.0)) > _CONV_CACHE_TTL_S:
            _CONV_CACHE.pop(sid, None)
            to_close.append(entry.get("conv"))
    while len(_CONV_CACHE) > _MAX_CACHED_CONVERSATIONS:
        evict_sid = next((sid for sid, entry in _CONV_CACHE.items() if not entry.get("in_use")), None)
        if evict_sid is None:
            break
        evicted = _CONV_CACHE.pop(evict_sid, None)
        if evicted is not None:
            to_close.append(evicted.get("conv"))
    return to_close


def evict_cached_conversation(session_id: str | None) -> bool:
    """Close and remove any cached in-memory OpenHands Conversation for `session_id`."""
    if not session_id:
        return False
    conv = None
    with _CONV_CACHE_LOCK:
        entry = _CONV_CACHE.pop(session_id, None)
        if entry is not None:
            conv = entry.get("conv")
    _close_conv_quietly(conv)
    return conv is not None


def clear_cached_conversations() -> int:
    """Close and clear all idle cached OpenHands Conversations (e.g. on vault lock)."""
    to_close: list[Any] = []
    with _CONV_CACHE_LOCK:
        for sid, entry in list(_CONV_CACHE.items()):
            if not entry.get("in_use"):
                _CONV_CACHE.pop(sid, None)
                to_close.append(entry.get("conv"))
    for conv in to_close:
        _close_conv_quietly(conv)
    return len(to_close)


# --- In-Process OpenHands Execution ---


def _looks_cut_off_text(text: str) -> bool:
    """Return True if assistant text appears truncated mid-thought or ends with dangling punctuation."""
    stripped = str(text or "").strip()
    if not stripped:
        return True
    return stripped.endswith(("—", "--", "-", ":", ",", ";", "...", "…"))


def _harness_error_code(text: Any) -> str:
    message = str(text or "").casefold()
    if "no such file or directory" in message:
        return "path_not_found"
    if "timeout" in message or "timed out" in message:
        return "timeout"
    if "waiting_for_confirmation" in message or "pending action" in message:
        return "confirmation_stall"
    if "maximum step" in message or "maximum iteration" in message:
        return "step_limit"
    if "connection" in message or "bad gateway" in message or "502" in message:
        return "transport"
    if "duplicate" in message or "already completed" in message:
        return "duplicate_action"
    if "permission" in message or "access denied" in message:
        return "permission"
    return "tool_error"


def _rotate_harness_log(path: Path) -> None:
    if not path.exists() or path.stat().st_size <= _HARNESS_LOG_MAX_BYTES:
        return
    oldest = Path(f"{path}.{_HARNESS_LOG_BACKUPS}")
    if oldest.exists():
        oldest.unlink()
    for index in range(_HARNESS_LOG_BACKUPS - 1, 0, -1):
        source = Path(f"{path}.{index}")
        target = Path(f"{path}.{index + 1}")
        if source.exists():
            source.replace(target)
    path.replace(Path(f"{path}.1"))


def _sanitize_downshift_code(reason: Any) -> str:
    low = str(reason or "").strip().lower()
    if not low:
        return ""
    if "local_only" in low:
        return "local_only"
    if "vault locked" in low:
        return "vault_locked"
    if "missing from the unlocked vault" in low or "no cloud api key" in low:
        return "no_api_key"
    if _is_quota_error_text(low):
        return "quota_exhausted"
    if "401" in low or "unauthorized" in low:
        return "http_401_unauthorized"
    if "403" in low or "forbidden" in low:
        return "http_403_forbidden"
    if "offline" in low or "unreachable" in low or _is_offline_connection_error_text(low) or "connection error" in low:
        return "endpoint_unreachable"
    if "500" in low or "internalservererror" in low:
        return "http_500"
    if "timeout" in low or "timed out" in low:
        return "timeout"
    return "".join(ch if ch.isalnum() or ch in ("-", "_", ":") else "_" for ch in low)[:48]


def _sanitize_model_label(model_name: Any) -> str:
    raw = str(model_name or "").strip().replace("\\", "/")
    if "/" in raw and (raw.lower().endswith((".gguf", ".bin")) or ":" in raw):
        raw = raw.rsplit("/", 1)[-1]
    return "".join(ch for ch in raw if ch.isalnum() or ch in ("-", "_", ".", "/", ":"))[:80]


def _resolve_harness_log_target(log_path: str | None) -> Path:
    if log_path:
        return Path(log_path)
    env_override = os.environ.get("SANCTUARY_HARNESS_LOG_PATH", "").strip()
    if env_override:
        return Path(env_override)
    return Path(_HARNESS_LOG_PATH)


_HARDEN_LOCK = threading.Lock()
_HARDENED_LOG_PATHS: set[str] = set()


def _harden_harness_log_file(path: Path) -> Path:
    """Keep the harness log on the local fixed drive and locked to the current user (once per process)."""
    key = str(path.resolve())
    with _HARDEN_LOCK:
        if key in _HARDENED_LOG_PATHS:
            return path
        if os.name == "nt":
            import ctypes

            drive = path.resolve().anchor
            if not drive or ctypes.windll.kernel32.GetDriveTypeW(drive) != 3:
                raise OSError("Harness logs require a local fixed drive")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "nt":
            if not path.exists():
                path.touch()
            identity = subprocess.run(
                ["whoami", "/user", "/fo", "csv", "/nh"],
                check=True, capture_output=True, text=True,
            )
            sid = next(csv.reader(identity.stdout.splitlines()))[1]
            # (OI)(CI) flags only propagate to children; on a file they grant nothing.
            # Files need a plain (F) grant or /inheritance:r strips all real access.
            grant = f"*{sid}:F" if path.is_file() else f"*{sid}:(OI)(CI)F"
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
                check=True, capture_output=True, text=True,
            )
        else:
            path.parent.chmod(0o700)
        _HARDENED_LOG_PATHS.add(key)
    return path


def _write_harness_debug(
    run_report: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    log_path: str | None = None,
) -> Path:
    """Append the full run debug record (report + events) as one entry in the single harness log file."""
    target = _harden_harness_log_file(_resolve_harness_log_target(log_path))
    entry = {
        **run_report,
        "kind": "debug_run",
        "logged_at": int(time.time()),
        "events": events,
    }
    with _HARNESS_LOG_LOCK:
        _rotate_harness_log(target)
        with target.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    return target


def _working_model_report(events: list[dict[str, Any]]) -> str:
    for event in reversed(events):
        if event.get("kind") == "MessageEvent" and event.get("source") == "agent":
            message = event.get("llm_message") or {}
            text = "\n".join(
                str(part.get("text") or "")
                for part in message.get("content") or ()
                if isinstance(part, dict)
            ).strip()
            if text:
                return text
        if event.get("kind") == "ActionEvent" and event.get("tool_name") == "finish":
            action = event.get("action") or {}
            text = str(action.get("message") or "").strip()
            if text:
                return text
    return ""


def _parse_intent_line(line: str) -> tuple[str, str] | None:
    """Read one model line as an intent marker. Zero regex.

    Returns ("started" or "complete", the intent's name) for intent lines, None otherwise.
    """
    text = line.strip()
    while text.startswith("*"):
        text = text[1:].lstrip()
    while text.endswith("*"):
        text = text[:-1].rstrip()
    low = text.lower()
    for marker in _INTENT_COMPLETE_MARKERS:
        if low.startswith(marker):
            name = text[len(marker):].strip().rstrip(".").strip()
            return ("complete", name) if name else None
    if not low.startswith("intent "):
        return None
    rest = text[len("intent "):].strip()
    if len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":":
        name = rest[2:].strip().rstrip(".").strip()
        if name:
            return ("started", name)
    return None


def _iter_agent_text_lines(events: list[dict[str, Any]]) -> Iterator[str]:
    """Yield agent-authored text, one line at a time, in event order (messages, then finish actions)."""
    for event in events:
        if event.get("kind") == "MessageEvent" and event.get("source") == "agent":
            message = event.get("llm_message") or {}
            for part in message.get("content") or ():
                if not isinstance(part, dict):
                    continue
                blob = str(part.get("text") or "")
                if blob:
                    yield from blob.splitlines()
        elif event.get("kind") == "ActionEvent":
            for part in event.get("thought") or ():
                if isinstance(part, dict):
                    blob = str(part.get("text") or "")
                    if blob:
                        yield from blob.splitlines()
            if event.get("tool_name") == "finish":
                action = event.get("action") or {}
                blob = str(action.get("message") or "")
                if blob:
                    yield from blob.splitlines()


def _extract_intent_chain(events: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Ordered intent chain the model voiced: started, completed, and still-current intents."""
    started: list[str] = []
    completed: list[str] = []
    for line in _iter_agent_text_lines(events):
        parsed = _parse_intent_line(line)
        if parsed is None:
            continue
        state, name = parsed
        if state == "started":
            if not any(name.lower() == open_name.lower() for open_name in started):
                started.append(name)
        elif not any(name.lower() == done_name.lower() for done_name in completed):
            completed.append(name)
    current = [
        name
        for name in started
        if not any(name.lower() == done_name.lower() for done_name in completed)
    ]
    return {"started": started, "completed": completed, "current": current}


def _strip_intent_lines(text: str) -> str:
    """Drop `Intent A:` / `Intent complete:` marker lines from user-facing text.

    The live `Working -` label reads the chain from tracker events, so these
    bookkeeping lines never need to reach the final response Davy reads.
    """
    if not text:
        return text
    kept: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip().lower()
        if not line:
            kept.append(raw_line)
            continue
        if line.startswith("resume:") and " next:" in line:
            continue
        if any(line.startswith(marker) for marker in _INTENT_COMPLETE_MARKERS):
            continue
        if (
            line.startswith("intent ")
            and len(line) >= 9
            and "a" <= line[7] <= "z"
            and line[8] == ":"
        ):
            continue
        kept.append(raw_line)
    stripped = "\n".join(kept).strip()
    return stripped if stripped else text


def _update_intent_state(tr: "_TurnTracker", event: Any) -> None:
    """Live-update the intent chain from one agent event (message or finish action).

    Runs the same zero-regex parsers as `_extract_intent_chain`, so the live
    tracker and the end-of-run turn report can never drift apart.
    """
    if not hasattr(event, "model_dump"):
        return
    try:
        dumped = event.model_dump(mode="json", exclude_none=True)
    except Exception:
        return
    if not isinstance(dumped, dict):
        return
    done_lower = [name.lower() for name in tr.intents_complete]
    for line in _iter_agent_text_lines([dumped]):
        parsed = _parse_intent_line(line)
        if parsed is None:
            continue
        state, name = parsed
        if state == "started":
            if name.lower() not in done_lower:
                tr.current_intent = name
            continue
        if name.lower() not in done_lower:
            done_lower.append(name.lower())
            tr.intents_complete.append(name)
        if name.lower() == tr.current_intent.lower():
            tr.current_intent = ""


def _interrupted_run_report(
    reason: str, *, turns: int, tool_calls: int, mutated_files: Sequence[str], has_mutated_files: bool,
    is_plan_turn: bool = False, plan: str = "", intents_complete: Sequence[str] = (),
) -> tuple[str, str]:
    """(spoken, factual) split: Sebile's voice for the user, plain facts for the log."""
    spoken_by_reason = {
        "goal_complete": "I finished the goal",
        "deadlock": "I had to stop because I was stuck with no new progress",
        "cancelled": "You stopped the run, so I paused it and kept everything as it was",
        "timeout": "I had to stop because my model timed out",
        "tool_limit": "I had to stop after reaching the tool-call limit",
        "step_limit": "I had to stop after reaching the step limit",
        "step_or_tool_limit": "I had to stop after reaching the step limit",
        "repeated_action_loop": "I had to stop because I kept repeating tool calls",
    }
    factual_by_reason = {
        "goal_complete": "goal complete",
        "deadlock": "stopped on deadlock",
        "cancelled": "stopped on user cancellation; workspace preserved, no revert",
        "timeout": "stopped on model timeout",
        "tool_limit": "stopped at hard tool-call limit",
        "step_limit": "stopped at step limit",
        "step_or_tool_limit": "stopped at step limit",
        "repeated_action_loop": "stopped on repeated action loop",
    }
    facts = [f"{factual_by_reason.get(reason, 'stopped: ' + reason)} ({turns} turns, {tool_calls} tool calls)."]
    spoken = [
        f"{spoken_by_reason.get(reason, 'I had to stop (' + reason + ')')} "
        f"({turns} turns, {tool_calls} tool calls)."
    ]
    if intents_complete:
        facts.append(f"Intents complete: {', '.join(intents_complete)}.")
        spoken.append(f"Intents I wrapped up: {', '.join(intents_complete)}.")
    if is_plan_turn:
        if plan:
            facts.append(f"Plan produced before stopping:\n{plan}")
            spoken.append(f"I wrote out a plan before I stopped:\n{plan}")
        else:
            facts.append("No final plan produced.")
            spoken.append("I couldn't put together a final plan.")
        return "\n\n".join(spoken), "\n\n".join(facts)
    if mutated_files:
        facts.append(f"Edits completed on: {', '.join(mutated_files)}.")
        spoken.append(f"I finished the edits on: {', '.join(mutated_files)}.")
    elif has_mutated_files:
        facts.append("A mutating command ran; see workspace diff for changes.")
        spoken.append("I ran a command that changed things. The diff shows what moved.")
    else:
        facts.append("No workspace edit completed.")
        spoken.append("I did not complete a workspace edit.")
    if reason == "goal_complete":
        return "\n\n".join(spoken), "\n\n".join(facts)
    if reason == "cancelled":
        facts.append("Nothing was reverted; revert is reserved for message deletion only. Next: resume and verify the completed work.")
        spoken.append("I didn't undo anything. Deleting one of your messages is the only thing that reverts work. I can pick this back up and verify it whenever you want.")
        return "\n\n".join(spoken), "\n\n".join(facts)
    facts.append("Task not verified. Next: continue the requested work and verify it.")
    spoken.append("I haven't checked the whole task yet. I can pick it up and check it when you're ready.")
    return "\n\n".join(spoken), "\n\n".join(facts)


def _write_harness_log(
    summary: dict[str, Any],
    *,
    log_path: str | None = None,
) -> str:
    """Append one sanitized run summary; retain no prompts, arguments, responses, or paths."""
    resolved = _resolve_harness_log_target(log_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    ts_val = int(summary.get("ts") or time.time())
    try:
        iso_ts = datetime.fromtimestamp(ts_val).astimezone().isoformat(timespec="seconds")
    except Exception:
        iso_ts = ""
    raw_counts = summary.get("tool_counts")
    clean_counts: dict[str, int] = {}
    if isinstance(raw_counts, dict):
        for k, v in list(raw_counts.items())[:24]:
            clean_k = "".join(ch for ch in str(k) if ch.isalnum() or ch in ("-", "_", ":"))[:32]
            if clean_k:
                try:
                    clean_counts[clean_k] = int(v)
                except (TypeError, ValueError):
                    continue
    entry = {
        "ts": ts_val,
        "iso_ts": iso_ts,
        "phase": str(summary.get("phase") or "coding_run")[:24],
        "session_id": "".join(
            ch if ch.isalnum() or ch in ("-", "_") else "_"
            for ch in str(summary.get("session_id") or "default")
        )[:64],
        "routing_policy": str(summary.get("routing_policy") or "unknown")[:32],
        "provider": "".join(
            ch for ch in str(summary.get("provider") or "") if ch.isalnum() or ch in ("-", "_")
        )[:24],
        "requested_gear": "".join(
            ch for ch in str(summary.get("requested_gear") or "") if ch.isalnum() or ch in ("-", "_")
        )[:16],
        "effective_gear": "".join(
            ch for ch in str(summary.get("effective_gear") or "") if ch.isalnum() or ch in ("-", "_")
        )[:16],
        "model": _sanitize_model_label(summary.get("model")),
        "downshift_reason": _sanitize_downshift_code(summary.get("downshift_reason")),
        "initial_role": str(summary.get("initial_role") or "unknown")[:16],
        "final_role": str(summary.get("final_role") or "unknown")[:16],
        "turns": int(summary.get("turns") or 0),
        "tool_calls": int(summary.get("tool_calls") or 0),
        "tool_counts": clean_counts,
        "ro_streak_max": int(summary.get("ro_streak_max") or 0),
        "no_tool_turn_streak_max": int(summary.get("no_tool_turn_streak_max") or 0),
        "tool_errors": int(summary.get("tool_errors") or 0),
        "duplicate_tool_call_ids": int(summary.get("duplicate_tool_call_ids") or 0),
        "context_overflow_recovered": bool(
            summary.get("context_overflow_recovered")
        ),
        "verified": (
            None
            if summary.get("verified") is None
            else bool(summary.get("verified"))
        ),
        "status": str(summary.get("status") or "unknown")[:32],
        "stop_reason": "".join(
            ch for ch in str(summary.get("stop_reason") or "") if ch.isalnum() or ch in ("-", "_")
        )[:32],
        "duration_s": round(float(summary.get("duration_s") or 0.0), 2),
        "mutated_files": bool(summary.get("mutated_files")),
        "error_codes": [
            [
                str(item[0])[:32],
                str(item[1])[:32],
            ]
            for item in (summary.get("error_tools") or ())
            if isinstance(item, (list, tuple)) and len(item) >= 2
        ][:8],
    }
    if summary.get("factual_report"):
        entry["factual_report"] = str(summary["factual_report"])[:2048]
    with _HARNESS_LOG_LOCK:
        _rotate_harness_log(resolved)
        with open(resolved, "a", encoding="utf-8") as log:
            log.write(json.dumps(entry, separators=(",", ":"), ensure_ascii=True) + "\n")
    return str(resolved)


def _run_post_edit_verify(cwd: str, touched_files: Sequence[str]) -> tuple[bool, str]:
    """Run deterministic `scripts/verify.py` on touched files when available in `cwd`."""
    verify_script = Path(cwd) / "scripts" / "verify.py"
    if not verify_script.is_file():
        return True, ""
    py = workspace_python(cwd)
    if not os.path.isabs(py) and ("/" in py or "\\" in py):
        # Windows resolves a relative list-form executable against the parent process CWD, not `cwd`.
        py = os.path.abspath(os.path.join(cwd, py))
    cmd = [py, str(verify_script), "--cwd", cwd]
    if touched_files:
        cmd.append("--files")
        cmd.extend(touched_files[:30])
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60)
        out = "\n".join(p for p in (proc.stdout or "", proc.stderr or "") if p).strip()
        return proc.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "VERIFY_FAIL: scripts/verify.py timed out after 600s."
    except Exception as exc:
        return False, f"VERIFY_FAIL: {exc}"


class SanctuarySecurityAnalyzer(SecurityAnalyzerBase):
    """In-process confirmation analyzer: read-only actions execute directly (`LOW`),
    while mutating, duplicate, or over-budget actions enter confirmation/rejection (`HIGH`)."""

    _predicate: Callable[[ActionEvent], bool] | None = PrivateAttr(default=None)

    def __init__(self, predicate: Callable[[ActionEvent], bool] | None = None, **data: Any) -> None:
        super().__init__(**data)
        self._predicate = predicate

    def security_risk(self, action: ActionEvent) -> SecurityRisk:
        if self._predicate is not None and self._predicate(action):
            return SecurityRisk.HIGH
        return SecurityRisk.LOW


@dataclass
class _TurnTracker:
    current_llm_role: str
    kicked_down: bool = False
    consecutive_errors: int = 0
    readonly_action_streak: int = 0
    readonly_action_total: int = 0
    explored_files: set[str] = field(default_factory=set)
    assistant_media_output: str = ""
    seen_calls: set[str] = field(default_factory=set)
    seen_results: set[str] = field(default_factory=set)
    live_call_ids: dict[str, str] = field(default_factory=dict)
    live_call_counts: dict[str, int] = field(default_factory=dict)
    completed_action_signatures: set[str] = field(default_factory=set)
    completed_action_results: dict[str, str] = field(default_factory=dict)
    repeated_action_rejections: int = 0
    repeated_signature_counts: dict[str, int] = field(default_factory=dict)
    recent_exploration: deque[bool] = field(default_factory=lambda: deque(maxlen=12))
    unverified_finish_rejections: int = 0
    tool_counts: dict[str, int] = field(default_factory=dict)
    stop_reason: str = ""
    current_intent: str = ""
    intents_complete: list[str] = field(default_factory=list)
    goal_complete: bool = False
    deadlock_declared: str = ""
    pending_args: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_start_times: dict[str, float] = field(default_factory=dict)
    recorded_pairs: list[dict[str, Any]] = field(default_factory=list)
    last_error: str = ""
    conversation_error_detail: str = ""
    has_mutated_files: bool = False
    mutated_files: list[str] = field(default_factory=list)
    post_edit_verified: bool = False
    agent_action_turns: int = 0
    seen_llm_turns: set[str] = field(default_factory=set)
    total_tool_calls: int = 0
    duplicate_tool_call_ids: int = 0
    max_ro_streak_seen: int = 0
    total_tool_errors: int = 0
    no_tool_turn_streak: int = 0
    max_no_tool_turn_streak: int = 0
    no_tool_nudge_pending: bool = False
    no_tool_nudges_sent: int = 0
    error_signatures: list[tuple[str, str]] = field(default_factory=list)
    tool_cap_nudge_pending: bool = False
    ro_nudge_pending: bool = False
    ro_nudges_sent: int = 0
    deep_timed_out: bool = False
    overflow_recovery_attempted: bool = False
    final_wrapup_attempted: bool = False
    finish_called: bool = False
    unfinished_exit_nudges: int = 0
    user_denied_execution: bool = False


def run_coding_turn(
    instruction: str,
    *,
    session_id: str | None = None,
    persona: str = "",
    program_id: str | None = None,
    path: str = "",
    model: str | None = None,
    tier: str = "deep",
    gear: str = "",
    tool_band: str = "coding",
    matched_skills: Sequence[str] = (),
    active_story_mode: bool = False,
    subagent: str = "",
    is_plan_turn: bool = False,
    has_active_plan: bool = False,
    temperature: float | None = None,
    max_iterations: int = 50,
    on_progress: Callable[[list[dict[str, Any]]], None] | None = None,
    settings_path: str | None = None,
    persistence_dir: str | None = None,
    task_query: str = "",
    followup_instruction: str = "",
    is_revision_turn: bool = False,
    reuse_session: bool = True,
    conversation_history: Sequence[dict[str, Any]] = (),
    memory_context: str = "",
    turn_directive: str = "",
    prior_coding_turn: bool = False,
    coding_meta: dict[str, Any] | None = None,
    prefetched_results: Sequence[tuple[str, dict[str, Any], str]] = (),
    visual_context: str = "",
    image_data_url: str = "",
    matched_skill_records: Sequence[dict[str, Any]] = (),
    is_continuation: bool = False,
    checkpoint_sink: dict[str, Any] | None = None,
    requested_gear: str = "",
    downshift_reason: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """Run an in-process OpenHands Conversation as the active Program and return `(final_text, tool_pairs)`."""
    from sanctuary.tools import tools as tools_mod
    from sanctuary.utils.utils import _build_tool_calls_pair

    if isinstance(checkpoint_sink, dict):
        checkpoint_sink.pop("run_report", None)
    clean_task = str(instruction or "").strip()
    if not clean_task:
        return "Error: Empty instruction.", []
    tool_scope_query = str(task_query or instruction or "").strip()

    eff_band = "assistant" if tool_band == "assistant" else "coding"
    requires_workspace_action = bool(
        eff_band == "coding"
        and not is_plan_turn
        and has_explicit_coding_action(task_query.strip() or clean_task)
    )
    persisted_objective = str(
        ((coding_meta or {}).get("last_coding_turn") or {}).get("objective") or ""
    )
    persisted_handoff = (coding_meta or {}).get("last_coding_turn") or {}
    persisted_direction = str(persisted_handoff.get("latest_direction") or "")
    coding_preflight = (coding_meta or {}).get("coding_preflight") or {}
    has_preflight_decision = (
        isinstance(coding_preflight, dict)
        and "implementation_required" in coding_preflight
    )
    preflight_requires_mutation = bool(
        has_preflight_decision
        and coding_preflight.get("implementation_required")
    )
    current_uttr_requires_mutation = _requires_workspace_mutation(
        task_query.strip() or clean_task
    )
    # A preflight decision (LLM-classified coding vs conversational) is authoritative:
    # loose keyword matches must not override a "no implementation required" verdict,
    # otherwise purely conversational replies get rejected for lacking an edit.
    requires_workspace_mutation = bool(
        eff_band == "coding"
        and not is_plan_turn
        and (
            preflight_requires_mutation
            if has_preflight_decision
            else (
                current_uttr_requires_mutation
                or (
                    (prior_coding_turn or is_revision_turn or is_continuation)
                    and any(
                        _requires_workspace_mutation(value)
                        for value in (
                            persisted_objective,
                            persisted_direction,
                        )
                    )
                )
            )
        )
    )
    # Preflight "conversational" verdicts must also disarm the keyword-based
    # workspace-action gate, so zero-tool-call conversational turns in coding
    # band aren't nudged/rejected for missing edits (L5888/L5920 gates).
    if has_preflight_decision and not preflight_requires_mutation:
        requires_workspace_action = False
    if is_continuation and eff_band == "coding" and requires_workspace_mutation:
        turn_directive = (
            f"{turn_directive}\n\nIMPLEMENTATION CONTINUATION: The pinned objective requires "
            "a workspace edit. Start by issuing the next edit/tool call; a review-only response "
            "does not complete this continuation."
        ).strip()
    raw_gear = (gear or tier or "deep").strip().lower()
    if raw_gear == "deep_plan":
        eff_gear = "deep"
        is_plan_turn = True
    elif raw_gear in ("local", "fast", "deep", "vision"):
        eff_gear = raw_gear
    else:
        eff_gear = "deep"

    previous_message_ts = next(
        (
            float(message["timestamp"])
            for message in reversed(conversation_history)
            if isinstance(message, dict)
            and message.get("timestamp") is not None
        ),
        None,
    )
    matched_skill_context = ""
    if eff_band != "coding" and matched_skill_records:
        from sanctuary.core.skill_retriever import format_skill_records

        matched_skill_context = format_skill_records(matched_skill_records)
    if not persona.strip():
        persona = program_config.compile_runtime_instructions(
            program_id,
            coding=eff_band == "coding",
            previous_message_ts=previous_message_ts,
        )

    if eff_band == "assistant":
        cwd = SANCTUARY_DIR if os.path.isdir(SANCTUARY_DIR) else os.getcwd()
        focus_rel, path_warning = "", ""
    else:
        cwd, focus_rel, path_warning = tools_mod.resolve_coding_workspace(path)
        if not os.path.isdir(cwd):
            return f"Error: Coding workspace does not exist: {cwd}", []

    cfg = resolve_v1_config(
        model=model,
        subagent=subagent,
        settings_path=settings_path,
        force_local=(eff_gear == "local"),
    )
    if not cfg.get("is_local") and not cfg.get("api_key"):
        host = cfg.get("base_url") or "configured /v1 endpoint"
        reason = cfg.get("key_unavailable_reason") or "no Cloud API key configured"
        return f"Error: [OpenHands · {host}] {reason}", []

    if image_data_url and not cfg.get("is_local") and cfg.get("api_key"):
        try:
            visual = v1_client.chat_completion_step(
                [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    "Summarize all visible UI elements, exact labels, layout alignment, "
                                    "and anomalies for a software engineer in at most 120 words."
                                ),
                            },
                            {"type": "image_url", "image_url": {"url": image_data_url}},
                        ],
                    }
                ],
                tier="vision",
                max_tokens=320,
            )
            summary = str((visual or {}).get("content") or "").strip()
            if summary:
                visual_context = f"[Attached image visual inspection]\n{summary}"
        except Exception as exc:
            return f"Error: [OpenHands] Vision inspection failed: {type(exc).__name__}: {exc}", []

    clean_task, compiled_followup = _compile_turn_input(
        clean_task,
        history=conversation_history,
        coding=eff_band == "coding",
        continuation=is_continuation,
        memory_context=memory_context,
        turn_directive=turn_directive,
        prior_coding_turn=prior_coding_turn,
        coding_meta=coding_meta,
        prefetched_results=prefetched_results,
        visual_context=visual_context,
        matched_skill_context=matched_skill_context,
        cwd=cwd,
        is_local=bool(cfg.get("is_local")),
    )
    if conversation_history:
        followup_instruction = compiled_followup

    cancel_event = threading.Event()
    if cfg.get("is_local"):
        from sanctuary.adapters import vram_orchestrator

        local_model_key = cfg["raw_model"] if cfg.get("raw_model") and cfg["raw_model"] != "local-llm" else None
        if not vram_orchestrator.start_llm(local_model_key, _cancelled=cancel_event):
            return f"Error: [OpenHands · {cfg['base_url']}] Local LLM server failed to start.", []
        if not model or str(model).strip().lower() in ("auto", "default", ""):
            try:
                from sanctuary.runners import local_server

                getter = getattr(local_server, "get_loaded_model_name", None)
                loaded_name = str(getter() or "").strip() if callable(getter) else ""
                if loaded_name:
                    cfg["raw_model"] = loaded_name
                    cfg["litellm_model"] = f"openai/{loaded_name}"
            except Exception:
                pass

    register_sanctuary_openhands_tools()
    if eff_band == "coding" and (not cfg.get("is_local") or subagent):
        register_sanctuary_subagents(cwd, fast_model=cfg.get("fast_litellm_model") or "")

    active_llm, fast_llm, deep_llm = build_openhands_llms(
        cfg,
        gear=eff_gear,
        temperature=temperature,
    )
    if (
        has_active_plan
        and not is_plan_turn
        and not cfg.get("is_local")
        and fast_llm.model != deep_llm.model
    ):
        active_llm = fast_llm

    turn_started_monotonic = time.monotonic()

    turn_context_tokens = _turn_context_tokens(cfg)
    turn_readonly_limit = 12
    if eff_band == "assistant":
        agent_tools = _build_assistant_tools(matched_skills, active_story_mode)
        suffix_parts: list[str] = [
            "Use your structured OpenHands tools when needed (never write raw `[tool_name(...)]` text tags "
            "in your reply), then call `finish` with your concise user-facing response in character."
        ]
        agent_context = AgentContext(
            system_message_suffix="\n\n".join(suffix_parts),
            load_project_skills=False,
            load_user_skills=False,
        )
    else:
        agent_tools = [
            Tool(name=FileEditorTool.name),
            Tool(name=GrepTool.name),
            Tool(name=GlobTool.name),
            Tool(name=TerminalTool.name),
            Tool(name=AskUserTool.name),
        ]
        for extra_tool in _build_assistant_tools(matched_skills, False):
            if all(tool.name != extra_tool.name for tool in agent_tools):
                agent_tools.append(extra_tool)
        if not cfg.get("is_local"):
            agent_tools.append(Tool(name=TaskToolSet.name))
        if has_active_plan:
            agent_tools.append(Tool(name=UpdatePlanStepTool.name))

        if subagent:
            matched_def = next(
                (d for d in get_registered_agent_definitions() if d.name == subagent),
                None,
            )
            if matched_def is not None and matched_def.tools:
                agent_tools = [Tool(name=t) for t in matched_def.tools]
                if all(t.name != AskUserTool.name for t in agent_tools):
                    agent_tools.append(Tool(name=AskUserTool.name))

        tool_names = [tool.name for tool in agent_tools]
        duplicates = {name for name in tool_names if tool_names.count(name) > 1}
        if duplicates:
            raise ValueError(f"Duplicate tool names found: {sorted(duplicates)}")

        suffix_parts = [f"Repository root: `{cwd}`."]
        if focus_rel:
            suffix_parts.append(f"Primary focus path: `{focus_rel}`.")
        if path_warning:
            suffix_parts.append(f"Note: {path_warning}")
        if not is_plan_turn:
            suffix_parts.append(_INTENT_TURN_PROMPT)
        if is_plan_turn:
            suffix_parts.append(
                "PLAN MODE IS ACTIVE: Inspect the codebase read-only using `file_editor` (`view`), `grep`, `glob`, "
                "`web_search`, and `read_webpage`. Do NOT modify files or run mutating commands. "
                "Present your final plan wrapped inside a fenced ```sanctuary-plan block so the user can review and click Proceed."
            )
        else:
            suffix_parts.append(
                "Use an actual tool call for every workspace action; never claim commands, edits, commits, tests, or pushes that were not emitted and observed. "
                "Verify touched code via `terminal` (`" + workspace_python(cwd) + "` / `node --test`), "
                "Large terminal and file-read results can be retrieved by event-ID path with `file_editor` view ranges. "
                "Exercise every new UI handler/endpoint in a test (bundling alone does not catch missing ES imports or runtime ReferenceErrors). "
                "Always use forward slashes in terminal paths (e.g. .venv/Scripts/python.exe, never backslashes). "
                "rebuild packaged artifacts before `finish` when touched "
                "(`node scripts/buildWeb.js` for `packages/*/web/`; "
                "`.venv/Scripts/python.exe packages/browser/gecko/bootstrap_gecko.py --rebrand-dist dist/browser/lm-sanctuary` "
                "+ clear `data/browser/gecko_profile/startupCache` for `packages/browser/gecko/`), "
                "and call `finish` with your concise user-facing response in character."
            )
            if has_active_plan:
                suffix_parts.append(
                    "APPROVED PLAN ACTIVE: Do NOT re-explore the repository or re-read files already named in the plan. "
                    "Open the exact target file for the next pending step and apply edits immediately with `file_editor`, "
                    "calling `update_plan_step` as you complete each step."
                )
            else:
                suffix_parts.append(
                    ("Diagnose root cause in 2–4 read-only calls before editing; " if cfg.get("is_local") else "")
                    + "when you locate the target code, edit it immediately with `file_editor` rather than over-exploring. "
                    "Fix the root mechanism rather than copying legacy workarounds. "
                    "Search broadly in one call with grep alternation (e.g. 'sym_a|sym_b|caller') "
                    "and read 150–300 line ranges in file_editor view instead of 30-line slices."
                )
        if not is_plan_turn and not cfg.get("is_local"):
            suffix_parts.append(
                "Batch independent read-only calls in parallel; for multi-layer tasks (3+ subsystems), "
                "delegate self-contained layers to TaskToolSet workers."
            )
        if is_revision_turn and not is_plan_turn:
            suffix_parts.append(
                "Revision turn: the user is iterating on prior work. Open the previously edited file(s) "
                "directly at the relevant lines instead of re-searching the repository."
            )
        _oasis_probe = f"{task_query}\n{clean_task}\n{focus_rel}".lower()
        if (
            any(
                tok in _oasis_probe
                for tok in (
                    "[shared oasis form:",
                    "oasis",
                    "core:",
                    "sanctuary:",
                    "staging:",
                    ".oesm",
                    ".oesp",
                    ".oesl",
                    ".opak",
                )
            )
            or _needs_oasis_mcp(_oasis_probe)
        ):
            suffix_parts.append(
                "Oasis fast path: plugins live at `packages/oasis/plugins/{core.oesm,sanctuary.oesp,staging.oesl}/records/<plural>/` "
                "(never `engine/plugins` or singular `records/object`). Run `python -m oasis.cli inspect --form <ns:id>` "
                "(or `list-forms`) via `terminal` FIRST instead of scanning directories, and load `invoke_skill(name=\"oasis-modeling\")` "
                "for 3D mesh / Blender / PBR bake pipelines (`python -m oasis.cli build-prop`)."
            )
        from sanctuary.core.program_config import load_agents_md

        agents_md = load_agents_md(cwd)
        if cfg.get("is_local"):
            agents_md = program_config.extract_agents_rules(agents_md)
        elif agents_md and "</rules>" in agents_md:
            agents_md = agents_md.split("</rules>", 1)[1].strip()
        if agents_md:
            suffix_parts.append(f"# WORKSPACE AGENTS.MD\n{agents_md}")
        if cfg.get("is_local"):
            suffix_parts.append(
                "# LOCAL TOOL OUTPUT CONTRACT\n"
                "When using a tool, output exactly one `<function=NAME>...</function>` block with "
                "`<parameter=KEY>VALUE</parameter>` fields. Never output JSON tool_calls, markdown "
                "fences, `<tool_call>`, prose before/after the call, or a function-shaped example, "
                "except an optional `RESUME: ... NEXT: ...` line followed by your `Intent <Letter>: <short vow>.` line. "
                "After verification, call `<function=finish>` with one `message` parameter."
            )
        if cfg.get("is_local"):
            suffix_parts.append(
                f"FOCUS: prefer exact paths and line ranges from the handoff; aim to diagnose within ~{_exploration_file_budget(turn_context_tokens)}–8 files before editing or reporting your root-cause diagnosis."
            )
        if persona and persona.strip():
            suffix_parts.append(
                "# ASSISTANT IDENTITY & VOICE (MANDATORY)\n"
                "Use the persona above verbatim in every direct reply, `ask_user`, and `finish` message."
            )
        disabled_skills = compute_disabled_project_skills(
            cwd,
            task_query.strip() or clean_task,
            focus_path=focus_rel,
            subagent_name=subagent or None,
            is_local=bool(cfg.get("is_local")),
        )
        agent_context = AgentContext(
            system_message_suffix="\n".join(suffix_parts),
            load_project_skills=True,
            load_user_skills=False,
            disabled_skills=disabled_skills,
        )

    keep_first = 2 if cfg.get("is_local") else 4
    condenser = _build_compaction_pipeline(
        cfg,
        fast_llm,
        keep_first=keep_first,
    )
    active_mcp_servers = (
        _resolve_oasis_mcp_config()
        if (eff_band == "coding" and not is_plan_turn and _needs_oasis_mcp(tool_scope_query))
        else {}
    )
    agent_persona = persona.strip() or None
    agent_kwargs: dict[str, Any] = {
        "llm": active_llm,
        "persona": agent_persona,
        "include_default_tools": ["FinishTool"],
        "security_policy_filename": "",
        "system_prompt_kwargs": {"llm_security_analyzer": False},
        "tools": agent_tools,
        "agent_context": agent_context,
        "condenser": condenser,
    }
    if active_mcp_servers:
        agent_kwargs["mcp_config"] = active_mcp_servers
    agent = Agent(**agent_kwargs)

    baton_enabled = bool(
        not cfg.get("is_local")
        and eff_band == "coding"
        and not is_plan_turn
        and not subagent
        and fast_llm.model != deep_llm.model
    )
    initial_llm_role = (
        "local"
        if cfg.get("is_local")
        else ("fast" if (fast_llm.model != deep_llm.model and active_llm is fast_llm) else "deep")
    )
    tr = _TurnTracker(current_llm_role=initial_llm_role)
    debug_events: list[dict[str, Any]] = []
    exploration_file_limit = _exploration_file_budget(turn_context_tokens)
    conversation: Any = None
    checkpoint_box: dict[str, Any] = {"ckpt": None, "rollback": None, "attempted": False}
    if session_id:
        with _ACTIVE_LOCK:
            _LAST_ROLLBACK_RESULTS.pop(session_id, None)

    def switch_working_llm(llm: LLM, role: str) -> None:
        conversation.switch_llm(llm)
        tr.current_llm_role = role
        _set_session_harness_model(session_id, llm.model)

    def on_event(event: Any) -> None:
        debug_events.append(event.model_dump(mode="json", exclude_none=True))
        _offload_observation_event(event, cwd)
        if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
            _signal_conversation_cancel(conversation)
            return
        if ConversationErrorEvent is not None and isinstance(event, ConversationErrorEvent):
            detail = str(getattr(event, "detail", "") or getattr(event, "code", "") or "").strip()
            if detail:
                tr.conversation_error_detail = detail
                _set_session_harness_state(
                    session_id,
                    "error",
                    phase="coding",
                    detail=detail,
                )
            return
        if isinstance(event, MessageEvent) and event.source == "agent":
            turn_key = str(getattr(event, "llm_response_id", "") or event.id)
            previous_intent = tr.current_intent
            _update_intent_state(tr, event)
            if tr.current_intent and tr.current_intent != previous_intent and session_id:
                _set_session_harness_state(
                    session_id,
                    "running",
                    phase="coding",
                    detail=tr.current_intent,
                    intent=tr.current_intent,
                )
            if turn_key not in tr.seen_llm_turns:
                tr.seen_llm_turns.add(turn_key)
                tr.agent_action_turns += 1
                tr.no_tool_turn_streak += 1
                tr.max_no_tool_turn_streak = max(
                    tr.max_no_tool_turn_streak,
                    tr.no_tool_turn_streak,
                )
                if (
                    eff_band == "coding"
                    and not is_plan_turn
                    and tr.no_tool_turn_streak >= 4
                    and tr.no_tool_nudges_sent < 2
                    and not tr.final_wrapup_attempted
                    and not tr.no_tool_nudge_pending
                    and conversation is not None
                ):
                    tr.no_tool_nudge_pending = True
                    try:
                        conversation.pause()
                    except Exception:
                        pass

        elif isinstance(event, ActionEvent) and event.action is not None:
            previous_intent = tr.current_intent
            _update_intent_state(tr, event)
            if tr.current_intent and tr.current_intent != previous_intent and session_id:
                _set_session_harness_state(
                    session_id, "running", phase="coding", intent=tr.current_intent
                )
            call_id = str(event.tool_call_id or event.id)
            turn_key = str(getattr(event, "llm_response_id", "") or call_id)
            if turn_key not in tr.seen_llm_turns:
                tr.seen_llm_turns.add(turn_key)
                tr.agent_action_turns += 1
            tr.no_tool_turn_streak = 0
            tr.no_tool_nudge_pending = False
            t_name = str(event.tool_name or "tool")
            args = _summarize_action_args(event.tool_name, event.action)
            if call_id in tr.seen_calls:
                if call_id not in tr.seen_results:
                    tr.duplicate_tool_call_ids += 1
                    return
                tr.seen_calls.remove(call_id)
                tr.seen_results.remove(call_id)
            tr.seen_calls.add(call_id)
            live_call_id = _next_live_call_id(call_id, tr.live_call_counts)
            tr.live_call_ids[call_id] = live_call_id
            if t_name == "finish":
                tr.finish_called = True
                _update_intent_state(tr, event)
            else:
                tr.total_tool_calls += 1
                tr.tool_counts[t_name] = tr.tool_counts.get(t_name, 0) + 1
            tr.pending_args[call_id] = args
            tr.pending_start_times[call_id] = time.monotonic()
            if (
                eff_band == "coding"
                and not is_plan_turn
                and not tr.final_wrapup_attempted
                and not tr.tool_cap_nudge_pending
                and tr.total_tool_calls >= max_tool_calls
                and conversation is not None
            ):
                tr.tool_cap_nudge_pending = True
                try:
                    conversation.pause()
                except Exception:
                    pass

            if (
                eff_band == "coding"
                and not subagent
                and not is_plan_turn
                and not checkpoint_box["attempted"]
                and not is_readonly_action(event)
            ):
                checkpoint_box["attempted"] = True
                checkpoint_box["ckpt"] = turn_checkpoint.capture_workspace_checkpoint(
                    cwd,
                    session_id=session_id or "",
                )

            if is_readonly_action(event):
                tr.readonly_action_streak += 1
                tr.readonly_action_total += 1
                explored_path = str(args.get("path") or "").replace("\\", "/").strip()
                if explored_path and t_name in ("file_editor", "read_file", "view_file"):
                    tr.explored_files.add(explored_path.casefold())
                if tr.readonly_action_streak > tr.max_ro_streak_seen:
                    tr.max_ro_streak_seen = tr.readonly_action_streak
            else:
                tr.readonly_action_streak = 0

            # Nudge at 8 consecutive read-only calls, and again at 14, to force an edit
            if (
                eff_band == "coding"
                and not is_plan_turn
                and not tr.final_wrapup_attempted
                and not tr.tool_cap_nudge_pending
                and not tr.ro_nudge_pending
                and tr.ro_nudges_sent < 2
                and tr.readonly_action_streak >= 12
                and conversation is not None
            ):
                tr.ro_nudge_pending = True
                try:
                    conversation.pause()
                except Exception:
                    pass

            # Only abort if it STILL ignores two nudges and hits 20 consecutive read-only calls
            if (
                eff_band == "coding"
                and not is_plan_turn
                and not tr.final_wrapup_attempted
                and not tr.tool_cap_nudge_pending
                and not tr.ro_nudge_pending
                and tr.readonly_action_streak >= 20
                and conversation is not None
            ):
                tr.tool_cap_nudge_pending = True
                tr.stop_reason = "ro_streak_limit"
                try:
                    conversation.pause()
                except Exception:
                    pass

            if (
                baton_enabled
                and tr.current_llm_role == "fast"
                and not tr.kicked_down
                and not tr.deep_timed_out
                and conversation is not None
                and tr.readonly_action_streak >= 12
            ):
                switch_working_llm(deep_llm, "deep")
                tr.kicked_down = True

            if session_id:
                with tools_mod.session_tool_calls_lock:
                    lst = tools_mod.session_tool_calls.setdefault(session_id, [])
                    if not any(item.get("id") == live_call_id for item in lst):
                        lst.append(
                            {
                                "id": live_call_id,
                                "name": t_name,
                                "args": args,
                                "status": "running",
                                "response": "",
                                "intent": tr.current_intent,
                                "start_time": time.time(),
                            }
                        )

        elif isinstance(event, _RESULT_EVENT_TYPES):
            call_id = str(getattr(event, "tool_call_id", "") or getattr(event, "action_id", "") or event.id)
            if call_id in tr.seen_results:
                return
            tr.seen_results.add(call_id)
            live_call_id = tr.live_call_ids.get(call_id, call_id)
            obs = getattr(event, "observation", None)
            is_agent_err = bool(AgentErrorEvent is not None and isinstance(event, AgentErrorEvent))
            out_text = _extract_observation_text(event)
            if is_agent_err and not out_text:
                out_text = str(getattr(event, "error", "") or "Agent error")[:2000]
            is_err = bool(isinstance(event, UserRejectObservation) or is_agent_err or getattr(obs, "is_error", False))
            t_name = str(getattr(event, "tool_name", "error") or "error")
            if (
                not tr.user_denied_execution
                and _is_unverified_finish(
                    t_name,
                    requires_workspace_mutation=requires_workspace_mutation,
                    has_mutated_files=tr.has_mutated_files,
                )
            ):
                # Observational only: record the unverified finish; never block the tool.
                tr.unverified_finish_rejections += 1
            if is_err and out_text:
                tr.last_error = out_text
            if is_err and t_name != "finish":
                tr.total_tool_errors += 1
                sig = _harness_error_code(out_text)
                if sig:
                    tr.error_signatures.append((t_name, sig))
            args = tr.pending_args.pop(call_id, {})
            tr.pending_start_times.pop(call_id, None)
            if isinstance(event, UserRejectObservation) and (
                "That action already completed" in out_text
                or "STOP REPEATING THE SAME TOOL" in out_text
            ):
                tr.recent_exploration.append(True)
            elif not is_err and (
                t_name in ("grep", "glob")
                or (t_name == "file_editor" and args.get("command") == "view")
                or (t_name == "terminal" and _is_readonly_shell_cmd(str(args.get("command") or "")))
            ):
                tr.recent_exploration.append(False)
            if not is_err and t_name:
                signature = _action_signature(t_name, args)
                tr.completed_action_signatures.add(signature)
                tr.completed_action_results[signature] = _completed_action_result(
                    out_text,
                    getattr(event, "id", ""),
                )
                if t_name != "finish":
                    tr.repeated_action_rejections = 0
            if t_name == "finish":
                tr.finish_called = not is_err
            else:
                if is_agent_err:
                    tr.agent_action_turns += 1
                if is_err:
                    tr.consecutive_errors += 1
                    if (
                        baton_enabled
                        and tr.current_llm_role == "fast"
                        and not tr.kicked_down
                        and not tr.deep_timed_out
                        and tr.consecutive_errors >= 2
                        and conversation is not None
                    ):
                        switch_working_llm(deep_llm, "deep")
                        tr.kicked_down = True
                    if (
                        tr.consecutive_errors >= 4
                        and not tr.final_wrapup_attempted
                        and conversation is not None
                    ):
                        tr.tool_cap_nudge_pending = True
                        tr.stop_reason = "consecutive_tool_errors"
                        try:
                            conversation.pause()
                        except Exception:
                            pass
                else:
                    tr.consecutive_errors = 0
                    if (
                        (t_name == "file_editor" and args.get("command") in ("create", "str_replace", "insert", "undo_edit"))
                        or (
                            t_name == "terminal"
                            and not _is_readonly_shell_cmd(str(args.get("command") or ""))
                        )
                    ):
                        tr.has_mutated_files = True
                        try:
                            fe_tool = (getattr(agent, "tools_map", None) or {}).get(FileEditorTool.name)
                            fe_exec = getattr(fe_tool, "executor", None)
                            if fe_exec is not None and hasattr(fe_exec, "_view_cache"):
                                with fe_exec._cache_lock:
                                    fe_exec._view_cache.clear()
                        except Exception:
                            pass

                        # Workspace changed: invalidate cached pre-mutation observations so verification re-runs fresh!
                        tr.completed_action_signatures.clear()
                        tr.completed_action_results.clear()
                        tr.repeated_signature_counts.clear()
                        tr.repeated_action_rejections = 0
                        tr.recent_exploration.clear()
                        _reset_exploration_budget(tr.explored_files)
                        tr.readonly_action_streak = 0
                        tr.readonly_action_total = 0
                        tr.ro_nudges_sent = 0
                        mut_p = str(args.get("path") or "").strip().replace("\\", "/")
                        if mut_p and mut_p not in tr.mutated_files:
                            tr.mutated_files.append(mut_p)
                    if (
                        baton_enabled
                        and tr.current_llm_role == "deep"
                        and not tr.kicked_down
                        and not is_plan_turn
                        and fast_llm.model != deep_llm.model
                        and conversation is not None
                        and cfg.get("routing_policy") in ("eco_flash", "auto")
                        and (
                            (t_name == "file_editor" and args.get("command") in ("create", "str_replace", "insert"))
                            or (
                                t_name == "terminal"
                                and "oasis.cli" in str(args.get("command") or "")
                                and not _is_readonly_shell_cmd(str(args.get("command") or ""))
                            )
                        )
                    ):
                        switch_working_llm(fast_llm, "fast")

            if (
                eff_band == "assistant"
                and not is_err
                and t_name in ("generate_local_image", "apply_comfy_workflow")
                and out_text
                and conversation is not None
            ):
                tr.assistant_media_output = out_text
                try:
                    conversation.pause()
                except Exception:
                    pass

            if session_id:
                # Fix tool-count flash: if the live list was popped/replaced
                # (turn finished), drop the late result instead of resurrecting
                # a residual list between turns.
                with tools_mod.session_tool_calls_lock:
                    lst = tools_mod.session_tool_calls.get(session_id)
                    if lst is None:
                        pass
                    else:
                        matched = next((item for item in reversed(lst) if item.get("id") == live_call_id), None)
                        status_label = "error" if is_err else "done"
                        if matched is not None:
                            matched["status"] = status_label
                            matched["response"] = out_text[:1500]
                            matched["duration"] = round(
                                time.time() - float(matched.get("start_time") or time.time()), 2
                            )

            tr.recorded_pairs.extend(_build_tool_calls_pair(t_name, args, out_text[:1500], idx=len(tr.recorded_pairs)))
            if on_progress is not None:
                try:
                    on_progress(list(tr.recorded_pairs))
                except Exception:
                    pass

    # Non-positive max_iterations (0) disables the step and tool-call caps;
    # stuck detection, cancellation, and the finish nudge remain the safety nets.
    max_steps = 45 if int(max_iterations) <= 0 else max(5, int(max_iterations))
    max_tool_calls = max(24, int(max_steps * 2))
    mcp_key = tuple(sorted((k, str(v.get("url") or "")) for k, v in active_mcp_servers.items()))
    can_cache = bool(reuse_session and session_id and eff_band == "coding" and not subagent and not persistence_dir)
    cache_key = (
        cwd,
        cfg["litellm_model"],
        cfg.get("base_url") or "",
        bool(cfg.get("is_local")),
        bool(is_plan_turn),
        bool(has_active_plan),
        str(program_id or ""),
        persona.strip(),
        mcp_key,
    )
    callback_box: dict[str, Any] = {"fn": on_event}

    def _dispatch_event(ev: Any) -> None:
        fn = callback_box.get("fn")
        if fn is not None:
            fn(ev)

    reused_conv = False
    stale_to_close: list[Any] = []
    if can_cache:
        with _CONV_CACHE_LOCK:
            stale_to_close.extend(_prune_expired_conversations_locked(time.monotonic()))
            cached = _CONV_CACHE.get(session_id)
            if cached is not None and not cached.get("in_use"):
                c_conv = cached.get("conv")
                c_status = getattr(getattr(c_conv, "state", None), "execution_status", None)
                if cached.get("key") == cache_key and c_status in (
                    ConversationExecutionStatus.FINISHED,
                    ConversationExecutionStatus.IDLE,
                ):
                    cached["in_use"] = True
                    cached["last_used"] = time.monotonic()
                    _CONV_CACHE.move_to_end(session_id)
                    conversation = c_conv
                    agent = cached["agent"]
                    fast_llm = cached["fast_llm"]
                    deep_llm = cached["deep_llm"]
                    active_llm = fast_llm if (
                        eff_gear == "fast"
                        or (has_active_plan and not is_plan_turn and not cfg.get("is_local") and fast_llm.model != deep_llm.model)
                    ) else deep_llm
                    tr.current_llm_role = (
                        "local"
                        if cfg.get("is_local")
                        else ("fast" if (fast_llm.model != deep_llm.model and active_llm is fast_llm) else "deep")
                    )
                    callback_box = cached["callback_box"]
                    callback_box["fn"] = on_event
                    reused_conv = True
                else:
                    _CONV_CACHE.pop(session_id, None)
                    stale_to_close.append(c_conv)
    for old_conv in stale_to_close:
        _close_conv_quietly(old_conv)

    conv_kwargs: dict[str, Any] = {
        "agent": agent,
        "workspace": cwd,
        "callbacks": [_dispatch_event],
        "visualizer": None,
        "stuck_detection": True,
        "max_iteration_per_run": max_steps,
        "delete_on_close": not bool(persistence_dir),
    }
    if persistence_dir:
        os.makedirs(persistence_dir, exist_ok=True)
        conv_kwargs["persistence_dir"] = persistence_dir

    try:
        from sanctuary.runners.runner import cancelled_sessions
    except Exception:
        cancelled_sessions = set()

    use_confirm_mutations = is_plan_turn or cfg["security_preset"] == "ask_always"

    def _requires_action_confirmation(act_ev: ActionEvent) -> bool:
        t_name = str(getattr(act_ev, "tool_name", "") or "")
        if t_name in ("finish", "ask_user", "think"):
            return False
        action_obj = getattr(act_ev, "action", None)
        sig = _action_signature(t_name, _summarize_action_args(t_name, action_obj))
        if sig in tr.completed_action_signatures:
            return True
        if t_name == "file_editor" and getattr(action_obj, "command", "") == "view":
            return False
        if is_readonly_action(act_ev):
            return False
        return use_confirm_mutations

    run_entry: dict[str, Any] | None = None
    final_text = ""
    exec_status = ConversationExecutionStatus.FINISHED
    turn_failed_or_cancelled = False
    _ctx_token = _ACTIVE_TURN_CONTEXT_TOKENS.set(turn_context_tokens)
    try:
        if reused_conv and conversation is not None:
            conversation.max_iteration_per_run = max_steps
            conversation.switch_llm(active_llm)
        else:
            conversation = Conversation(**conv_kwargs)
        if hasattr(conversation, "set_security_analyzer"):
            conversation.set_security_analyzer(
                SanctuarySecurityAnalyzer(predicate=_requires_action_confirmation)
            )
            conversation.set_confirmation_policy(ConfirmRisky(threshold=SecurityRisk.HIGH))
        else:
            conversation.set_confirmation_policy(
                AlwaysConfirm() if use_confirm_mutations else NeverConfirm()
            )

        term_execs: list[Any] = []
        try:
            t_map = getattr(agent, "tools_map", None) or {}
            t_tool = t_map.get(TerminalTool.name)
            if t_tool is not None and getattr(t_tool, "executor", None) is not None:
                term_execs.append(t_tool.executor)
        except Exception:
            pass
        run_entry = {
            "conv": conversation,
            "cancel_event": cancel_event,
            "executors": term_execs,
            "checkpoint_box": checkpoint_box,
        }
        _register_run(session_id, run_entry)
        turn_msg = ((followup_instruction or "").strip() or clean_task) if reused_conv else clean_task
        conversation.send_message(turn_msg)
        _set_session_harness_state(session_id, "running", model="")
        _set_session_harness_model(session_id, active_llm.model)
        transient_retries = 0
        while not cancel_event.is_set() and not (session_id and session_id in cancelled_sessions):
            if tr.agent_action_turns >= max_steps and not tr.final_wrapup_attempted:
                tr.final_wrapup_attempted = True
                tr.stop_reason = "step_limit"
                _set_session_harness_state(session_id, "settling", detail="step limit wrap-up")
                tr.no_tool_nudge_pending = False
                if conversation.state.execution_status == ConversationExecutionStatus.ERROR:
                    conversation.state.execution_status = ConversationExecutionStatus.IDLE
                conversation.max_iteration_per_run = 3
                conversation.send_message(
                    (
                        "Hard step limit reached. State that you had to stop, then call `finish` immediately. "
                        "Use exactly this shape and no surrounding text: "
                        "<function=finish><parameter=message>Completed work, verification status, and remaining work.</parameter></function>"
                    )
                    if cfg.get("is_local")
                    else (
                        "Hard step limit reached. State in first person that you had to stop. Do NOT call any exploration or shell tools — "
                        "call `finish` immediately with a concise summary of completed work, modified files, verification status, and remaining steps."
                    )
                )
                continue
            if tr.agent_action_turns >= max_steps + 3:
                exec_status = ConversationExecutionStatus.ERROR
                tr.last_error = f"Agent reached maximum step limit ({max_steps}) without calling finish."
                break

            if not tr.final_wrapup_attempted:
                conversation.max_iteration_per_run = max(2, max_steps - tr.agent_action_turns)

            try:
                conversation.run()
            except Exception as run_exc:
                is_timeout = _is_timeout_llm_error(run_exc)
                is_overflow = _is_context_overflow_error(run_exc)
                if is_timeout and tr.current_llm_role == "deep":
                    tr.deep_timed_out = True
                is_cancelled = cancel_event.is_set() or (session_id and session_id in cancelled_sessions)
                if is_overflow and not tr.overflow_recovery_attempted and not is_cancelled:
                    tr.overflow_recovery_attempted = True
                    _set_session_harness_state(
                        session_id,
                        "settling",
                        detail="context overflow recovery",
                    )
                    if conversation.state.execution_status == ConversationExecutionStatus.ERROR:
                        conversation.state.execution_status = ConversationExecutionStatus.IDLE
                    conversation.condense()
                    conversation.send_message(
                        "Context overflow recovery completed. Use the pinned handoff and continue "
                        "the original next action; do not repeat completed calls."
                    )
                    continue
                if (
                    _is_transient_llm_error(run_exc)
                    and transient_retries < len(_TRANSIENT_RETRY_DELAYS)
                    and not is_cancelled
                ):
                    delay = float(_TRANSIENT_RETRY_DELAYS[transient_retries])
                    transient_retries += 1
                    print(
                        f"[OpenHands] Transient LLM error (retry {transient_retries}/{len(_TRANSIENT_RETRY_DELAYS)} in {delay:.0f}s): {type(run_exc).__name__}",
                        flush=True,
                    )
                    slept = 0.0
                    while slept < delay:
                        if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
                            raise InterruptedError("Coding session cancelled by user request.") from run_exc
                        chunk = min(0.25, delay - slept)
                        time.sleep(chunk)
                        slept += chunk
                    if conversation.state.execution_status == ConversationExecutionStatus.ERROR:
                        conversation.state.execution_status = ConversationExecutionStatus.IDLE
                        tr.conversation_error_detail = ""
                    if is_timeout:
                        try:
                            conversation.condense()
                            print("[OpenHands] Condensed conversation history before transient retry.", flush=True)
                        except Exception:
                            pass
                    if (
                        transient_retries >= 1
                        and tr.current_llm_role == "deep"
                        and fast_llm.model != deep_llm.model
                    ):
                        switch_working_llm(fast_llm, "fast")
                    continue
                if (
                    is_timeout
                    and not tr.final_wrapup_attempted
                    and not is_cancelled
                    and (len(tr.recorded_pairs) > 0 or tr.has_mutated_files or is_plan_turn)
                ):
                    tr.final_wrapup_attempted = True
                    tr.stop_reason = "timeout"
                    _set_session_harness_state(session_id, "settling", detail="timeout wrap-up")
                    if conversation.state.execution_status == ConversationExecutionStatus.ERROR:
                        conversation.state.execution_status = ConversationExecutionStatus.IDLE
                        tr.conversation_error_detail = ""
                    try:
                        conversation.condense()
                    except Exception:
                        pass
                    if tr.current_llm_role == "deep" and fast_llm.model != deep_llm.model:
                        switch_working_llm(fast_llm, "fast")
                    conversation.max_iteration_per_run = 2
                    conversation.send_message(
                        "An upstream LLM timeout occurred. State in first person that you had to stop. Do NOT call any exploration or shell tools — "
                        "call `finish` immediately with a concise summary of the work completed so far, any files modified, "
                        "verification status, and what remains."
                    )
                    continue
                raise

            if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
                raise InterruptedError("Coding session cancelled by user request.")

            exec_status = conversation.state.execution_status
            if exec_status != ConversationExecutionStatus.ERROR:
                transient_retries = 0
            if tr.assistant_media_output and exec_status == ConversationExecutionStatus.PAUSED:
                final_text = tr.assistant_media_output
                exec_status = ConversationExecutionStatus.FINISHED
                break
            if tr.tool_cap_nudge_pending and exec_status == ConversationExecutionStatus.PAUSED:
                tr.tool_cap_nudge_pending = False
                tr.ro_nudge_pending = False
                tr.final_wrapup_attempted = True
                tr.stop_reason = "tool_limit"
                _set_session_harness_state(session_id, "settling", detail="tool cap wrap-up")
                if tr.current_llm_role == "fast" and deep_llm.model != fast_llm.model:
                    switch_working_llm(deep_llm, "deep")
                conversation.max_iteration_per_run = 3
                conversation.send_message(
                    f"Hard tool-call limit reached ({tr.total_tool_calls}/{max_tool_calls}). State in first person that you had to stop. Do NOT call any exploration or shell tools — "
                    "call `finish` immediately with a concise summary of the work completed, files modified, and what remains."
                )
                continue
            if tr.no_tool_nudge_pending and exec_status == ConversationExecutionStatus.PAUSED:
                tr.no_tool_nudge_pending = False
                tr.no_tool_turn_streak = 0
                tr.no_tool_nudges_sent += 1
                conversation.send_message(
                    (
                        "You made four model turns without a tool call. "
                        "Call the next required tool now. If complete, emit exactly "
                        "<function=finish><parameter=message>Completed work and verification status.</parameter></function>. "
                        "Do not emit JSON, markdown fences, narration, or text around the function block."
                    )
                    if cfg.get("is_local")
                    else (
                        "You made four model turns without a tool call. "
                        "Invoke the next required tool immediately, or call `finish` if the requested work is complete."
                    )
                )
                continue
            if tr.ro_nudge_pending and exec_status == ConversationExecutionStatus.PAUSED:
                tr.ro_nudge_pending = False
                tr.ro_nudges_sent += 1
                tr.readonly_action_streak = 0
                if tr.ro_nudges_sent == 1:
                    conversation.send_message(
                        f"EXPLORATION LIMIT REACHED ({len(tr.explored_files)} files inspected, "
                        f"{tr.readonly_action_total} read-only calls). Stop searching and reading files. "
                        "Apply your target edit using `file_editor` (`str_replace` / `create`) right now, "
                        "or call `ask_user` if you are missing required information."
                    )
                else:
                    conversation.send_message(
                        f"FINAL WARNING ({tr.readonly_action_total} read-only calls): Do NOT call `grep`, `glob`, or `file_editor(view)` again. "
                        "Either apply an edit immediately or call `finish` with your findings."
                    )
                continue


            if exec_status == ConversationExecutionStatus.ERROR:
                if (
                    _is_context_overflow_error(tr.conversation_error_detail)
                    and not tr.overflow_recovery_attempted
                ):
                    tr.overflow_recovery_attempted = True
                    _set_session_harness_state(
                        session_id,
                        "settling",
                        detail="context overflow recovery",
                    )
                    tr.conversation_error_detail = ""
                    if conversation.state.execution_status == ConversationExecutionStatus.ERROR:
                        conversation.state.execution_status = ConversationExecutionStatus.IDLE
                    conversation.condense()
                    conversation.send_message(
                        "Context overflow recovery completed. Continue from the pinned handoff "
                        "without repeating completed actions."
                    )
                    continue
                is_max_iters = "maximum iterations" in tr.conversation_error_detail.lower()
                if (
                    is_max_iters
                    and not tr.final_wrapup_attempted
                    and eff_band == "coding"
                    and (len(tr.recorded_pairs) > 0 or tr.has_mutated_files or is_plan_turn)
                ):
                    tr.final_wrapup_attempted = True
                    tr.stop_reason = "step_limit"
                    tr.conversation_error_detail = ""
                    if tr.current_llm_role == "fast" and deep_llm.model != fast_llm.model:
                        switch_working_llm(deep_llm, "deep")
                    conversation.max_iteration_per_run = 3
                    conversation.send_message(
                        "Step budget reached. State in first person that you had to stop. Do NOT call any exploration or shell tools — call `finish` immediately "
                        "with a concise summary of the changes applied (or your plan if in plan mode)."
                    )
                    continue

            if exec_status == ConversationExecutionStatus.STUCK:
                if baton_enabled and tr.current_llm_role == "fast" and not tr.kicked_down:
                    switch_working_llm(deep_llm, "deep")
                    tr.kicked_down = True
                    conversation.send_message(
                        "Execution got stuck on the fast model. Diagnose the root cause, verify carefully, and call `finish` with your response."
                    )
                    continue

            if exec_status == ConversationExecutionStatus.WAITING_FOR_CONFIRMATION:
                _set_session_harness_state(session_id, "waiting_for_confirmation")
                pending = ConversationState.get_unmatched_actions(conversation.state.events)
                repeated = [
                    (
                        action,
                        _action_signature(
                            str(getattr(action, "tool_name", "") or ""),
                            _summarize_action_args(
                                str(getattr(action, "tool_name", "") or ""),
                                getattr(action, "action", None),
                            ),
                        ),
                    )
                    for action in pending
                    if _action_signature(
                        str(getattr(action, "tool_name", "") or ""),
                        _summarize_action_args(
                            str(getattr(action, "tool_name", "") or ""),
                            getattr(action, "action", None),
                        ),
                    )
                    in tr.completed_action_signatures
                ]
                if repeated:
                    rep_sig = repeated[0][1]
                    sig_hits = tr.repeated_signature_counts.get(rep_sig, 0) + 1
                    tr.repeated_signature_counts[rep_sig] = sig_hits
                    tr.repeated_action_rejections += 1
                    prior_result = tr.completed_action_results.get(rep_sig, "")
                    if sig_hits >= 3 or tr.repeated_action_rejections >= 4:
                        conversation.reject_pending_actions(
                            _duplicate_action_rejection(prior_result, repeated=True)
                        )
                        exec_status = ConversationExecutionStatus.ERROR
                        tr.final_wrapup_attempted = True
                        tr.stop_reason = "repeated_action_loop"
                        final_text = _format_repeated_action_stop(tr.recorded_pairs)
                        tr.last_error = "Repeated action loop stopped after prior observation replay."
                        break
                    rej_msg = _duplicate_action_rejection(prior_result)
                    if tr.repeated_action_rejections >= 2:
                        rej_msg += "\n\nSeveral recent reads repeated completed actions. Use the prior observations; apply the next edit if supported, or identify the specific missing fact before reading more."
                    conversation.reject_pending_actions(rej_msg)
                    if sum(tr.recent_exploration) >= 1 or tr.repeated_action_rejections >= 1:
                        tr.recent_exploration.clear()
                        conversation.send_message(
                            "Several recent reads repeated completed actions. Use the prior observations; "
                            "apply the next edit if supported, or identify the specific missing fact before reading more."
                        )
                    continue
                mutating = [act for act in pending if not is_readonly_action(act)]
                if not mutating:
                    continue
                if is_plan_turn:
                    bad = "; ".join(
                        f"{act.tool_name}({str(getattr(act.action, 'command', '') or getattr(act.action, 'path', '') or '')[:80]})"
                        for act in mutating[:3]
                    )
                    conversation.reject_pending_actions(
                        f"Plan mode is strictly read-only (blocked: {bad}). "
                        "Use `file_editor` (`view`), `grep`, `glob`, or `web_search` only."
                    )
                    continue

                approved_all = True
                for act in mutating:
                    details = json.dumps(_summarize_action_args(act.tool_name, act.action), ensure_ascii=False)
                    if not tools_mod.confirm_tool_execution(str(act.tool_name or "tool"), details):
                        approved_all = False
                        break
                if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
                    raise InterruptedError("Coding session cancelled by user request.")
                if not approved_all:
                    tr.user_denied_execution = True
                    conversation.reject_pending_actions("User denied execution in LM-Sanctuary")
                continue

            pending_ask = find_pending_ask_back(conversation.state.walk_back())
            if pending_ask is not None:
                choice = tools_mod.request_user_choice(
                    question=pending_ask.question,
                    options=list(pending_ask.option_labels),
                    tool_name="ask_user",
                )
                u_idx = choice.get("option_index")
                u_txt = str(choice.get("answer_text") or "").strip() or None
                conversation.send_message(
                    answer_message_text(
                        pending_ask,
                        u_idx if isinstance(u_idx, int) else None,
                        u_txt,
                    )
                )
                continue

            if (
                eff_band == "coding"
                and not is_plan_turn
                and not subagent
                and tr.has_mutated_files
                and not tr.post_edit_verified
                and not tr.final_wrapup_attempted
            ):
                tr.post_edit_verified = True
                v_ok, v_out = _run_post_edit_verify(cwd, tr.mutated_files)
                if not v_ok:
                    conversation.send_message(
                        "Post-edit verification failed (`scripts/verify.py`). Fix the failing check(s) below and call `finish`:\n\n"
                        + v_out[:3000]
                    )
                    continue

            final_text = _strip_intent_lines(get_agent_final_response(conversation.state.events).strip())
            if (
                not is_plan_turn
                and "```sanctuary-plan" in final_text.lower()
                and tr.unfinished_exit_nudges < 2
                and not tr.final_wrapup_attempted
            ):
                tr.unfinished_exit_nudges += 1
                conversation.send_message(
                    "This is not `/plan` mode. Do not emit a `sanctuary-plan` block or ask for approval. "
                    "Complete the requested work with tool calls, then call `finish`."
                )
                continue
            if (
                eff_band == "coding"
                and exec_status == ConversationExecutionStatus.FINISHED
                and requires_workspace_mutation
                and not tr.has_mutated_files
                and not tr.user_denied_execution
                and not (tr.unverified_finish_rejections >= 1 and tr.total_tool_calls > 0 and tr.finish_called and bool(final_text))
                and tr.unfinished_exit_nudges < 1
                and not tr.final_wrapup_attempted
            ):
                tr.unfinished_exit_nudges += 1
                conversation.send_message(
                    "This request expected a workspace change, and no edit or mutating command was observed yet. "
                    "If an edit is still needed, apply it now; if your inspection proved no workspace edit is required, "
                    "call `finish` explaining the root-cause diagnosis."
                )
                continue
            if (
                eff_band == "coding"
                and exec_status == ConversationExecutionStatus.FINISHED
                and requires_workspace_action
                and not tr.final_wrapup_attempted
                and tr.unfinished_exit_nudges < 2
                and (
                    tr.total_tool_calls == 0
                    or (
                        not tr.finish_called
                        and (
                            len(tr.recorded_pairs) > 0
                            or tr.has_mutated_files
                            or _looks_cut_off_text(final_text)
                        )
                    )
                )
            ):
                tr.unfinished_exit_nudges += 1
                if tr.total_tool_calls == 0:
                    conversation.send_message(
                        "No workspace tool has been called. Do not describe commands or file changes as completed. "
                        "Issue the required tool call now, then call `finish` only after observing its result."
                    )
                else:
                    conversation.send_message(
                        "You stopped without calling `finish`. Do not summarize unobserved work; "
                        "issue the next required tool call or call `finish` now."
                    )
                continue
            if (
                eff_band == "coding"
                and exec_status == ConversationExecutionStatus.FINISHED
                and not tr.user_denied_execution
                and (
                    (requires_workspace_action and tr.total_tool_calls == 0)
                    or (
                        requires_workspace_mutation
                        and not tr.has_mutated_files
                        and not (
                            tr.unverified_finish_rejections >= 1
                            and tr.total_tool_calls > 0
                            and tr.finish_called
                            and bool(final_text)
                        )
                    )
                )
            ):
                exec_status = ConversationExecutionStatus.ERROR
                if not tr.stop_reason:
                    tr.stop_reason = "no_tool_calls" if tr.total_tool_calls == 0 else "unverified_finish"
                final_text = (
                    "Coding harness completed without a required workspace change; "
                    "no implementation edit is verified."
                    + (f" Last tool outcome: {tr.last_error}" if tr.last_error else "")
                    if requires_workspace_mutation
                    else "Coding harness produced no tool calls; no command, edit, commit, test, or push is verified."
                )
                turn_failed_or_cancelled = True
            break
    except InterruptedError:
        turn_failed_or_cancelled = True
        tr.stop_reason = "cancelled"
        raise
    except Exception as exc:
        turn_failed_or_cancelled = True
        tr.stop_reason = f"exception:{type(exc).__name__}"
        debug_events.append({"kind": "HarnessException", "type": type(exc).__name__, "detail": str(exc)})
        exec_status = ConversationExecutionStatus.ERROR
        if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
            tr.stop_reason = "cancelled"
            raise InterruptedError("Coding session cancelled by user request.") from exc
        if not cfg.get("is_local") and cfg.get("api_key") and _is_quota_error_text(str(exc)):
            v1_client.mark_quota_exhausted(cfg["api_key"])
        if _is_transient_llm_error(exc) and (tr.recorded_pairs or tr.has_mutated_files):
            final_text = _format_partial_progress_on_error(exc, tr.recorded_pairs, has_mutated_files=tr.has_mutated_files)
        else:
            final_text = f"Error: [OpenHands] {type(exc).__name__}: {exc}"
    finally:
        _ACTIVE_TURN_CONTEXT_TOKENS.reset(_ctx_token)
        callback_box["fn"] = None
        log_error: Exception | None = None
        factual_stop_report = ""
        raw_final_text = ""
        if eff_band == "coding" and not subagent:
            try:
                eff_stop = tr.stop_reason
                if not eff_stop:
                    if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
                        eff_stop = "cancelled"
                    elif tr.finish_called and exec_status == ConversationExecutionStatus.FINISHED:
                        eff_stop = "finish_tool"
                    elif exec_status == ConversationExecutionStatus.FINISHED:
                        eff_stop = "direct_reply"
                    elif tr.final_wrapup_attempted:
                        eff_stop = "step_or_tool_limit"
                    else:
                        eff_stop = str(getattr(exec_status, "value", exec_status) or "unknown").lower()
                if eff_stop in ("step_limit", "tool_limit", "repeated_action_loop", "timeout", "step_or_tool_limit"):
                    spoken_stop, factual_stop_report = _interrupted_run_report(
                        eff_stop,
                        turns=tr.agent_action_turns,
                        tool_calls=tr.total_tool_calls,
                        mutated_files=tr.mutated_files,
                        has_mutated_files=tr.has_mutated_files,
                        is_plan_turn=is_plan_turn,
                        plan=final_text,
                        intents_complete=tr.intents_complete,
                    )
                    raw_final_text = final_text
                    final_text = spoken_stop
                elif exec_status in (ConversationExecutionStatus.ERROR, ConversationExecutionStatus.STUCK):
                    if not final_text.startswith("Error:") and not (tr.final_wrapup_attempted and final_text):
                        detail = final_text or tr.conversation_error_detail or tr.last_error or "Agent stopped before finishing."
                        final_text = f"Error: [OpenHands {exec_status.value}] {detail}"
                elif not final_text:
                    final_text = tr.assistant_media_output or (
                        f"Error: [OpenHands {exec_status.value}] "
                        f"{tr.conversation_error_detail or tr.last_error or 'No final response produced before iteration limit.'}"
                    )
                log_summary = {
                    "ts": int(time.time()),
                    "session_id": str(session_id or "")[:64],
                    "routing_policy": str(cfg.get("routing_policy") or "auto"),
                    "provider": "local" if cfg.get("is_local") else str(cfg.get("provider") or "custom"),
                    "requested_gear": requested_gear or eff_gear,
                    "effective_gear": "local" if cfg.get("is_local") else eff_gear,
                    "model": str(cfg.get("raw_model") or active_llm.model or ""),
                    "downshift_reason": downshift_reason,
                    "initial_role": initial_llm_role,
                    "final_role": tr.current_llm_role,
                    "turns": int(tr.agent_action_turns),
                    "tool_calls": int(tr.total_tool_calls),
                    "tool_counts": dict(tr.tool_counts),
                    "ro_streak_max": int(tr.max_ro_streak_seen),
                    "no_tool_turn_streak_max": int(tr.max_no_tool_turn_streak),
                    "tool_errors": int(tr.total_tool_errors),
                    "duplicate_tool_call_ids": int(tr.duplicate_tool_call_ids),
                    "context_overflow_recovered": bool(tr.overflow_recovery_attempted),
                    "verified": (
                        bool(tr.post_edit_verified)
                        if tr.has_mutated_files
                        else None
                    ),
                    "status": (
                        "stopped" if eff_stop in ("step_limit", "tool_limit", "repeated_action_loop", "timeout")
                        else str(getattr(exec_status, "value", exec_status) or "unknown").lower()
                    ),
                    "stop_reason": eff_stop,
                    "duration_s": round(time.monotonic() - turn_started_monotonic, 2),
                    "mutated_files": bool(tr.has_mutated_files),
                    "error_tools": [[t, s] for t, s in tr.error_signatures[:8]],
                }
                if factual_stop_report:
                    log_summary["factual_report"] = factual_stop_report[:2048]
                _write_harness_log(log_summary)
                if eff_stop in ("step_limit", "tool_limit", "repeated_action_loop", "timeout", "step_or_tool_limit") or eff_stop.startswith("exception:"):
                    dbg_path = _resolve_harness_log_target(None)
                    dbg_path.parent.mkdir(parents=True, exist_ok=True)
                    dbg_events = [ev.model_dump(mode="json") if hasattr(ev, "model_dump") else {"kind": type(ev).__name__} for ev in (getattr(getattr(conversation, "state", None), "events", None) or ())][-40:]
                    with dbg_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({"kind": "debug_run", "summary": dict(log_summary), "user_report": final_text, "model_report": ("" if eff_stop == "repeated_action_loop" else raw_final_text), "model_report_error": ("No final working-model response was produced." if (eff_stop == "repeated_action_loop" or not raw_final_text) else ""), "events": dbg_events}, ensure_ascii=False) + chr(10))
                if isinstance(checkpoint_sink, dict):
                    checkpoint_sink["intent_chain"] = {
                        "completed": list(tr.intents_complete),
                        "current": tr.current_intent,
                    }
                    checkpoint_sink["run_report"] = {
                        "user_report": final_text,
                        "summary": dict(log_summary),
                        "factual_report": factual_stop_report or final_text,
                        "stop_reason": eff_stop,
                        "tool_calls": int(tr.total_tool_calls),
                        "mutated_files": list(tr.mutated_files),
                    }
            except Exception as exc:
                log_error = exc

        if run_entry is not None:
            _unregister_run(session_id, run_entry)
        if log_error is not None:
            raise RuntimeError(f"Failed to write harness diagnostics: {log_error}") from log_error
        if session_id:
            if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
                _set_session_harness_state(session_id, "cancelled", model="")
            elif turn_failed_or_cancelled or exec_status in (
                ConversationExecutionStatus.ERROR,
                ConversationExecutionStatus.STUCK,
            ):
                _set_session_harness_state(session_id, "error", detail=str(tr.last_error or tr.conversation_error_detail), model="")
            else:
                _set_session_harness_state(session_id, "settled", model="")
        keep_cached = bool(
            can_cache
            and conversation is not None
            and not turn_failed_or_cancelled
            and exec_status == ConversationExecutionStatus.FINISHED
            and not (cancel_event.is_set() or (session_id and session_id in cancelled_sessions))
        )
        if keep_cached:
            evicted_convs: list[Any] = []
            with _CONV_CACHE_LOCK:
                _CONV_CACHE[session_id] = {
                    "key": cache_key,
                    "conv": conversation,
                    "agent": agent,
                    "fast_llm": fast_llm,
                    "deep_llm": deep_llm,
                    "callback_box": callback_box,
                    "in_use": False,
                    "last_used": time.monotonic(),
                }
                _CONV_CACHE.move_to_end(session_id)
                evicted_convs = _prune_expired_conversations_locked(time.monotonic())
            for old_conv in evicted_convs:
                _close_conv_quietly(old_conv)
        else:
            if session_id:
                with _CONV_CACHE_LOCK:
                    cur_entry = _CONV_CACHE.get(session_id)
                    if cur_entry is not None and cur_entry.get("conv") is conversation:
                        _CONV_CACHE.pop(session_id, None)
            _close_conv_quietly(conversation)

        was_cancelled = bool(cancel_event.is_set() or (session_id and session_id in cancelled_sessions))
        if was_cancelled:
            if checkpoint_box["ckpt"] is not None:
                rb = turn_checkpoint.restore_workspace_checkpoint(checkpoint_box["ckpt"], mid_turn=True)
                if rb is not None:
                    checkpoint_box["rollback"] = rb
                    with _ACTIVE_LOCK:
                        _LAST_ROLLBACK_RESULTS[session_id or "__default__"] = rb
                    if session_id:
                        _set_session_harness_state(
                            session_id,
                            "cancelled",
                            detail=f"rolled back {rb['count']} file(s)",
                        )
        elif checkpoint_box["ckpt"] is not None:
            if isinstance(checkpoint_sink, dict):
                finalized_ckpt = turn_checkpoint.finalize_workspace_checkpoint(
                    checkpoint_box["ckpt"],
                    previous_ckpt=checkpoint_sink.get("previous_checkpoint"),
                )
                if finalized_ckpt is not None:
                    checkpoint_sink["checkpoint"] = finalized_ckpt
            else:
                turn_checkpoint.discard_workspace_checkpoint(checkpoint_box["ckpt"])
        if log_error is not None:
            raise RuntimeError(f"Failed to write harness diagnostics: {type(log_error).__name__}: {log_error}") from log_error

    if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
        raise InterruptedError("Coding session cancelled by user request.")

    if exec_status in (ConversationExecutionStatus.ERROR, ConversationExecutionStatus.STUCK) and final_text.startswith("Error:"):
        return final_text, tr.recorded_pairs
    if exec_status in (ConversationExecutionStatus.ERROR, ConversationExecutionStatus.STUCK):
        if tr.final_wrapup_attempted and final_text:
            return final_text, tr.recorded_pairs
        if tr.final_wrapup_attempted and tr.has_mutated_files:
            return (
                _format_step_budget_handoff(
                    tr.recorded_pairs,
                    tr.mutated_files,
                    max_steps=max_steps,
                    total_tool_calls=tr.total_tool_calls,
                    coding_preflight=coding_preflight if isinstance(coding_preflight, dict) else None,
                ),
                tr.recorded_pairs,
            )
        err_detail = final_text or tr.conversation_error_detail or tr.last_error or "Agent stopped before finishing."
        if tr.final_wrapup_attempted and "maximum iterations" in err_detail.lower():
            err_detail = (
                f"Agent reached maximum iterations limit ({max_steps}) after "
                f"{tr.total_tool_calls} tool calls without calling finish."
            )
        if not cfg.get("is_local") and cfg.get("api_key") and _is_quota_error_text(err_detail):
            v1_client.mark_quota_exhausted(cfg["api_key"])
        return (
            f"Error: [OpenHands {exec_status.value}] {err_detail}",
            tr.recorded_pairs,
        )
    if not final_text:
        if tr.assistant_media_output:
            return tr.assistant_media_output, tr.recorded_pairs
        return (
            f"Error: [OpenHands {exec_status.value}] {tr.conversation_error_detail or tr.last_error or 'No final response produced before iteration limit.'}",
            tr.recorded_pairs,
        )
    return final_text, tr.recorded_pairs


run_turn = run_coding_turn
