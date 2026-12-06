"""Single in-process OpenHands + Git Bash coding harness for LM-Sanctuary (zero regex)."""

from __future__ import annotations

import os

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
os.environ.setdefault("OH_TELEMETRY_CONSENT", "false")

import fnmatch
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import Field

from openhands.sdk import LLM, Agent, AgentContext, Conversation, Tool, register_tool
from openhands.sdk.context.condenser import LLMSummarizingCondenser
from openhands.sdk.conversation.response_utils import get_agent_final_response
from openhands.sdk.conversation.state import ConversationExecutionStatus, ConversationState
from openhands.sdk.event import ActionEvent, ObservationEvent, UserRejectObservation
from openhands.sdk.event.ask_user import answer_message_text, find_pending_ask_back
from openhands.sdk.security.confirmation_policy import AlwaysConfirm, NeverConfirm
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
from openhands.tools.file_editor import FileEditorTool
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

from sanctuary.core import honey, program_config, v1_client
from shell.paths import OASIS_DIR, SANCTUARY_DATA_DIR
from shell.utils import lifecycle
from sanctuary.variables.settings import (
    BASE_DIR as SANCTUARY_DIR,
    LOCAL_SERVER_URL,
)

DEFAULT_OPENHANDS_MODEL = "glm-5.3"
_MAX_CMD_OUTPUT_CHARS = 12000
_PROJECT_SETTINGS_PATH = os.path.join(SANCTUARY_DIR, "variables", "project_settings.json")
_PERSISTENCE_ROOT = str(SANCTUARY_DATA_DIR / "state" / "openhands" / "conversations")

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

_SANCTUARY_BUILTIN_SUBAGENTS: tuple[dict[str, Any], ...] = (
    {
        "name": "researcher",
        "tier": "fast",
        "description": (
            "Read-only codebase investigator. Searches symbols, inspects files, and gathers "
            "concrete evidence without modifying files."
        ),
        "tools": ["file_editor", "grep", "glob", "terminal", "oasis_engine"],
        "system_prompt": honey.HONEY_SUBAGENT_PROMPTS["researcher"],
    },
    {
        "name": "implementer",
        "tier": "deep",
        "description": (
            "Focused software implementer. Applies minimal, verified edits using root-code "
            "design and consolidates shared helpers rather than duplicating logic."
        ),
        "tools": ["file_editor", "grep", "glob", "terminal", "oasis_engine"],
        "system_prompt": honey.HONEY_SUBAGENT_PROMPTS["implementer"],
    },
    {
        "name": "verifier",
        "tier": "fast",
        "description": (
            "Independent verification subagent. Runs targeted tests, builds, linters, and git "
            "diff checks after edits and reports exact observed outputs without editing product code."
        ),
        "tools": ["file_editor", "grep", "glob", "terminal", "oasis_engine"],
        "system_prompt": honey.HONEY_SUBAGENT_PROMPTS["verifier"],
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


def _truncate_cmd_output(text: str) -> str:
    if len(text) <= _MAX_CMD_OUTPUT_CHARS:
        return text
    omitted = len(text) - 11500
    return f"{text[:7500]}\n\n... [{omitted} chars omitted] ...\n\n{text[-4000:]}"


def _path_within_roots(candidate: str, roots: Sequence[str]) -> bool:
    real_cand = os.path.realpath(candidate)
    for r in roots:
        real_r = os.path.realpath(r)
        if real_cand == real_r or real_cand.startswith(real_r + os.sep):
            return True
    return False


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

        eff_timeout = max(5.0, min(300.0, float(action.timeout or 60.0)))
        shell_kind, shell_argv, _ = resolve_shell()
        if shell_kind in ("bash", "sh"):
            clean_cmd = _normalize_bash_venv_prefix(clean_cmd, self._initial_cwd)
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

        proc = subprocess.Popen(
            shell_argv + [wrapped],
            cwd=self._cwd,
            env=proc_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **lifecycle.group_popen_kwargs(),
        )
        with self._proc_lock:
            self._active_proc = proc

        try:
            from sanctuary.runners.runner import cancelled_sessions
        except Exception:
            cancelled_sessions = set()

        deadline = time.monotonic() + eff_timeout
        cancelled = False
        timed_out = False
        try:
            while proc.poll() is None:
                if self._cancelled.is_set() or (
                    self._session_id and self._session_id in cancelled_sessions
                ):
                    cancelled = True
                    lifecycle.kill_process_tree(proc)
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    lifecycle.kill_process_tree(proc)
                    break
                time.sleep(0.15)
            try:
                raw_out, _ = proc.communicate(timeout=3)
            except Exception:
                raw_out = b""
        finally:
            with self._proc_lock:
                if self._active_proc is proc:
                    self._active_proc = None

        text = (raw_out or b"").decode("utf-8", errors="replace")
        marker = "\n__SANCTUARY_PWD__:"
        if shell_kind in ("bash", "sh") and marker in text:
            head, _, tail = text.rpartition(marker)
            new_pwd = tail.splitlines()[0].strip() if tail else ""
            text = head
            if new_pwd and os.path.isdir(new_pwd) and _path_within_roots(new_pwd, self._allowed_roots):
                self._cwd = os.path.abspath(new_pwd)

        compressed_text, _, _ = honey.compress_terminal_output(text.strip())
        out_text = _truncate_cmd_output(compressed_text)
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

    deadline = time.monotonic() + max(1.0, float(timeout))
    cancelled = False
    timed_out = False

    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        proc = subprocess.Popen(
            ["git", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out_f,
            stderr=err_f,
            **lifecycle.group_popen_kwargs(),
        )
        try:
            while proc.poll() is None:
                if (cancelled_event is not None and cancelled_event.is_set()) or (
                    session_id and session_id in cancelled_sessions
                ):
                    cancelled = True
                    lifecycle.kill_process_tree(proc)
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    lifecycle.kill_process_tree(proc)
                    break
                time.sleep(0.05)
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
        finally:
            if proc.poll() is None:
                lifecycle.kill_process_tree(proc)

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
                    if any(part.startswith(".") for part in rel_posix.split("/")):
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
                    snippets_by_file[abs_path] = []
                file_snips = snippets_by_file[abs_path]
                if len(file_snips) < 4:
                    preview = parts[2].strip()[:140]
                    file_snips.append(f"  L{parts[1]}: {preview}")

            scored = sorted(
                ((mtime, p) for p, mtime in mtimes.items()),
                key=lambda item: item[0],
                reverse=True,
            )
            truncated = len(scored) > _MAX_SEARCH_MATCHES
            matches = [p for _, p in scored[:_MAX_SEARCH_MATCHES]]

            include_info = f" (filtered by '{action.include}')" if action.include else ""
            if not matches:
                out = f"No files found containing pattern '{clean_pat}' in '{raw_target}'{include_info}"
            else:
                lines = [f"Found {len(matches)} file(s) containing pattern '{clean_pat}' in '{raw_target}'{include_info}:"]
                for idx, abs_path in enumerate(matches):
                    lines.append(abs_path)
                    if idx < 25:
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


class WebSearchAction(Action):
    query: str = Field(description="Search query for web documentation or facts.")


class WebSearchObservation(Observation):
    pass


class _WebSearchExecutor(ToolExecutor[WebSearchAction, WebSearchObservation]):
    def __call__(self, action: WebSearchAction, conversation: Any = None) -> WebSearchObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.web_search, "__wrapped__", tools_mod.web_search)
        out = str(fn(action.query) or "")
        return WebSearchObservation.from_text(out, is_error=out.startswith("Error:"))


class WebSearchTool(ToolDefinition[WebSearchAction, WebSearchObservation]):
    name = "web_search"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["WebSearchTool"]:
        return [
            cls(
                action_type=WebSearchAction,
                observation_type=WebSearchObservation,
                description="Search the web for documentation, API limits, or current information.",
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_WebSearchExecutor(),
            )
        ]


class ReadWebpageAction(Action):
    url: str = Field(description="HTTP or HTTPS URL to fetch and extract readable Markdown from.")


class ReadWebpageObservation(Observation):
    pass


class _ReadWebpageExecutor(ToolExecutor[ReadWebpageAction, ReadWebpageObservation]):
    def __call__(self, action: ReadWebpageAction, conversation: Any = None) -> ReadWebpageObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.read_webpage, "__wrapped__", tools_mod.read_webpage)
        out = str(fn(action.url) or "")
        return ReadWebpageObservation.from_text(out, is_error=out.startswith("Error:"))


class ReadWebpageTool(ToolDefinition[ReadWebpageAction, ReadWebpageObservation]):
    name = "read_webpage"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["ReadWebpageTool"]:
        return [
            cls(
                action_type=ReadWebpageAction,
                observation_type=ReadWebpageObservation,
                description="Fetch and extract readable Markdown from a URL.",
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_ReadWebpageExecutor(),
            )
        ]


class HttpProbeAction(Action):
    url: str = Field(description="HTTP or HTTPS URL to probe.")
    method: str = Field(default="GET", description="GET (default), HEAD, or OPTIONS.")
    headers: dict[str, str] | None = Field(default=None, description="Optional non-credential headers.")


class HttpProbeObservation(Observation):
    pass


class _HttpProbeExecutor(ToolExecutor[HttpProbeAction, HttpProbeObservation]):
    def __call__(self, action: HttpProbeAction, conversation: Any = None) -> HttpProbeObservation:
        from sanctuary.tools.coding_tools import http_probe

        out = str(http_probe(action.url, method=action.method, headers=action.headers) or "")
        return HttpProbeObservation.from_text(out, is_error=out.startswith("Error:"))


class HttpProbeTool(ToolDefinition[HttpProbeAction, HttpProbeObservation]):
    name = "http_probe"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["HttpProbeTool"]:
        return [
            cls(
                action_type=HttpProbeAction,
                observation_type=HttpProbeObservation,
                description="Send one unauthenticated GET/HEAD/OPTIONS request and return HTTP status, headers, and body.",
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_HttpProbeExecutor(),
            )
        ]


class UpdatePlanStepAction(Action):
    step: int = Field(description="1-based step number from # ACTIVE IMPLEMENTATION PLAN (or 0 for all).")
    status: str = Field(description="One of: in_progress, done, skipped, pending, clear.")
    note: str = Field(default="", description="Optional brief summary of what changed or passed.")


class UpdatePlanStepObservation(Observation):
    pass


class _UpdatePlanStepExecutor(ToolExecutor[UpdatePlanStepAction, UpdatePlanStepObservation]):
    def __call__(self, action: UpdatePlanStepAction, conversation: Any = None) -> UpdatePlanStepObservation:
        from sanctuary.tools.coding_tools import update_plan_step

        out = str(update_plan_step(action.step, action.status, action.note) or "")
        return UpdatePlanStepObservation.from_text(out, is_error=out.startswith("Error:"))


class UpdatePlanStepTool(ToolDefinition[UpdatePlanStepAction, UpdatePlanStepObservation]):
    name = "update_plan_step"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["UpdatePlanStepTool"]:
        return [
            cls(
                action_type=UpdatePlanStepAction,
                observation_type=UpdatePlanStepObservation,
                description="Update the status of a numbered step in the active persisted implementation plan.",
                annotations=ToolAnnotations(readOnlyHint=True),
                executor=_UpdatePlanStepExecutor(),
            )
        ]


class OpenInBrowserAction(Action):
    url: str = Field(description="HTTP or HTTPS URL to open in Sanctuary Browser.")
    split: bool = Field(default=False, description="Open beside the active tab in split view.")


class OpenInBrowserObservation(Observation):
    pass


class _OpenInBrowserExecutor(ToolExecutor[OpenInBrowserAction, OpenInBrowserObservation]):
    def __call__(self, action: OpenInBrowserAction, conversation: Any = None) -> OpenInBrowserObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.open_in_browser, "__wrapped__", tools_mod.open_in_browser)
        out = str(fn(action.url, split=action.split) or "")
        return OpenInBrowserObservation.from_text(out, is_error=out.startswith("Error:"))


class OpenInBrowserTool(ToolDefinition[OpenInBrowserAction, OpenInBrowserObservation]):
    name = "open_in_browser"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["OpenInBrowserTool"]:
        return [
            cls(
                action_type=OpenInBrowserAction,
                observation_type=OpenInBrowserObservation,
                description="Open an HTTP/HTTPS URL directly in the user's Sanctuary Browser tab.",
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_OpenInBrowserExecutor(),
            )
        ]


class BrowserActionAction(Action):
    action: str = Field(default="snapshot", description="list_tabs, snapshot, read, open, navigate, back, forward, close_tab, click, type, select, press, scroll, or wait_text.")
    url: str = Field(default="", description="URL or search query for open/navigate.")
    ref: str = Field(default="", description="Element ref like 'e12' from snapshot for click/type/select.")
    text: str = Field(default="", description="Text to type, select, or wait for.")
    tab_id: str = Field(default="", description="Optional target tab ID.")
    direction: str = Field(default="down", description="Scroll direction: down or up.")
    key: str = Field(default="", description="Keyboard key for press (e.g. Enter, Escape).")
    clear: bool = Field(default=True, description="Clear input before typing.")
    split: bool = Field(default=False, description="Open in split view.")
    new_tab: bool = Field(default=False, description="Open in a new tab.")


class BrowserActionObservation(Observation):
    pass


class _BrowserActionExecutor(ToolExecutor[BrowserActionAction, BrowserActionObservation]):
    def __call__(self, action: BrowserActionAction, conversation: Any = None) -> BrowserActionObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.browser_action, "__wrapped__", tools_mod.browser_action)
        out = str(
            fn(
                action=action.action,
                url=action.url,
                ref=action.ref,
                text=action.text,
                tab_id=action.tab_id,
                direction=action.direction,
                key=action.key,
                clear=action.clear,
                split=action.split,
                new_tab=action.new_tab,
            )
            or ""
        )
        return BrowserActionObservation.from_text(out, is_error=out.startswith(("Error:", "Browser Error")))


class BrowserActionTool(ToolDefinition[BrowserActionAction, BrowserActionObservation]):
    name = "browser_action"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["BrowserActionTool"]:
        return [
            cls(
                action_type=BrowserActionAction,
                observation_type=BrowserActionObservation,
                description="Inspect or interact with live tabs in Sanctuary Browser.",
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_BrowserActionExecutor(),
            )
        ]


class GenerateLocalImageAction(Action):
    prompt: str = Field(description="Comma-separated visual tags describing the character, outfit, lighting, and pose.")
    count: int = Field(default=2, description="Number of portraits to generate (1 or 2).")


class GenerateLocalImageObservation(Observation):
    pass


class _GenerateLocalImageExecutor(ToolExecutor[GenerateLocalImageAction, GenerateLocalImageObservation]):
    def __call__(self, action: GenerateLocalImageAction, conversation: Any = None) -> GenerateLocalImageObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.generate_local_image, "__wrapped__", tools_mod.generate_local_image)
        out = str(fn(prompt=action.prompt, count=action.count) or "")
        return GenerateLocalImageObservation.from_text(out, is_error=out.startswith("Error"))


class GenerateLocalImageTool(ToolDefinition[GenerateLocalImageAction, GenerateLocalImageObservation]):
    name = "generate_local_image"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["GenerateLocalImageTool"]:
        return [
            cls(
                action_type=GenerateLocalImageAction,
                observation_type=GenerateLocalImageObservation,
                description="Generate character portrait image(s) using local ComfyUI (strictly for Program character portraits).",
                annotations=ToolAnnotations(readOnlyHint=True),
                executor=_GenerateLocalImageExecutor(),
            )
        ]


class GenerateV1ImageAction(Action):
    prompt: str = Field(description="Visual description of the general illustration, diagram, landscape, or asset to generate.")
    size: str = Field(default="1024x1024", description="Image dimensions: 512x512, 768x768, 1024x1024, 1024x768, or 768x1024.")
    model: str = Field(default="", description="Optional /v1 image model override (blank = endpoint default such as regolo/qwen-image).")


class GenerateV1ImageObservation(Observation):
    pass


class _GenerateV1ImageExecutor(ToolExecutor[GenerateV1ImageAction, GenerateV1ImageObservation]):
    def __call__(self, action: GenerateV1ImageAction, conversation: Any = None) -> GenerateV1ImageObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.generate_v1_image, "__wrapped__", tools_mod.generate_v1_image)
        out = str(fn(prompt=action.prompt, size=action.size, model=action.model) or "")
        return GenerateV1ImageObservation.from_text(out, is_error=out.startswith("Error"))


class GenerateV1ImageTool(ToolDefinition[GenerateV1ImageAction, GenerateV1ImageObservation]):
    name = "generate_v1_image"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["GenerateV1ImageTool"]:
        return [
            cls(
                action_type=GenerateV1ImageAction,
                observation_type=GenerateV1ImageObservation,
                description=(
                    "Generate a general non-portrait image (illustration, diagram, scene, or asset) via `/v1/images/generations`. "
                    "Never use for Program character self-portraits (use `generate_local_image` for character portraits)."
                ),
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_GenerateV1ImageExecutor(),
            )
        ]


class ApplyComfyWorkflowAction(Action):
    workflow_path: str = Field(description="Path to the ComfyUI workflow JSON file.")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Placeholder key/value replacements.")
    save_path: str = Field(description="Destination path for the generated image.")


class ApplyComfyWorkflowObservation(Observation):
    pass


class _ApplyComfyWorkflowExecutor(ToolExecutor[ApplyComfyWorkflowAction, ApplyComfyWorkflowObservation]):
    def __call__(self, action: ApplyComfyWorkflowAction, conversation: Any = None) -> ApplyComfyWorkflowObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.apply_comfy_workflow, "__wrapped__", tools_mod.apply_comfy_workflow)
        out = str(fn(action.workflow_path, action.parameters, action.save_path) or "")
        return ApplyComfyWorkflowObservation.from_text(out, is_error=out.startswith("Error"))


class ApplyComfyWorkflowTool(ToolDefinition[ApplyComfyWorkflowAction, ApplyComfyWorkflowObservation]):
    name = "apply_comfy_workflow"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["ApplyComfyWorkflowTool"]:
        return [
            cls(
                action_type=ApplyComfyWorkflowAction,
                observation_type=ApplyComfyWorkflowObservation,
                description="Run a ComfyUI workflow template JSON with parameter replacements.",
                annotations=ToolAnnotations(readOnlyHint=True),
                executor=_ApplyComfyWorkflowExecutor(),
            )
        ]


class AddQuestAction(Action):
    title: str = Field(description="Short title of the quest or scheduled reminder.")
    notes: str = Field(description="Objectives separated by newlines or commas.")
    due: str = Field(default="", description="Optional ISO 8601 local date/time YYYY-MM-DDTHH:MM.")
    location: str = Field(default="", description="Optional location.")
    reminder_minutes: int = Field(default=15, description="Alert lead time in minutes.")
    recurrence: str = Field(default="", description="Optional schedule: hourly, daily, weekly, or 5-field cron.")
    auto_prompt: str = Field(default="", description="Optional self-contained prompt to execute automatically when due.")


class AddQuestObservation(Observation):
    pass


class _AddQuestExecutor(ToolExecutor[AddQuestAction, AddQuestObservation]):
    def __call__(self, action: AddQuestAction, conversation: Any = None) -> AddQuestObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.add_quest, "__wrapped__", tools_mod.add_quest)
        out = str(
            fn(
                title=action.title,
                notes=action.notes,
                due=action.due or None,
                location=action.location,
                reminder_minutes=action.reminder_minutes,
                recurrence=action.recurrence,
                auto_prompt=action.auto_prompt,
            )
            or ""
        )
        return AddQuestObservation.from_text(out, is_error=out.startswith("Error"))


class AddQuestTool(ToolDefinition[AddQuestAction, AddQuestObservation]):
    name = "add_quest"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["AddQuestTool"]:
        return [
            cls(
                action_type=AddQuestAction,
                observation_type=AddQuestObservation,
                description="Create a quest, reminder, or recurring scheduled automation in the user's quest log.",
                annotations=ToolAnnotations(readOnlyHint=True),
                executor=_AddQuestExecutor(),
            )
        ]


class AddJournalEntryAction(Action):
    keyphrases: str = Field(description="2-4 comma-separated search keywords for this memory.")
    content: str = Field(description="Permanent biographical fact or milestone (<= 300 chars).")


class AddJournalEntryObservation(Observation):
    pass


class _AddJournalEntryExecutor(ToolExecutor[AddJournalEntryAction, AddJournalEntryObservation]):
    def __call__(self, action: AddJournalEntryAction, conversation: Any = None) -> AddJournalEntryObservation:
        from sanctuary.tools import tools as tools_mod

        runner = tools_mod.current_runner.get()
        sess_id = tools_mod.current_session_id.get()
        speaker_id = tools_mod.current_speaker_id.get()
        group_meta = getattr(runner, "sessions_group_meta", {}).get(sess_id) if runner else None
        if group_meta and speaker_id and speaker_id != group_meta.get("host_id"):
            return AddJournalEntryObservation.from_text(
                "Error: Journal logging is reserved for the Host program during Group Sessions.",
                is_error=True,
            )

        fn = getattr(tools_mod.add_journal_entry, "__wrapped__", tools_mod.add_journal_entry)
        out = str(fn(action.keyphrases, action.content) or "")
        return AddJournalEntryObservation.from_text(out, is_error=out.startswith("Error"))


class AddJournalEntryTool(ToolDefinition[AddJournalEntryAction, AddJournalEntryObservation]):
    name = "add_journal_entry"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["AddJournalEntryTool"]:
        return [
            cls(
                action_type=AddJournalEntryAction,
                observation_type=AddJournalEntryObservation,
                description="Record a permanent biographical fact or major milestone in the program's memory journal.",
                annotations=ToolAnnotations(readOnlyHint=True),
                executor=_AddJournalEntryExecutor(),
            )
        ]


class SearchMusicAction(Action):
    query: str = Field(description="Artist, track, album, mood, or genre query.")
    mode: str = Field(default="deep_cuts", description="Discovery mode: deep_cuts, kexp, theme_time, bandcamp, or artist.")


class SearchMusicObservation(Observation):
    pass


class _SearchMusicExecutor(ToolExecutor[SearchMusicAction, SearchMusicObservation]):
    def __call__(self, action: SearchMusicAction, conversation: Any = None) -> SearchMusicObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.search_music, "__wrapped__", tools_mod.search_music)
        out = str(fn(action.query, mode=action.mode) or "")
        return SearchMusicObservation.from_text(out, is_error=out.startswith("Error"))


class SearchMusicTool(ToolDefinition[SearchMusicAction, SearchMusicObservation]):
    name = "search_music"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["SearchMusicTool"]:
        return [
            cls(
                action_type=SearchMusicAction,
                observation_type=SearchMusicObservation,
                description="Search for music, deep cuts, and obscure recordings via MusicBrainz and crate-digging.",
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
                executor=_SearchMusicExecutor(),
            )
        ]


class TuneFeedAlgorithmAction(Action):
    action: str = Field(default="update", description="get, update, or reset.")
    discovery_channels: list[str] | None = Field(default=None, description="Replace discovery channels/hashtags/feeds.")
    discovery_instances: list[str] | None = Field(default=None, description="Replace trusted Mastodon/Lemmy domains.")
    add_discovery_channels: list[str] | None = Field(default=None, description="Add discovery channels.")
    add_discovery_instances: list[str] | None = Field(default=None, description="Add trusted domains.")
    remove_sources: list[str] | None = Field(default=None, description="Sources to remove.")


class TuneFeedAlgorithmObservation(Observation):
    pass


class _TuneFeedAlgorithmExecutor(ToolExecutor[TuneFeedAlgorithmAction, TuneFeedAlgorithmObservation]):
    def __call__(self, action: TuneFeedAlgorithmAction, conversation: Any = None) -> TuneFeedAlgorithmObservation:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.tune_feed_algorithm, "__wrapped__", tools_mod.tune_feed_algorithm)
        out = str(
            fn(
                action=action.action,
                discovery_channels=action.discovery_channels,
                discovery_instances=action.discovery_instances,
                add_discovery_channels=action.add_discovery_channels,
                add_discovery_instances=action.add_discovery_instances,
                remove_sources=action.remove_sources,
            )
            or ""
        )
        return TuneFeedAlgorithmObservation.from_text(out, is_error=out.startswith("Error:"))


class TuneFeedAlgorithmTool(ToolDefinition[TuneFeedAlgorithmAction, TuneFeedAlgorithmObservation]):
    name = "tune_feed_algorithm"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["TuneFeedAlgorithmTool"]:
        return [
            cls(
                action_type=TuneFeedAlgorithmAction,
                observation_type=TuneFeedAlgorithmObservation,
                description="Inspect, update, or reset the user's declarative local social feed discovery profile.",
                annotations=ToolAnnotations(readOnlyHint=True),
                executor=_TuneFeedAlgorithmExecutor(),
            )
        ]


_OASIS_READONLY_COMMANDS = frozenset({
    "perceive",
    "validate",
    "inspect",
    "inspect_glb",
    "list_forms",
    "simulate",
    "headless_smoke",
    "audit_pools",
})


def _resolve_oasis_mcp_config() -> dict[str, dict[str, Any]]:
    """Return reachable Oasis 3D HTTP MCP servers for both Local and /v1 OpenHands coding runs."""
    try:
        from oasis.modeling_bridge import get_active_mcp_servers

        return get_active_mcp_servers(timeout_s=0.15)
    except Exception:
        return {}


class OasisEngineAction(Action):
    command: str = Field(
        default="perceive",
        description=(
            "One of: perceive, act, inspect, inspect_glb, list_forms, save_form, revert_form, "
            "update_cell_ref, validate, compile, init_assets, simulate, headless_smoke, audit_pools, "
            "modeling_status, import_forged_glb, import_cell_glb"
        ),
    )
    actor_id: str = Field(default="sebile_01", description="Actor ref_id or program_id (e.g. sebile_01)")
    intent_action: str = Field(
        default="idle",
        description="For command='act': idle, move_to, sit_by_pool, wade_in_pool, approach_actor, look_at, pulse_field, gesture, speak",
    )
    target_pos: list[float] | None = Field(default=None, description="Target [x, y, z] for move_to or update_cell_ref")
    target_id: str | None = Field(default=None, description="Target actor/ref id for approach_actor or look_at")
    intensity: float | None = Field(default=None, description="Exotic field pulse intensity for pulse_field")
    text: str | None = Field(default=None, description="Speech text or gesture kind")
    ticks: int = Field(default=120, description="Ticks/frames for command='simulate' or 'headless_smoke'")
    cell_id: str = Field(default="sanctuary:cell_sanctuary_pool", description="Target cell EditorID")
    form_or_editor_id: str | None = Field(
        default=None,
        description="FormID or EditorID (e.g. 'sanctuary:item_short_sword') for inspect, save_form, or revert_form",
    )
    record_type: str | None = Field(
        default=None,
        description="Record type filter for list_forms, or type for save_form create=True (Item, Actor, Skeleton, BodyPreset, BodyPhysics, Animation, Light, BehaviorPackage, Keyword, ShaderFeatureOverride)",
    )
    query: str | None = Field(default=None, description="Case-insensitive substring filter for command='list_forms'")
    data: dict[str, Any] | str | None = Field(
        default=None,
        description="Full Form 'data' object (or JSON string) for command='save_form'",
    )
    keywords: list[str] | None = Field(default=None, description="Optional keywords list for command='save_form'")
    disabled: bool | None = Field(default=None, description="Optional disabled flag for save_form or update_cell_ref")
    create: bool = Field(default=False, description="Set True with save_form to create a brand-new Form in staging.oesl")
    ref_id: str | None = Field(default=None, description="Placed reference ID in cell for command='update_cell_ref'")
    base_editor_id: str | None = Field(default=None, description="Base Form EditorID when placing a new ref via update_cell_ref")
    rotation_deg: list[float] | None = Field(default=None, description="[rx, ry, rz] degrees for update_cell_ref")
    scale: float | None = Field(default=None, description="Uniform scale for update_cell_ref")
    glb_path: str | None = Field(default=None, description="Path to staged .glb file for import_forged_glb or import_cell_glb")
    display_name: str | None = Field(default=None, description="Display name for import_cell_glb")
    interior: bool = Field(default=True, description="True for indoor room cells, False for outdoor cells in import_cell_glb")
    item_class: str = Field(default="Furniture", description="Item class for import_forged_glb (Furniture, Architecture, Weapon, Armor, Activator)")
    primary_element: str = Field(default="SiO2", description="Primary element symbol for material_mg conservation")
    mass_mg: int = Field(default=5000000, description="Total mass in milligrams for import_forged_glb")


class OasisEngineObservation(Observation):
    pass


class _OasisEngineExecutor(ToolExecutor[OasisEngineAction, OasisEngineObservation]):
    def __call__(self, action: OasisEngineAction, conversation: Any = None) -> OasisEngineObservation:
        try:
            from oasis.routes.oasis import (
                GAME_IPC_URL,
                OPAK_PATH,
                PLUGINS_DIR,
                POOLS_STATE_PATH,
                _mutate_ck_object,
                _run_cli_json,
                _save_staging_cell_ref,
                build_ck_catalog,
                compile_world,
                game_status_dict,
                inspect_form_detailed,
                run_headless_simulation,
                validate_plugins,
            )
            import requests as _req

            cmd = str(action.command or "perceive").strip().lower()
            if cmd == "perceive":
                if game_status_dict().get("running"):
                    data = _req.get(f"{GAME_IPC_URL}/actor/perceive?actor={action.actor_id}", timeout=3.0).json()
                else:
                    rep = run_headless_simulation(cell_id=action.cell_id, ticks=0)
                    data = {
                        "mode": "offline_preview",
                        "actor": next((a for a in rep.get("final_actors", []) if a.get("ref_id") == action.actor_id), None),
                        "pools_conserved": rep.get("pools_audit", {}).get("all_conserved"),
                    }
            elif cmd == "act":
                if not game_status_dict().get("running"):
                    return OasisEngineObservation.from_text(
                        "Error: Oasis window is not running. Click 'Launch Oasis' first.",
                        is_error=True,
                    )
                payload: dict[str, Any] = {
                    "actor_id": action.actor_id,
                    "action": str(action.intent_action or "idle").strip().lower(),
                }
                if action.target_pos is not None:
                    payload["target"] = action.target_pos
                if action.target_id is not None:
                    payload["target_id"] = action.target_id
                if action.intensity is not None:
                    payload["intensity"] = float(action.intensity)
                if action.text is not None:
                    if payload["action"] == "gesture":
                        payload["kind"] = action.text
                    else:
                        payload["text"] = action.text
                data = _req.post(f"{GAME_IPC_URL}/actor/intent", json=payload, timeout=3.0).json()
            elif cmd == "inspect":
                if not action.form_or_editor_id:
                    return OasisEngineObservation.from_text("Error: form_or_editor_id required for inspect", is_error=True)
                data = inspect_form_detailed(action.form_or_editor_id)
            elif cmd == "list_forms":
                cat = build_ck_catalog(cell_id=action.cell_id)
                rtype_filter = str(action.record_type or "").strip().lower()
                q_filter = str(action.query or "").strip().lower()
                rows = []
                for rec in cat.get("records", []):
                    rt = str(rec.get("record_type") or "")
                    eid = str(rec.get("editor_id") or "")
                    disp = str((rec.get("data") or {}).get("display_name") or "")
                    if rtype_filter and rt.lower() != rtype_filter:
                        continue
                    if q_filter and q_filter not in eid.lower() and q_filter not in disp.lower() and q_filter not in rt.lower():
                        continue
                    rows.append({
                        "editor_id": eid,
                        "form_id": rec.get("form_id"),
                        "record_type": rt,
                        "winning_plugin": rec.get("winning_plugin"),
                        "winning_file": rec.get("winning_file"),
                    })
                data = {"count": len(rows), "forms": rows}
            elif cmd == "save_form":
                if not action.form_or_editor_id:
                    return OasisEngineObservation.from_text("Error: form_or_editor_id required for save_form", is_error=True)
                if action.data is None:
                    return OasisEngineObservation.from_text("Error: data object required for save_form", is_error=True)
                mut_body: dict[str, Any] = {
                    "action": "create" if action.create else "update",
                    "cell_id": action.cell_id,
                    "editor_id": action.form_or_editor_id,
                    "data": action.data,
                }
                if action.record_type:
                    mut_body["record_type"] = action.record_type
                if action.keywords is not None:
                    mut_body["keywords"] = action.keywords
                if action.disabled is not None:
                    mut_body["disabled"] = action.disabled
                mut_res = _mutate_ck_object(mut_body)
                target_eid = mut_res.get("created_editor_id") or mut_res.get("updated_editor_id") or action.form_or_editor_id
                data = {
                    "ok": True,
                    "editor_id": target_eid,
                    "record": inspect_form_detailed(str(target_eid)),
                    "pools_conserved": ((mut_res.get("pools") or {}).get("audit") or {}).get("all_conserved"),
                }
            elif cmd == "revert_form":
                if not action.form_or_editor_id:
                    return OasisEngineObservation.from_text("Error: form_or_editor_id required for revert_form", is_error=True)
                mut_res = _mutate_ck_object({
                    "action": "revert",
                    "cell_id": action.cell_id,
                    "editor_id": action.form_or_editor_id,
                })
                restored = next(
                    (r for r in mut_res.get("records", []) if r.get("editor_id") == action.form_or_editor_id),
                    None,
                )
                data = {
                    "ok": True,
                    "reverted_editor_id": action.form_or_editor_id,
                    "record": inspect_form_detailed(action.form_or_editor_id) if restored else None,
                    "pools_conserved": ((mut_res.get("pools") or {}).get("audit") or {}).get("all_conserved"),
                }
            elif cmd == "update_cell_ref":
                if not action.ref_id:
                    return OasisEngineObservation.from_text("Error: ref_id required for update_cell_ref", is_error=True)
                ref_body: dict[str, Any] = {"cell_id": action.cell_id, "ref_id": action.ref_id}
                if action.base_editor_id:
                    ref_body["base"] = action.base_editor_id
                if action.target_pos is not None:
                    ref_body["position"] = action.target_pos
                if action.rotation_deg is not None:
                    ref_body["rotation_deg"] = action.rotation_deg
                if action.scale is not None:
                    ref_body["scale"] = float(action.scale)
                if action.disabled is not None:
                    ref_body["disabled"] = bool(action.disabled)
                cat = _save_staging_cell_ref(ref_body)
                cell_rec = next((r for r in cat.get("records", []) if r.get("editor_id") == action.cell_id), None) or {}
                placed = next(
                    (pr for pr in (cell_rec.get("data") or {}).get("placed_refs", []) if pr.get("ref_id") == action.ref_id),
                    None,
                )
                data = {"ok": True, "cell_id": action.cell_id, "ref": placed}
            elif cmd == "validate":
                data = validate_plugins()
            elif cmd == "compile":
                data = compile_world()
            elif cmd == "init_assets":
                data = _run_cli_json("forge-pack", ["init-assets", str(PLUGINS_DIR)], timeout=60.0)
            elif cmd == "simulate":
                data = run_headless_simulation(cell_id=action.cell_id, ticks=max(1, int(action.ticks)))
            elif cmd == "headless_smoke":
                data = _run_cli_json(
                    "oasis-game",
                    [
                        "--plugins",
                        str(PLUGINS_DIR),
                        "--opak",
                        str(OPAK_PATH),
                        "--cell",
                        action.cell_id,
                        "--headless-smoke",
                        str(max(1, int(action.ticks))),
                    ],
                    timeout=60.0,
                )
            elif cmd == "audit_pools":
                data = _run_cli_json(
                    "oasis-mcp",
                    ["call", "audit_resource_pools", json.dumps({"pools_state_path": str(POOLS_STATE_PATH)})],
                )
            elif cmd == "modeling_status":
                from oasis.modeling_bridge import probe_modeling_services

                data = probe_modeling_services()
            elif cmd == "import_forged_glb":
                if not action.glb_path:
                    return OasisEngineObservation.from_text("Error: glb_path required for import_forged_glb", is_error=True)
                if not action.form_or_editor_id:
                    return OasisEngineObservation.from_text("Error: form_or_editor_id required for import_forged_glb", is_error=True)
                from oasis import forge3d
                from oasis.routes import oasis as oasis_routes

                src = Path(action.glb_path).expanduser().resolve()
                if not src.is_file():
                    return OasisEngineObservation.from_text(f"Error: GLB file not found: {src}", is_error=True)
                norm_bytes, vert_count, dims = forge3d.normalize_glb_bytes(src.read_bytes())
                payload = oasis_routes._read_opak_payload()
                all_records = payload.get("records", [])
                raw_eid = action.form_or_editor_id.strip()
                existing = next((r for r in all_records if r.get("editor_id") == raw_eid and not r.get("deleted")), None)
                editor_id = raw_eid if existing else oasis_routes._normalize_new_editor_id(raw_eid)

                def _do_forged_import() -> dict[str, Any]:
                    staging_dir = oasis_routes._ensure_staging_plugin()
                    slug = forge3d._slug(editor_id)
                    mesh_vpath = f"meshes/forged/{slug}_{forge3d.short_content_hash(norm_bytes)}.glb"
                    mesh_abs = staging_dir / mesh_vpath
                    mesh_abs.parent.mkdir(parents=True, exist_ok=True)
                    mesh_abs.write_bytes(norm_bytes)
                    forge3d.apply_forged_assets_to_record(
                        editor_id=editor_id,
                        item_class=action.item_class,
                        primary_element=action.primary_element,
                        mass_mg=action.mass_mg,
                        dimensions_m=dims,
                        mesh_vpath=mesh_vpath,
                        existing_records=all_records,
                        ensure_staging_fn=oasis_routes._ensure_staging_plugin,
                        next_local_id_fn=oasis_routes._next_staging_local_id,
                        safe_stem_fn=oasis_routes._safe_file_stem,
                    )
                    return {"editor_id": editor_id, "mesh_vpath": mesh_vpath, "vertex_count": vert_count, "dimensions_m": dims}

                data = oasis_routes._run_staging_tx(_do_forged_import)
            elif cmd == "import_cell_glb":
                if not action.glb_path:
                    return OasisEngineObservation.from_text("Error: glb_path required for import_cell_glb", is_error=True)
                from oasis import forge3d
                from oasis.routes import oasis as oasis_routes

                src = Path(action.glb_path).expanduser().resolve()
                if not src.is_file():
                    return OasisEngineObservation.from_text(f"Error: GLB file not found: {src}", is_error=True)
                payload = oasis_routes._read_opak_payload()
                all_records = payload.get("records", [])
                raw_eid = (action.form_or_editor_id or action.cell_id or "staging:cell_custom").strip()
                existing = next((r for r in all_records if r.get("editor_id") == raw_eid and not r.get("deleted")), None)
                cell_eid = raw_eid if existing else oasis_routes._normalize_new_editor_id(raw_eid)
                glb_raw = src.read_bytes()

                def _do_cell_import() -> dict[str, Any]:
                    return forge3d.import_cell_glb(
                        cell_editor_id=cell_eid,
                        display_name=(action.display_name or cell_eid.split(":", 1)[-1]),
                        interior=bool(action.interior),
                        glb_bytes=glb_raw,
                        existing_records=all_records,
                        ensure_staging_fn=oasis_routes._ensure_staging_plugin,
                        next_local_id_fn=oasis_routes._next_staging_local_id,
                        safe_stem_fn=oasis_routes._safe_file_stem,
                        primary_element=action.primary_element,
                    )

                data = oasis_routes._run_staging_tx(_do_cell_import)
            elif cmd == "inspect_glb":
                from oasis import forge3d
                src: Path | None = None
                if action.glb_path:
                    cand = Path(action.glb_path).expanduser()
                    if not cand.is_absolute():
                        cand = (Path(SANCTUARY_DIR) / cand).resolve()
                    if cand.is_file():
                        src = cand
                elif action.form_or_editor_id:
                    rec = inspect_form_detailed(action.form_or_editor_id)
                    mesh_rel = str((rec.get("data") or {}).get("mesh_path") or "").lstrip("/\\")
                    if not mesh_rel:
                        return OasisEngineObservation.from_text(
                            f"Error: Form '{action.form_or_editor_id}' has no data.mesh_path",
                            is_error=True,
                        )
                    plugin_dirs = [
                        PLUGINS_DIR / "staging.oesl",
                        PLUGINS_DIR / "sanctuary.oesm",
                        PLUGINS_DIR / "core.oesm",
                        *sorted(PLUGINS_DIR.glob("*.oes*")),
                    ]
                    for pdir in plugin_dirs:
                        cand = (pdir / mesh_rel).resolve()
                        if cand.is_file():
                            src = cand
                            break
                else:
                    return OasisEngineObservation.from_text(
                        "Error: glb_path or form_or_editor_id required for inspect_glb",
                        is_error=True,
                    )
                if src is None or not src.is_file():
                    return OasisEngineObservation.from_text("Error: GLB file not found", is_error=True)
                info = forge3d.inspect_glb_bytes(src.read_bytes())
                data = {"ok": True, "path": str(src), **info}
            else:
                return OasisEngineObservation.from_text(f"Error: Unknown oasis_engine command '{cmd}'", is_error=True)
            return OasisEngineObservation.from_text(json.dumps(data, separators=(",", ":")), is_error=False)
        except Exception as exc:
            return OasisEngineObservation.from_text(f"Error: {exc}", is_error=True)


class OasisEngineTool(ToolDefinition[OasisEngineAction, OasisEngineObservation]):
    name = "oasis_engine"

    @classmethod
    def create(cls, conv_state: ConversationState, **params: Any) -> Sequence["OasisEngineTool"]:
        return [
            cls(
                action_type=OasisEngineAction,
                observation_type=OasisEngineObservation,
                description=(
                    "Inspect, list, create/update/revert Oasis Forms in staging.oesl, place/move cell refs, "
                    "validate/compile world.opak, regenerate VFS assets, run headless simulations/smoke tests, "
                    "or perceive/control Sebile's 3D body."
                ),
                annotations=ToolAnnotations(readOnlyHint=False),
                executor=_OasisEngineExecutor(),
            )
        ]


_ASSISTANT_SKILL_TOOL_MAP: dict[str, tuple[str, ...]] = {
    "web_browsing": ("web_search", "read_webpage", "http_probe", "open_in_browser", "browser_action"),
    "portrait_generation": ("generate_local_image", "apply_comfy_workflow"),
    "quest_system": ("add_quest",),
    "log_journaling": ("add_journal_entry",),
    "music_discovery": ("search_music", "read_webpage"),
    "feed_tuning": ("tune_feed_algorithm",),
    "oasis-embodiment": ("oasis_engine",),
}
_ALL_ASSISTANT_TOOL_NAMES: tuple[str, ...] = (
    "web_search",
    "read_webpage",
    "http_probe",
    "open_in_browser",
    "browser_action",
    "generate_local_image",
    "generate_v1_image",
    "apply_comfy_workflow",
    "add_quest",
    "add_journal_entry",
    "search_music",
    "tune_feed_algorithm",
    "oasis_engine",
)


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
    if not names:
        names = list(_ALL_ASSISTANT_TOOL_NAMES)
    return [Tool(name=n) for n in names]


_TOOLS_REGISTERED = False
_REG_LOCK = threading.Lock()


def register_sanctuary_openhands_tools() -> None:
    """Register GitBashTerminalTool (`terminal`), bounded `grep`/`glob`, and Sanctuary web/plan/assistant tools."""
    global _TOOLS_REGISTERED
    with _REG_LOCK:
        if _TOOLS_REGISTERED:
            return
        # Strip OpenHands' 7,500-char OOC Flask tutorial from non-native tool calling prompts.
        import openhands.sdk.llm.mixins.fn_call_converter as _fcc

        _fcc.IN_CONTEXT_LEARNING_EXAMPLE_PREFIX = lambda _tools: ""
        _fcc.IN_CONTEXT_LEARNING_EXAMPLE_SUFFIX = ""

        # Ensure built-in OpenHands tool modules are imported before overriding `terminal`/`grep`/`glob`
        _ = (
            FileEditorTool.name,
            GrepTool.name,
            GlobTool.name,
            TaskTrackerTool.name,
            AskUserTool.name,
            TaskToolSet.name,
        )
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
        register_tool(OasisEngineTool.name, OasisEngineTool)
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
    """Return True when a pre-tool Cloud gear error is quota/budget exhaustion or network-offline unreachable."""
    if _is_quota_error_text(text):
        return True
    if _is_offline_connection_error_text(text):
        v1_client.mark_endpoint_unreachable()
        return True
    return False


_OPENHANDS_LLM_TIMEOUT_SECONDS = 90
_OPENHANDS_DEEP_LLM_TIMEOUT_SECONDS = 180
_CLOUD_CONDENSER_MAX_SIZE = 72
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
    return any(tok in text for tok in _TRANSIENT_LLM_TOKENS)


def _is_timeout_llm_error(err: Any) -> bool:
    """Return True when an upstream LLM failure is a request/read/gateway timeout."""
    if err is None:
        return False
    cls_name = type(err).__name__.lower() if not isinstance(err, str) else ""
    text = f"{cls_name} {err}".lower()
    return any(tok in text for tok in _TIMEOUT_LLM_TOKENS)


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
        provider = v1_cfg["provider"]
        preset = v1_client.PROVIDER_ROLE_DEFAULTS.get(provider, {})
        cfg_fast = v1_cfg["fast_model"]
        cfg_priv = v1_cfg["private_model"]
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
        local_llm = LLM(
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
            num_retries=0,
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

    deep_llm = LLM(
        usage_id="deep_llm",
        model=cfg["litellm_model"],
        api_key=api_key,
        base_url=base_url,
        native_tool_calling=True,
        stream=False,
        max_input_tokens=deep_info["context_tokens"],
        max_output_tokens=None if deep_info.get("output_uncapped") else deep_info["max_output_tokens"],
        temperature=temperature,
        reasoning_effort=deep_re,
        capability_overrides=deep_caps,
        timeout=_OPENHANDS_DEEP_LLM_TIMEOUT_SECONDS,
        num_retries=0,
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
        fast_llm = LLM(
            usage_id="fast_llm",
            model=fast_litellm,
            api_key=api_key,
            base_url=base_url,
            native_tool_calling=True,
            stream=False,
            max_input_tokens=fast_info["context_tokens"],
            max_output_tokens=None if fast_info.get("output_uncapped") else fast_info["max_output_tokens"],
            temperature=temperature,
            reasoning_effort=fast_re,
            capability_overrides=fast_caps,
            timeout=_OPENHANDS_LLM_TIMEOUT_SECONDS,
            num_retries=0,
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
            num_retries=0,
            log_completions_to_file=False,
        )
    elif eff_gear == "fast":
        active_llm = fast_llm
    else:
        active_llm = deep_llm

    return active_llm, fast_llm, deep_llm


# --- Subagents, Skills, & Read-Only Action Policy ---


_ACTIVE_FAST_MODEL: str = ""


def register_sanctuary_subagents(cwd: str, fast_model: str = "") -> list[str]:
    """Register project, Sanctuary built-in, user, and SDK default subagents."""
    global _ACTIVE_FAST_MODEL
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

    _ACTIVE_FAST_MODEL = (fast_model or "").strip()
    for spec in _SANCTUARY_BUILTIN_SUBAGENTS:
        agent_def = AgentDefinition(
            name=spec["name"],
            description=spec["description"],
            tools=list(spec["tools"]),
            system_prompt=spec["system_prompt"],
        )
        base_factory = agent_definition_to_factory(agent_def, work_dir=work_dir)
        is_fast_tier = spec.get("tier") == "fast"

        def _make_tiered_factory(_base=base_factory, _is_fast=is_fast_tier):
            if not _is_fast:
                return _base

            def _factory(parent_llm: Any) -> Any:
                override = _ACTIVE_FAST_MODEL
                tiered_llm = (
                    parent_llm.model_copy(update={"model": override})
                    if override and getattr(parent_llm, "model", "") != override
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
) -> list[str]:
    """Return specialized `.agents/skills` names irrelevant to the current coding task."""
    if not cwd or not os.path.isdir(cwd):
        return []
    skills_dir = os.path.join(cwd, ".agents", "skills")
    if not os.path.isdir(skills_dir):
        return []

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
        if not head.startswith("---"):
            continue
        end_idx = head.find("\n---", 3)
        if end_idx == -1:
            continue
        frontmatter = head[3:end_idx]
        skill_name = entry
        triggers: list[str] = []
        for raw_line in frontmatter.splitlines():
            line = raw_line.strip()
            if line.lower().startswith("name:"):
                skill_name = line.split(":", 1)[1].strip().strip("'\"") or entry
            elif line.lower().startswith("triggers:"):
                raw_trigs = line.split(":", 1)[1].strip().strip("[]")
                triggers = [t.strip().strip("'\"").lower() for t in raw_trigs.split(",") if t.strip().strip("'\"")]

        if skill_name == "sanctuary-architecture" or not triggers:
            continue
        if leaf_subagent and skill_name == "multi-agent-workflow":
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
    "ask_user",
    "finish",
})
_READONLY_GIT_SUBCMDS = frozenset({"status", "diff", "log", "show", "branch", "rev-parse", "grep", "ls-files"})
_READONLY_BIN_NAMES = frozenset({
    "cd", "echo", "rg", "grep", "dir", "ls", "pwd", "cat", "head", "tail", "wc", "which", "findstr",
})


def _split_readonly_shell_segments(cmd: str) -> list[str] | None:
    """Split shell command on unquoted `;` and `|`, rejecting unquoted redirection or chaining."""
    clean = (cmd or "").replace("2>/dev/null", " ").strip()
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
            if ch == "&":
                return None
            if ch == "|" and nxt == "|":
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
        if head in ("python", "python3") and len(parts) >= 3 and parts[1] == "-m" and parts[2] == "py_compile":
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
    if tool_name == "oasis_engine":
        return str(getattr(action, "command", "") or "").strip().lower() in _OASIS_READONLY_COMMANDS
    if tool_name == "terminal":
        return _is_readonly_shell_cmd(str(getattr(action, "command", None) or ""))
    return False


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
        for text_key, line_key in (("old_str", "old_lines"), ("new_str", "new_lines"), ("file_text", "file_lines")):
            val = raw.get(text_key)
            if isinstance(val, str):
                summary[f"{text_key}_len"] = len(val)
                if val:
                    summary[line_key] = len(val.splitlines())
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


# --- In-Process OpenHands Execution ---


def _looks_cut_off_text(text: str) -> bool:
    """Return True if assistant text appears truncated mid-thought or ends with dangling punctuation."""
    stripped = str(text or "").strip()
    if not stripped:
        return True
    return stripped.endswith(("—", "--", "-", ":", ",", ";", "...", "…"))


def run_coding_turn(
    instruction: str,
    *,
    session_id: str | None = None,
    persona: str = "",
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
) -> tuple[str, list[dict[str, Any]]]:
    """Run an in-process OpenHands Conversation as the active Program and return `(final_text, tool_pairs)`."""
    from sanctuary.tools import tools as tools_mod
    from sanctuary.utils.utils import _build_tool_calls_pair

    clean_task = str(instruction or "").strip()
    if not clean_task:
        return "Error: Empty instruction.", []

    eff_band = "assistant" if tool_band == "assistant" else "coding"
    raw_gear = (gear or tier or "deep").strip().lower()
    if raw_gear == "deep_plan":
        eff_gear = "deep"
        is_plan_turn = True
    elif raw_gear in ("local", "fast", "deep", "vision"):
        eff_gear = raw_gear
    else:
        eff_gear = "deep"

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

    honey_mode = honey.resolve_honey_mode(
        task_query.strip() or clean_task,
        settings=_read_project_settings(settings_path),
    )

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
            Tool(name=TaskTrackerTool.name),
            Tool(name=WebSearchTool.name),
            Tool(name=ReadWebpageTool.name),
            Tool(name=HttpProbeTool.name),
            Tool(name=AskUserTool.name),
            Tool(name=OasisEngineTool.name),
        ]
        if not cfg.get("is_local"):
            agent_tools.append(Tool(name=TaskToolSet.name))
            agent_tools.append(Tool(name=GenerateV1ImageTool.name))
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

        suffix_parts = [f"Repository root: `{cwd}`."]
        if focus_rel:
            suffix_parts.append(f"Primary focus path: `{focus_rel}`.")
        if path_warning:
            suffix_parts.append(f"Note: {path_warning}")
        if is_plan_turn:
            suffix_parts.append(
                "PLAN MODE IS ACTIVE: Inspect the codebase read-only using `file_editor` (`view`), `grep`, `glob`, "
                "`web_search`, and `read_webpage`. Do NOT modify files or run mutating commands. "
                "Present your final plan wrapped inside a fenced ```sanctuary-plan block so the user can review and click Proceed."
            )
        else:
            suffix_parts.append(
                "Verify touched code via `terminal` (`" + workspace_python(cwd) + "` / `node --test`), "
                "Exercise every new UI handler/endpoint in a test (bundling alone does not catch missing ES imports or runtime ReferenceErrors). "
                "Always use forward slashes in terminal paths (e.g. .venv/Scripts/python.exe, never backslashes). "
                "rebuild packaged artifacts before `finish` when touched "
                "(`node scripts/buildWeb.js` for `packages/*/web/`; "
                "`.venv/Scripts/python.exe packages/browser/gecko/bootstrap_gecko.py --rebrand-dist dist/browser/lm-sanctuary` "
                "+ clear `data/browser/gecko_profile/startupCache` for `packages/browser/gecko/`), "
                "and call `finish` with your concise user-facing response in character."
            )
        if not is_plan_turn and not cfg.get("is_local"):
            suffix_parts.append(
                "Batch independent read-only calls in parallel; for multi-layer tasks (3+ subsystems), "
                "delegate self-contained layers to TaskToolSet workers."
            )
        if "[shared oasis form:" in (task_query or clean_task or "").lower():
            suffix_parts.append(
                "Shared Oasis Form attached: call `oasis_engine(command='inspect', form_or_editor_id=...)` FIRST before grepping source files."
            )
        honey_prompt = honey.build_honey_prompt(honey_mode)
        if honey_prompt:
            suffix_parts.append(honey_prompt)
        repo_map = honey.build_repo_map(cwd, mode=honey_mode)
        if repo_map:
            suffix_parts.append(repo_map)
        from sanctuary.core.program_config import load_agents_md

        agents_md = load_agents_md(cwd)
        if agents_md:
            suffix_parts.append(f"# WORKSPACE AGENTS.MD\n{agents_md}")
        if persona and persona.strip():
            suffix_parts.append(
                "# ASSISTANT IDENTITY & VOICE (MANDATORY)\n"
                "Stay strictly in character in every `finish` message, `ask_user` question, and direct reply. "
                "When you locate the target code, edit it immediately with `file_editor` rather than over-exploring, "
                "and report back in character — never as a generic assistant. "
                "Always speak in first person ('I'), never referring to yourself by name in the third person even when editing files or actor records that share your name."
            )

        disabled_skills = compute_disabled_project_skills(
            cwd, task_query.strip() or clean_task, focus_path=focus_rel, subagent_name=subagent or None
        )
        agent_context = AgentContext(
            system_message_suffix="\n".join(suffix_parts),
            load_project_skills=True,
            load_user_skills=False,
            disabled_skills=disabled_skills,
        )

    condenser = (
        LLMSummarizingCondenser(llm=fast_llm, max_size=20, keep_first=2)
        if cfg.get("is_local")
        else LLMSummarizingCondenser(llm=fast_llm, max_size=_CLOUD_CONDENSER_MAX_SIZE, keep_first=4)
    )
    active_mcp_servers = _resolve_oasis_mcp_config() if (eff_band == "coding" and not is_plan_turn) else {}
    agent_kwargs: dict[str, Any] = {
        "llm": active_llm,
        "persona": persona.strip() or None,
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
    current_llm_role = "fast" if active_llm is fast_llm else "deep"
    kicked_down = False
    consecutive_errors = 0
    consecutive_agent_errors = 0
    agent_err_nudge_pending = False
    readonly_action_streak = 0
    assistant_media_output = ""
    conversation: Any = None

    seen_calls: set[str] = set()
    seen_results: set[str] = set()
    pending_args: dict[str, dict[str, Any]] = {}
    recorded_pairs: list[dict[str, Any]] = []
    last_error = ""
    conversation_error_detail = ""
    has_mutated_files = False
    needs_web_build = False
    needs_gecko_repack = False
    needs_oasis_rust_build = False
    build_gate_nudged = False
    readonly_obs_streak = 0
    readonly_nudges = 0
    readonly_nudge_pending = False
    agent_action_turns = 0
    seen_llm_turns: set[str] = set()
    soft_budget_nudged = False
    soft_budget_nudge_pending = False
    verify_ext_used = False
    final_wrapup_attempted = False
    finish_called = False
    unfinished_exit_nudges = 0

    metis_baton_checked_err = False
    metis_baton_checked_ro = False

    def _should_escalate_with_metis(reason_tag: str, detail: str) -> bool:
        if cfg.get("routing_policy") not in ("auto", "eco_flash"):
            return False
        if not v1_client.supports_systemone(cfg.get("base_url")):
            return False
        dec = v1_client.systemone_decide(
            state=f"reason={reason_tag}\ntask={clean_task[:300]}\ndetail={detail[:300]}",
            questions={
                "escalate": {
                    "type": "noul",
                    "instructions": "Should the coding harness switch from the fast model up to the flagship deep coding model now?",
                    "criteria": {
                        "true": "task hit a non-trivial error or unproductive search loop needing flagship reasoning",
                        "false": "minor/expected step that the fast model can finish",
                    },
                }
            },
            sensitive=False,
            timeout=2.5,
        )
        if isinstance(dec, dict) and isinstance(dec.get("escalate"), dict):
            return float(dec["escalate"].get("true", 0.0)) >= 0.65
        return False

    def on_event(event: Any) -> None:
        nonlocal last_error, conversation_error_detail, has_mutated_files, needs_web_build, needs_gecko_repack, needs_oasis_rust_build, readonly_obs_streak, readonly_nudges, readonly_nudge_pending, current_llm_role, kicked_down, consecutive_errors, consecutive_agent_errors, agent_err_nudge_pending, readonly_action_streak, assistant_media_output, metis_baton_checked_err, metis_baton_checked_ro, agent_action_turns, soft_budget_nudged, soft_budget_nudge_pending, finish_called
        if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
            _signal_conversation_cancel(conversation)
            return
        if ConversationErrorEvent is not None and isinstance(event, ConversationErrorEvent):
            detail = str(getattr(event, "detail", "") or getattr(event, "code", "") or "").strip()
            if detail:
                conversation_error_detail = detail
            return
        if isinstance(event, ActionEvent) and event.action is not None:
            call_id = str(event.tool_call_id or event.id)
            if call_id in seen_calls:
                return
            seen_calls.add(call_id)
            t_name = str(event.tool_name or "tool")
            if t_name == "finish":
                finish_called = True
            args = _summarize_action_args(event.tool_name, event.action)
            pending_args[call_id] = args
            turn_key = str(getattr(event, "llm_response_id", "") or call_id)
            if turn_key not in seen_llm_turns:
                seen_llm_turns.add(turn_key)
                agent_action_turns += 1
            if (
                eff_band == "coding"
                and not is_plan_turn
                and max_steps >= 20
                and not soft_budget_nudged
                and not final_wrapup_attempted
                and agent_action_turns >= int(max_steps * 0.78)
                and conversation is not None
            ):
                soft_budget_nudged = True
                soft_budget_nudge_pending = True
                try:
                    conversation.pause()
                except Exception:
                    pass

            if is_readonly_action(event):
                readonly_action_streak += 1
            else:
                readonly_action_streak = 0
            if (
                baton_enabled
                and current_llm_role == "fast"
                and not kicked_down
                and conversation is not None
                and (
                    readonly_action_streak >= 12
                    or (
                        readonly_action_streak == 6
                        and not metis_baton_checked_ro
                        and _should_escalate_with_metis("readonly_streak_6", f"{t_name}({args})")
                    )
                )
            ):
                metis_baton_checked_ro = True
                conversation.switch_llm(deep_llm)
                current_llm_role = "deep"
                kicked_down = True
            elif readonly_action_streak == 6:
                metis_baton_checked_ro = True

            if session_id:
                with tools_mod.session_tool_calls_lock:
                    lst = tools_mod.session_tool_calls.setdefault(session_id, [])
                    if not any(item.get("id") == call_id for item in lst):
                        lst.append(
                            {
                                "id": call_id,
                                "name": t_name,
                                "args": args,
                                "status": "running",
                                "response": "",
                                "start_time": time.time(),
                            }
                        )
        elif isinstance(event, _RESULT_EVENT_TYPES):
            call_id = str(getattr(event, "tool_call_id", "") or getattr(event, "action_id", "") or event.id)
            if call_id in seen_results:
                return
            seen_results.add(call_id)
            obs = getattr(event, "observation", None)
            is_agent_err = bool(AgentErrorEvent is not None and isinstance(event, AgentErrorEvent))
            out_text = _extract_observation_text(event)
            if is_agent_err and not out_text:
                out_text = str(getattr(event, "error", "") or "Agent error")[:2000]
            is_err = bool(isinstance(event, UserRejectObservation) or is_agent_err or getattr(obs, "is_error", False))
            if is_err and out_text:
                last_error = out_text
            t_name = str(getattr(event, "tool_name", "error") or "error")
            args = pending_args.pop(call_id, {})

            if t_name == "finish":
                finish_called = True
            else:
                if is_agent_err:
                    agent_action_turns += 1
                    consecutive_agent_errors += 1
                    if (
                        eff_band == "coding"
                        and not is_plan_turn
                        and not final_wrapup_attempted
                        and consecutive_agent_errors >= 4
                        and conversation is not None
                    ):
                        consecutive_agent_errors = 0
                        agent_err_nudge_pending = True
                        if baton_enabled and current_llm_role == "fast" and not kicked_down:
                            conversation.switch_llm(deep_llm)
                            current_llm_role = "deep"
                            kicked_down = True
                        try:
                            conversation.pause()
                        except Exception:
                            pass
                elif not is_err:
                    consecutive_agent_errors = 0
                if is_err:
                    consecutive_errors += 1
                    should_kick = consecutive_errors >= 2
                    if (
                        not should_kick
                        and consecutive_errors == 1
                        and baton_enabled
                        and current_llm_role == "fast"
                        and not kicked_down
                        and not metis_baton_checked_err
                    ):
                        metis_baton_checked_err = True
                        should_kick = _should_escalate_with_metis("first_tool_error", f"{t_name}: {out_text}")
                    if (
                        baton_enabled
                        and current_llm_role == "fast"
                        and not kicked_down
                        and should_kick
                        and conversation is not None
                    ):
                        conversation.switch_llm(deep_llm)
                        current_llm_role = "deep"
                        kicked_down = True
                else:
                    consecutive_errors = 0
                    is_mutating = (
                        (t_name == "file_editor" and args.get("command") in ("create", "str_replace", "insert"))
                        or (t_name == "oasis_engine" and args.get("command") in ("save_form", "revert_form", "update_cell_ref", "compile"))
                        or (t_name == "terminal" and not _is_readonly_shell_cmd(str(args.get("command") or "")))
                    )
                    if is_mutating:
                        readonly_obs_streak = 0
                    elif eff_band == "coding" and not is_plan_turn:
                        readonly_obs_streak += 1
                        if (
                            max_steps >= 20
                            and readonly_obs_streak >= 14
                            and readonly_nudges < 2
                            and conversation is not None
                        ):
                            readonly_obs_streak = 0
                            readonly_nudges += 1
                            readonly_nudge_pending = True
                            try:
                                conversation.pause()
                            except Exception:
                                pass
                    if (
                        (t_name == "file_editor" and args.get("command") in ("create", "str_replace", "insert"))
                        or (t_name == "oasis_engine" and args.get("command") in ("save_form", "revert_form", "update_cell_ref", "compile"))
                    ):
                        has_mutated_files = True
                    if t_name == "file_editor" and args.get("command") in ("create", "str_replace", "insert"):
                        norm_p = str(args.get("path") or "").replace("\\", "/").lower()
                        if "packages/" in norm_p and "/web/" in norm_p:
                            needs_web_build = True
                        if "packages/browser/gecko/" in norm_p:
                            needs_gecko_repack = True
                        if "packages/oasis/engine/" in norm_p:
                            needs_oasis_rust_build = True
                    elif t_name == "terminal":
                        cmd_low = str(args.get("command") or "").lower()
                        if "buildweb.js" in cmd_low or "npm run build" in cmd_low or "npm.cmd run build" in cmd_low:
                            needs_web_build = False
                        if "bootstrap_gecko.py" in cmd_low and "--rebrand-dist" in cmd_low:
                            needs_gecko_repack = False
                        if "cargo build" in cmd_low:
                            needs_oasis_rust_build = False
                    if (
                        baton_enabled
                        and current_llm_role == "deep"
                        and not kicked_down
                        and not has_active_plan
                        and not (needs_web_build or needs_gecko_repack or needs_oasis_rust_build)
                        and conversation is not None
                        and (
                            (t_name == "file_editor" and args.get("command") in ("create", "str_replace", "insert"))
                            or (t_name == "oasis_engine" and args.get("command") in ("save_form", "revert_form", "update_cell_ref", "compile"))
                        )
                    ):
                        conversation.switch_llm(fast_llm)
                        current_llm_role = "fast"

            if (
                eff_band == "assistant"
                and not is_err
                and t_name in ("generate_local_image", "apply_comfy_workflow")
                and out_text
                and conversation is not None
            ):
                assistant_media_output = out_text
                try:
                    conversation.pause()
                except Exception:
                    pass

            if session_id:
                with tools_mod.session_tool_calls_lock:
                    lst = tools_mod.session_tool_calls.setdefault(session_id, [])
                    matched = next((item for item in reversed(lst) if item.get("id") == call_id), None)
                    status_label = "error" if is_err else "done"
                    if matched is not None:
                        matched["status"] = status_label
                        matched["response"] = out_text[:1500]
                        matched["duration"] = round(
                            time.time() - float(matched.get("start_time") or time.time()), 2
                        )
                    else:
                        lst.append(
                            {
                                "id": call_id,
                                "name": t_name,
                                "args": args,
                                "status": status_label,
                                "response": out_text[:1500],
                                "duration": 0.0,
                            }
                        )

            recorded_pairs.extend(_build_tool_calls_pair(t_name, args, out_text[:1500], idx=len(recorded_pairs)))
            if on_progress is not None:
                try:
                    on_progress(list(recorded_pairs))
                except Exception:
                    pass

    max_steps = max(5, int(max_iterations))
    conv_kwargs: dict[str, Any] = {
        "agent": agent,
        "workspace": cwd,
        "callbacks": [on_event],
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

    run_entry: dict[str, Any] | None = None
    final_text = ""
    exec_status = ConversationExecutionStatus.FINISHED
    honey_token = honey.set_active_honey_mode(honey_mode)
    try:
        conversation = Conversation(**conv_kwargs)
        use_always_confirm = is_plan_turn or cfg["security_preset"] == "ask_always"
        conversation.set_confirmation_policy(AlwaysConfirm() if use_always_confirm else NeverConfirm())

        term_execs: list[Any] = []
        try:
            t_map = getattr(agent, "tools_map", None) or {}
            t_tool = t_map.get(TerminalTool.name)
            if t_tool is not None and getattr(t_tool, "executor", None) is not None:
                term_execs.append(t_tool.executor)
        except Exception:
            pass
        run_entry = {"conv": conversation, "cancel_event": cancel_event, "executors": term_execs}
        _register_run(session_id, run_entry)
        conversation.send_message(clean_task)
        step_count = 0
        readonly_streak = 0
        transient_retries = 0
        while not cancel_event.is_set() and not (session_id and session_id in cancelled_sessions):
            step_count += 1
            if step_count > max_steps:
                exec_status = ConversationExecutionStatus.ERROR
                last_error = f"Agent reached maximum step limit ({max_steps}) without calling finish."
                break

            try:
                conversation.run()
            except Exception as run_exc:
                is_timeout = _is_timeout_llm_error(run_exc)
                is_cancelled = cancel_event.is_set() or (session_id and session_id in cancelled_sessions)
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
                        conversation_error_detail = ""
                    if is_timeout or transient_retries >= 2:
                        try:
                            conversation.condense()
                            print("[OpenHands] Condensed conversation history before transient retry.", flush=True)
                        except Exception:
                            pass
                    if (
                        transient_retries >= 1
                        and current_llm_role == "deep"
                        and fast_llm.model != deep_llm.model
                    ):
                        conversation.switch_llm(fast_llm)
                        current_llm_role = "fast"
                    continue
                if (
                    is_timeout
                    and not final_wrapup_attempted
                    and not is_cancelled
                    and (len(recorded_pairs) > 0 or has_mutated_files or is_plan_turn)
                ):
                    final_wrapup_attempted = True
                    if conversation.state.execution_status == ConversationExecutionStatus.ERROR:
                        conversation.state.execution_status = ConversationExecutionStatus.IDLE
                        conversation_error_detail = ""
                    try:
                        conversation.condense()
                    except Exception:
                        pass
                    if current_llm_role == "deep" and fast_llm.model != deep_llm.model:
                        conversation.switch_llm(fast_llm)
                        current_llm_role = "fast"
                    conversation.max_iteration_per_run = 2
                    conversation.send_message(
                        "An upstream LLM timeout occurred after substantial progress. Do NOT call any exploration or shell tools — "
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
            if assistant_media_output and exec_status == ConversationExecutionStatus.PAUSED:
                final_text = assistant_media_output
                exec_status = ConversationExecutionStatus.FINISHED
                break
            if readonly_nudge_pending and exec_status == ConversationExecutionStatus.PAUSED:
                readonly_nudge_pending = False
                if baton_enabled and current_llm_role == "fast" and not kicked_down:
                    conversation.switch_llm(deep_llm)
                    current_llm_role = "deep"
                    kicked_down = True
                conversation.send_message(
                    "Exploration limit reached (14 consecutive read-only tool calls without editing). "
                    "Stop searching — apply your changes now with `file_editor`, run targeted verification "
                    "via `terminal`, and call `finish` (or call `finish` directly explaining what blocked you)."
                )
                continue

            if agent_err_nudge_pending and exec_status == ConversationExecutionStatus.PAUSED:
                agent_err_nudge_pending = False
                conversation.send_message(
                    "Repeated tool call errors detected. Check tool arguments/schema, use "
                    "`oasis_engine(command='inspect_glb', ...)` for GLB inspection, and `python` directly in `terminal`. "
                    "Continue or call `finish` explaining what blocked you."
                )
                continue

            if soft_budget_nudge_pending and exec_status == ConversationExecutionStatus.PAUSED:
                soft_budget_nudge_pending = False
                conversation.send_message(
                    "Budget checkpoint (~20% steps remaining): stop expanding scope — finish current edits, "
                    "run required builds/tests, and call `finish` (or summarize remaining items cleanly)."
                )
                continue

            if exec_status == ConversationExecutionStatus.ERROR:
                is_max_iters = "maximum iterations" in conversation_error_detail.lower()
                if (
                    is_max_iters
                    and eff_band == "coding"
                    and not is_plan_turn
                    and has_mutated_files
                    and (needs_web_build or needs_gecko_repack or needs_oasis_rust_build)
                    and not verify_ext_used
                    and not final_wrapup_attempted
                ):
                    verify_ext_used = True
                    conversation_error_detail = ""
                    conversation.max_iteration_per_run = 12
                    conversation.send_message(
                        "Step budget reached with unbuilt edits. One-time 12-step extension granted: "
                        "run the required build/test commands now and call `finish`."
                    )
                    continue
                if (
                    is_max_iters
                    and not final_wrapup_attempted
                    and eff_band == "coding"
                    and (len(recorded_pairs) > 0 or has_mutated_files or is_plan_turn)
                ):
                    final_wrapup_attempted = True
                    conversation_error_detail = ""
                    if current_llm_role == "fast" and deep_llm.model != fast_llm.model:
                        conversation.switch_llm(deep_llm)
                        current_llm_role = "deep"
                    conversation.max_iteration_per_run = 3
                    conversation.send_message(
                        "Step budget reached. Do NOT call any exploration or shell tools — call `finish` immediately "
                        "with a concise summary of the changes applied (or your plan if in plan mode)."
                    )
                    continue

            if exec_status == ConversationExecutionStatus.STUCK:
                if baton_enabled and current_llm_role == "fast" and not kicked_down:
                    conversation.switch_llm(deep_llm)
                    current_llm_role = "deep"
                    kicked_down = True
                    conversation.send_message(
                        "Execution got stuck on the fast model. Diagnose the root cause, verify carefully, and call `finish` with your response."
                    )
                    continue

            if exec_status == ConversationExecutionStatus.WAITING_FOR_CONFIRMATION:
                pending = ConversationState.get_unmatched_actions(conversation.state.events)
                mutating = [act for act in pending if not is_readonly_action(act)]
                if not mutating:
                    readonly_streak += 1
                    if not is_plan_turn and max_steps >= 20 and readonly_streak >= 12:
                        readonly_streak = 0
                        if baton_enabled and current_llm_role == "fast" and not kicked_down:
                            conversation.switch_llm(deep_llm)
                            current_llm_role = "deep"
                            kicked_down = True
                        conversation.reject_pending_actions(
                            "Exploration limit reached (12 consecutive read-only batches without editing). "
                            "Stop searching — apply your changes now with `file_editor`, run targeted verification "
                            "via `terminal`, and call `finish` (or call `finish` directly if no edit is required)."
                        )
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

                readonly_streak = 0
                approved_all = True
                for act in mutating:
                    details = json.dumps(_summarize_action_args(act.tool_name, act.action), ensure_ascii=False)
                    if not tools_mod.confirm_tool_execution(str(act.tool_name or "tool"), details):
                        approved_all = False
                        break
                if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
                    raise InterruptedError("Coding session cancelled by user request.")
                if not approved_all:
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
                and not build_gate_nudged
                and not final_wrapup_attempted
                and (needs_web_build or needs_gecko_repack or needs_oasis_rust_build)
            ):
                build_gate_nudged = True
                missing_cmds: list[str] = []
                if needs_web_build:
                    missing_cmds.append("`node scripts/buildWeb.js` (updates `dist/web/`)")
                if needs_gecko_repack:
                    missing_cmds.append(
                        "`" + workspace_python(cwd) + " packages/browser/gecko/bootstrap_gecko.py --rebrand-dist dist/browser/lm-sanctuary` "
                        "and clear `data/browser/gecko_profile/startupCache`"
                    )
                if needs_oasis_rust_build:
                    missing_cmds.append("`cd packages/oasis/engine && cargo build --release --workspace`")
                conversation.send_message(
                    "Build gate: you edited runtime source files without rebuilding their packaged output. Run: "
                    + "; ".join(missing_cmds)
                    + ", then call `finish`."
                )
                continue

            final_text = get_agent_final_response(conversation.state.events).strip()
            if (
                eff_band == "coding"
                and exec_status == ConversationExecutionStatus.FINISHED
                and not finish_called
                and not final_wrapup_attempted
                and unfinished_exit_nudges < 2
                and (len(recorded_pairs) > 0 or has_mutated_files or _looks_cut_off_text(final_text))
            ):
                unfinished_exit_nudges += 1
                conversation.send_message(
                    "You stopped without calling `finish` (your last message ended mid-thought or without a tool call). "
                    "Do NOT stop early — issue your next tool call to complete the task, or call `finish` with your complete in-character response."
                )
                continue
            break
    except InterruptedError:
        raise
    except Exception as exc:
        if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
            raise InterruptedError("Coding session cancelled by user request.") from exc
        if not cfg.get("is_local") and cfg.get("api_key") and _is_quota_error_text(str(exc)):
            v1_client.mark_quota_exhausted(cfg["api_key"])
        if _is_transient_llm_error(exc) and (recorded_pairs or has_mutated_files):
            return _format_partial_progress_on_error(exc, recorded_pairs, has_mutated_files=has_mutated_files), recorded_pairs
        return f"Error: [OpenHands] {type(exc).__name__}: {exc}", recorded_pairs
    finally:
        honey.reset_active_honey_mode(honey_token)
        if run_entry is not None:
            _unregister_run(session_id, run_entry)
        if conversation is not None:
            try:
                conversation.close()
            except Exception:
                pass

    if cancel_event.is_set() or (session_id and session_id in cancelled_sessions):
        raise InterruptedError("Coding session cancelled by user request.")

    if exec_status in (ConversationExecutionStatus.ERROR, ConversationExecutionStatus.STUCK):
        if final_wrapup_attempted and final_text:
            return final_text, recorded_pairs
        err_detail = final_text or conversation_error_detail or last_error or "Agent stopped before finishing."
        if not cfg.get("is_local") and cfg.get("api_key") and _is_quota_error_text(err_detail):
            v1_client.mark_quota_exhausted(cfg["api_key"])
        return (
            f"Error: [OpenHands {exec_status.value}] {err_detail}",
            recorded_pairs,
        )
    if not final_text:
        if assistant_media_output:
            return assistant_media_output, recorded_pairs
        return (
            f"Error: [OpenHands {exec_status.value}] {conversation_error_detail or last_error or 'No final response produced before iteration limit.'}",
            recorded_pairs,
        )
    return final_text, recorded_pairs


run_turn = run_coding_turn


def _create_isolated_worktree(repo_root: str) -> tuple[str, str]:
    """Create a temporary detached git worktree for `isolate=True`."""
    wt_root = tempfile.mkdtemp(prefix="sanctuary_oh_wt_")
    os.rmdir(wt_root)
    proc = subprocess.run(
        ["git", "-C", repo_root, "worktree", "add", "--detach", wt_root, "HEAD"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        return "", f"git worktree add failed: {(proc.stderr or proc.stdout).strip()}"
    return wt_root, ""


def _cleanup_isolated_worktree(repo_root: str, wt_root: str) -> str:
    if not wt_root or not os.path.isdir(wt_root):
        return ""
    status = subprocess.run(
        ["git", "-C", wt_root, "status", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if status.returncode == 0 and (status.stdout or "").strip():
        return wt_root
    subprocess.run(
        ["git", "-C", repo_root, "worktree", "remove", "--force", wt_root],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return ""


def delegate_coding(
    task: str = "",
    instruction: str = "",
    path: str = "",
    model: str = "auto",
    subagent: str = "",
    resume: bool = True,
    isolate: bool = False,
    **kwargs: Any,
) -> str:
    """Delegate a coding task to the in-process OpenHands harness (with optional isolated git worktree)."""
    from sanctuary.tools import tools as tools_mod

    clean_task = str(task or instruction or kwargs.get("prompt") or "").strip()
    if not clean_task:
        return "Error: `task` / `instruction` must not be empty when calling delegate_coding."

    session_id = tools_mod.current_session_id.get()
    repo_root, _, _ = tools_mod.resolve_coding_workspace(path)
    target_path = path
    wt_root = ""
    if isolate:
        wt_root, wt_err = _create_isolated_worktree(repo_root)
        if wt_err:
            return f"Error: {wt_err}"
        target_path = wt_root

    try:
        final_text, _ = run_coding_turn(
            clean_task,
            session_id=session_id,
            path=target_path,
            model=model,
            subagent=subagent,
        )
        return final_text
    except InterruptedError:
        return "Coding job cancelled by user request."
    finally:
        if wt_root:
            kept = _cleanup_isolated_worktree(repo_root, wt_root)
            if kept:
                print(f"[OpenHands] Preserved dirty isolated worktree: {kept}", flush=True)
