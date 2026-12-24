"""Clean-room Sebile tool schemas, path-sandboxed local executors, and domain extension hooks (zero regex)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
import copy
from dataclasses import dataclass, field
import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlparse
import uuid

import requests

from sebile.output_compaction import compress_terminal_output
from shell import paths as _shell_paths
from shell.paths import OASIS_PLUGINS_DIR, SCRATCH_DIR
from shell.utils import lifecycle

_INITIAL_SCRATCH_DIR = SCRATCH_DIR

CORE_TOOL_NAMES: tuple[str, ...] = (
    "read_file",
    "write_file",
    "apply_patch",
    "run_command",
    "search_code",
)

CODING_GATED_TOOL_NAMES: frozenset[str] = frozenset({
    "read_file",
    "write_file",
    "apply_patch",
    "run_command",
    "search_code",
    "spawn_subagent",
    "forge_pack",
    "oasis_engine",
    "update_plan_step",
    "add_coding_note",
    "end_coding",
})

_TOOL_GROUP_ALIASES: dict[str, tuple[str, ...]] = {
    "file_editor": ("read_file", "write_file", "apply_patch"),
    "grep": ("search_code",),
    "glob": ("search_code",),
    "terminal": ("run_command",),
    "bash": ("run_command",),
}

_SKIP_SEARCH_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        "target",
        "dist",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "build",
        "data",
    }
)
_MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024
_BLOCKED_PROBE_HEADERS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie", "x-api-key"}
)
_VALID_FORGE_PACK_CMDS: frozenset[str] = frozenset({"validate", "build", "inspect", "init-assets"})
_MAX_READ_LINES: int = 400
_MAX_CMD_OUTPUT_CHARS: int = 12_000


class SandboxViolationError(PermissionError):
    """Raised when a tool attempts to access or mutate a path outside its sandbox."""


def _resolve_scratch_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if SCRATCH_DIR != _INITIAL_SCRATCH_DIR:
        return Path(SCRATCH_DIR)
    return Path(_shell_paths.SCRATCH_DIR)


@dataclass(slots=True)
class ToolContext:
    """Execution environment passed to every clean-room Sebile tool executor."""

    workdir: Path
    program_id: str = "sebile"
    session_id: str = "default"
    scratch_dir: Path | None = None
    read_only: bool = False
    extra_read_roots: tuple[Path, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    timeout_s: float = 60.0
    coding_gated: bool = False
    coding_active: bool = False
    coding_ended: bool = False
    coding_goal: str = ""
    end_coding_summary: str = ""
    model_name: str = ""
    context_window_tokens: int = 0
    compaction_limit_tokens: int = 0
    context_used_tokens: int = 0
    effective_token_budget: int = 0
    allowed_tools: tuple[str, ...] | None = None
    cancel_event: threading.Event | None = None
    register_process: Callable[[subprocess.Popen[Any]], None] | None = None
    unregister_process: Callable[[subprocess.Popen[Any]], None] | None = None

    def __post_init__(self) -> None:
        self.workdir = Path(self.workdir).expanduser().resolve()
        self.program_id = str(self.program_id or "sebile").strip() or "sebile"
        self.session_id = str(self.session_id or "default").strip() or "default"
        if self.scratch_dir is not None:
            self.scratch_dir = Path(self.scratch_dir).expanduser().resolve()
        self.extra_read_roots = tuple(Path(p).expanduser().resolve() for p in self.extra_read_roots)
        self.env = {str(k): str(v) for k, v in dict(self.env).items()}
        self.timeout_s = max(1.0, float(self.timeout_s))

    @property
    def effective_scratch_dir(self) -> Path:
        return _resolve_scratch_dir(self.scratch_dir).expanduser().resolve()


@dataclass(slots=True, frozen=True)
class ToolSpec:
    """Declarative OpenAI tool schema paired with its local executor."""

    name: str
    description: str
    parameters: dict[str, Any]
    executor: Callable[[dict[str, Any], ToolContext], str]
    domain: str = "core"
    is_mutating: bool = False
    aliases: tuple[str, ...] = ()

    def to_openai_schema(self) -> dict[str, Any]:
        """Serialize this tool into an OpenAI-compatible `function` tool definition."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": copy.deepcopy(self.parameters),
            },
        }


def resolve_sandbox_path(
    raw_path: str | os.PathLike[str],
    workdir: str | os.PathLike[str],
    *,
    for_write: bool,
    scratch_dir: str | os.PathLike[str] | None = None,
    extra_read_roots: Sequence[str | os.PathLike[str]] = (),
) -> Path:
    """Resolve `raw_path` and enforce strict containment inside `workdir` or `SCRATCH_DIR`."""
    if not isinstance(raw_path, (str, os.PathLike)):
        raise TypeError(f"path must be str or PathLike, got {type(raw_path).__name__}")
    raw_str = os.fspath(raw_path).strip()
    if not raw_str or "\x00" in raw_str:
        raise ValueError("path must be a non-empty valid filesystem path")

    workdir_root = Path(workdir).expanduser().resolve()
    scratch_root = _resolve_scratch_dir(scratch_dir).expanduser().resolve()

    cand = Path(raw_str).expanduser()
    resolved = cand.resolve() if cand.is_absolute() else (workdir_root / cand).resolve()

    if for_write:
        in_workdir = resolved.is_relative_to(workdir_root)
        in_scratch = resolved.is_relative_to(scratch_root)
        if not (in_workdir or in_scratch):
            raise SandboxViolationError(
                f"Write path '{raw_str}' -> '{resolved}' escapes workdir '{workdir_root}' and SCRATCH_DIR '{scratch_root}'."
            )
        rel_parts = resolved.relative_to(workdir_root if in_workdir else scratch_root).parts
        if ".git" in rel_parts:
            raise SandboxViolationError(f"Refusing to write inside '.git' metadata directory: '{resolved}'.")
        return resolved

    allowed_read_roots = (
        workdir_root,
        scratch_root,
        *(Path(r).expanduser().resolve() for r in extra_read_roots),
    )
    if not any(resolved.is_relative_to(root) for root in allowed_read_roots):
        raise SandboxViolationError(
            f"Read path '{raw_str}' -> '{resolved}' is outside allowed roots ({workdir_root}, {scratch_root})."
        )
    return resolved


# ---------------------------------------------------------------------------
# Shell resolution & bounded command execution
# ---------------------------------------------------------------------------

_SHELL_PROBE_LOCK = threading.Lock()
_CACHED_SHELL: tuple[str, list[str], str] | None = None


def _probe_bash_executable(bash_path: str) -> bool:
    """Return True if a candidate bash binary starts cleanly (handles sandboxed Windows Git Bash failures)."""
    try:
        proc = subprocess.run(
            [bash_path, "-c", "true"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5.0,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def resolve_shell() -> tuple[str, list[str], str]:
    """Return `(kind, argv_prefix, label)` using SANCTUARY_SHELL, Git Bash / bash, or PowerShell fallback."""
    override = os.environ.get("SANCTUARY_SHELL", "").strip()
    if override and os.path.isfile(override):
        name = os.path.basename(override).lower()
        if "pwsh" in name or "powershell" in name:
            return "powershell", [override, "-NoProfile", "-NonInteractive", "-Command"], f"PowerShell ({override})"
        kind = "sh" if name in ("sh", "sh.exe", "dash", "dash.exe") else "bash"
        return kind, [override, "-c"], f"{kind} ({override})"

    global _CACHED_SHELL
    with _SHELL_PROBE_LOCK:
        if _CACHED_SHELL is not None:
            return _CACHED_SHELL

        if os.name != "nt":
            for cand in (shutil.which("bash"), "/bin/bash", "/usr/bin/bash"):
                if cand and os.path.isfile(cand):
                    _CACHED_SHELL = ("bash", [cand, "-c"], "bash")
                    return _CACHED_SHELL
            _CACHED_SHELL = ("sh", ["/bin/sh", "-c"], "sh")
            return _CACHED_SHELL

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
            if os.path.isfile(cand) and _probe_bash_executable(cand):
                _CACHED_SHELL = ("bash", [cand, "-c"], "bash (Git Bash)")
                return _CACHED_SHELL

        _CACHED_SHELL = (
            "powershell",
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"],
            "Windows PowerShell 5.1",
        )
        return _CACHED_SHELL


def workspace_python(root: str | os.PathLike[str]) -> str:
    """Return forward-slash workspace `.venv` Python path when available."""
    root_s = os.fspath(root) if root else ""
    if root_s and os.path.isfile(os.path.join(root_s, ".venv", "Scripts", "python.exe")):
        return ".venv/Scripts/python.exe"
    if root_s and os.path.isfile(os.path.join(root_s, ".venv", "bin", "python")):
        return ".venv/bin/python"
    return "python3" if shutil.which("python3") else "python"


# ---------------------------------------------------------------------------
# Core local file / patch / shell / search executors
# ---------------------------------------------------------------------------


def read_file(
    path: str | os.PathLike[str],
    *,
    workdir: str | os.PathLike[str] = ".",
    start_line: int = 1,
    end_line: int | None = None,
    scratch_dir: str | os.PathLike[str] | None = None,
    extra_read_roots: Sequence[str | os.PathLike[str]] = (),
) -> str:
    """Read UTF-8 text line ranges or directory listings inside allowed sandbox roots."""
    target = resolve_sandbox_path(
        path,
        workdir,
        for_write=False,
        scratch_dir=scratch_dir,
        extra_read_roots=extra_read_roots,
    )
    if not target.exists():
        raise FileNotFoundError(f"Path does not exist: {target}")
    if target.is_dir():
        items = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        lines = [f"[dir] {p.name}/" if p.is_dir() else f"[file] {p.name}" for p in items[:200]]
        if len(items) > 200:
            lines.append(f"... ({len(items) - 200} more entries)")
        return f"Directory listing for {target}:\n" + ("\n".join(lines) or "(empty directory)")

    with open(target, "rb") as bf:
        sample = bf.read(8192)
    if b"\x00" in sample:
        raise ValueError(f"Refusing to read binary file '{target}' as text")

    text = target.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    all_lines = text.split("\n")
    if len(all_lines) > 1 and all_lines[-1] == "":
        all_lines.pop()
    total = len(all_lines)
    if total == 0:
        return f"0 lines in {target} (empty file)"

    start = max(1, int(start_line or 1))
    if end_line is None:
        end = min(total, start + _MAX_READ_LINES - 1)
    else:
        end = min(total, max(start, int(end_line)))
    if start > total:
        return f"Requested start_line={start} exceeds file length ({total} lines) in {target}."

    numbered = [f"{ln}: {all_lines[ln - 1]}" for ln in range(start, end + 1)]
    header = f"Showing lines {start}-{end} of {total} in {target}:"
    footer = (
        f"\n[Truncated at line {end}; pass start_line={end + 1} to continue]"
        if (end < total and end_line is None)
        else ""
    )
    return header + "\n" + "\n".join(numbered) + footer


def write_file(
    path: str | os.PathLike[str],
    content: str,
    *,
    workdir: str | os.PathLike[str] = ".",
    append: bool = False,
    scratch_dir: str | os.PathLike[str] | None = None,
) -> str:
    """Write or append UTF-8 text atomically strictly inside `workdir` or `SCRATCH_DIR`."""
    target = resolve_sandbox_path(
        path,
        workdir,
        for_write=True,
        scratch_dir=scratch_dir,
    )
    if target.exists() and target.is_dir():
        raise IsADirectoryError(f"Cannot overwrite directory '{target}' as a file")
    if not isinstance(content, str):
        raise TypeError(f"content must be str, got {type(content).__name__}")
    if not append and target.exists() and target.is_file():
        scratch_base = Path(scratch_dir).resolve() if scratch_dir else (Path(workdir).resolve() / ".sebile_scratch").resolve()
        is_scratch = target == scratch_base or scratch_base in target.parents
        if not is_scratch:
            existing_lines = len(target.read_text(encoding="utf-8", errors="replace").splitlines())
            if existing_lines > 100:
                raise ValueError(
                    f"Refusing to overwrite existing {existing_lines}-line file '{target.name}' with write_file. "
                    "Use apply_patch for surgical edits on files over 100 lines."
                )

    target.parent.mkdir(parents=True, exist_ok=True)
    if append:
        existing = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
        final_text = existing + content
    else:
        final_text = content

    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(final_text, encoding="utf-8")
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    line_count = len(content.splitlines()) if content else 0
    verb = "Appended" if append else "Wrote"
    return f"{verb} {len(content.encode('utf-8'))} bytes ({line_count} lines) to {target}."


def _split_lines_keep_eof_flag(text: str) -> tuple[list[str], bool]:
    norm = text.replace("\r\n", "\n")
    has_trailing_nl = norm.endswith("\n")
    lines = norm.split("\n")
    if has_trailing_nl and lines and lines[-1] == "":
        lines.pop()
    return lines, has_trailing_nl


def _parse_hunk_header(header: str) -> int:
    """Extract 1-based old_start line from `@@ -L[,C] +L[,C] @@ ...`, defaulting to 1."""
    inner = header[2:].strip()
    end_at = inner.find("@@")
    if end_at != -1:
        inner = inner[:end_at].strip()
    for part in inner.split():
        if part.startswith("-"):
            num_str = part[1:].split(",", 1)[0]
            if num_str.isdigit():
                return max(1, int(num_str))
    return 1


def _apply_line_hunks(
    orig_lines: list[str],
    orig_trailing_nl: bool,
    hunks: Sequence[dict[str, Any]],
    display_path: str,
) -> tuple[str, bool]:
    lines = list(orig_lines)
    delta = 0
    trailing_nl = orig_trailing_nl if lines else True

    for h_idx, hunk in enumerate(hunks, 1):
        old_seq: list[str] = hunk["old"]
        new_seq: list[str] = hunk["new"]
        if hunk.get("trailing_nl") is not None:
            trailing_nl = bool(hunk["trailing_nl"])

        if not old_seq:
            insert_at = min(len(lines), max(0, hunk["old_start"] - 1 + delta))
            lines[insert_at:insert_at] = new_seq
            delta += len(new_seq)
            continue

        hint = min(max(0, hunk["old_start"] - 1 + delta), len(lines))
        width = len(old_seq)
        match_at: int | None = None

        candidates = list(range(hint, max(-1, len(lines) - width + 1))) + list(
            range(min(hint - 1, len(lines) - width), -1, -1)
        )
        for pos in candidates:
            if pos >= 0 and lines[pos : pos + width] == old_seq:
                match_at = pos
                break

        if match_at is None:
            preview = old_seq[0][:100] if old_seq else ""
            raise ValueError(
                f"Patch hunk #{h_idx} failed to match in {display_path} near line {hunk['old_start']} (expected: {preview!r})"
            )

        lines[match_at : match_at + width] = new_seq
        delta += len(new_seq) - width

    body = "\n".join(lines)
    if lines and trailing_nl:
        body += "\n"
    return body, bool(lines or trailing_nl)


def _clean_diff_path(raw: str) -> str:
    cleaned = raw.split("\t", 1)[0].strip()
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (
        cleaned.startswith("'") and cleaned.endswith("'")
    ):
        cleaned = cleaned[1:-1]
    if cleaned.startswith("a/") or cleaned.startswith("b/"):
        return cleaned[2:]
    return cleaned


def _parse_hunk_lines(raw_lines: list[str], idx: int, old_start: int) -> tuple[dict[str, Any], int]:
    old_seq: list[str] = []
    new_seq: list[str] = []
    trailing_nl: bool | None = None
    last_marker = ""
    total = len(raw_lines)

    while idx < total:
        ln = raw_lines[idx]
        if (
            ln.startswith("@@")
            or ln.startswith("diff --git ")
            or ln.startswith("--- ")
            or ln.startswith("*** ")
        ):
            break
        if ln == "\\ No newline at end of file":
            if last_marker in (" ", "+"):
                trailing_nl = False
            idx += 1
            continue
        if ln.startswith("-"):
            old_seq.append(ln[1:])
            last_marker = "-"
        elif ln.startswith("+"):
            new_seq.append(ln[1:])
            last_marker = "+"
            trailing_nl = True
        elif ln.startswith(" "):
            old_seq.append(ln[1:])
            new_seq.append(ln[1:])
            last_marker = " "
        elif ln == "":
            old_seq.append("")
            new_seq.append("")
            last_marker = " "
        else:
            break
        idx += 1

    return {"old_start": old_start, "old": old_seq, "new": new_seq, "trailing_nl": trailing_nl}, idx


def _parse_patch_operations(patch_text: str, default_path: str | None) -> list[dict[str, Any]]:
    norm = str(patch_text or "").replace("\r\n", "\n")
    raw_lines = norm.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    if not raw_lines:
        raise ValueError("patch cannot be empty")

    ops: list[dict[str, Any]] = []
    i = 0
    n = len(raw_lines)

    if any(line.startswith("*** Begin Patch") for line in raw_lines):
        while i < n and not raw_lines[i].startswith("*** Begin Patch"):
            i += 1
        i += 1
        while i < n:
            line = raw_lines[i]
            if line.startswith("*** End Patch"):
                break
            if line.startswith("*** Add File:"):
                rel = line[len("*** Add File:") :].strip()
                i += 1
                added: list[str] = []
                while i < n and not raw_lines[i].startswith("*** "):
                    if raw_lines[i].startswith("+"):
                        added.append(raw_lines[i][1:])
                    else:
                        added.append(raw_lines[i])
                    i += 1
                content = ("\n".join(added) + "\n") if added else ""
                ops.append({"action": "add", "path": rel, "content": content})
                continue
            if line.startswith("*** Delete File:"):
                rel = line[len("*** Delete File:") :].strip()
                ops.append({"action": "delete", "path": rel})
                i += 1
                continue
            if line.startswith("*** Update File:"):
                rel = line[len("*** Update File:") :].strip()
                move_to: str | None = None
                i += 1
                if i < n and raw_lines[i].startswith("*** Move to:"):
                    move_to = raw_lines[i][len("*** Move to:") :].strip()
                    i += 1
                hunks: list[dict[str, Any]] = []
                while i < n and not raw_lines[i].startswith("*** "):
                    if raw_lines[i].startswith("@@"):
                        old_start = _parse_hunk_header(raw_lines[i])
                        i += 1
                        hunk, i = _parse_hunk_lines(raw_lines, i, old_start)
                        hunks.append(hunk)
                    else:
                        i += 1
                ops.append({"action": "update", "path": rel, "move_to": move_to, "hunks": hunks})
                continue
            i += 1
        if not ops:
            raise ValueError("No file operations found inside '*** Begin Patch' block")
        return ops

    while i < n:
        line = raw_lines[i]
        if line.startswith("diff --git ") or line.startswith("index ") or line.startswith("new file") or line.startswith("deleted file"):
            i += 1
            continue
        if line.startswith("--- "):
            old_raw = line[4:]
            i += 1
            if i >= n or not raw_lines[i].startswith("+++ "):
                raise ValueError("Malformed unified diff: missing '+++' header after '---'")
            new_raw = raw_lines[i][4:]
            i += 1
            hunks = []
            while i < n and raw_lines[i].startswith("@@"):
                old_start = _parse_hunk_header(raw_lines[i])
                i += 1
                hunk, i = _parse_hunk_lines(raw_lines, i, old_start)
                hunks.append(hunk)
            old_clean = _clean_diff_path(old_raw)
            new_clean = _clean_diff_path(new_raw)
            if old_clean == "/dev/null":
                added_lines = [ln for h in hunks for ln in h["new"]]
                trailing_nl = hunks[-1]["trailing_nl"] if hunks else True
                content = "\n".join(added_lines) + ("\n" if added_lines and trailing_nl is not False else "")
                ops.append({"action": "add", "path": new_clean, "content": content})
            elif new_clean == "/dev/null":
                ops.append({"action": "delete", "path": old_clean})
            else:
                target_path = new_clean if new_clean else old_clean
                move_to = target_path if (old_clean and target_path and old_clean != target_path) else None
                ops.append({"action": "update", "path": old_clean or target_path, "move_to": move_to, "hunks": hunks})
            continue
        if line.startswith("@@"):
            if not default_path:
                raise ValueError("Headerless @@ diff requires explicit `path` argument")
            hunks = []
            while i < n and raw_lines[i].startswith("@@"):
                old_start = _parse_hunk_header(raw_lines[i])
                i += 1
                hunk, i = _parse_hunk_lines(raw_lines, i, old_start)
                hunks.append(hunk)
            ops.append({"action": "update", "path": default_path, "move_to": None, "hunks": hunks})
            continue
        i += 1

    if not ops:
        raise ValueError("Could not parse unified diff or '*** Begin Patch' block")
    return ops


def apply_patch(
    patch: str,
    *,
    workdir: str | os.PathLike[str] = ".",
    path: str | os.PathLike[str] | None = None,
    scratch_dir: str | os.PathLike[str] | None = None,
) -> str:
    """Apply a unified diff or `*** Begin Patch` block atomically inside `(workdir, SCRATCH_DIR)`."""
    ops = _parse_patch_operations(patch, os.fspath(path) if path is not None else None)
    staged_writes: list[tuple[Path, str]] = []
    staged_deletes: list[Path] = []
    summaries: list[str] = []

    for op in ops:
        action = op["action"]
        src_path = resolve_sandbox_path(op["path"], workdir, for_write=True, scratch_dir=scratch_dir)
        if action == "add":
            staged_writes.append((src_path, op["content"]))
            summaries.append(f"added {src_path}")
        elif action == "delete":
            if not src_path.is_file():
                raise FileNotFoundError(f"Cannot delete missing file: {src_path}")
            staged_deletes.append(src_path)
            summaries.append(f"deleted {src_path}")
        elif action == "update":
            if not src_path.is_file():
                raise FileNotFoundError(f"Cannot patch missing file: {src_path}")
            raw_text = src_path.read_text(encoding="utf-8", errors="replace")
            orig_lines, orig_trailing_nl = _split_lines_keep_eof_flag(raw_text)
            new_text, _ = _apply_line_hunks(orig_lines, orig_trailing_nl, op["hunks"], str(src_path))
            dest_path = (
                resolve_sandbox_path(op["move_to"], workdir, for_write=True, scratch_dir=scratch_dir)
                if op.get("move_to")
                else src_path
            )
            staged_writes.append((dest_path, new_text))
            if dest_path != src_path:
                staged_deletes.append(src_path)
                summaries.append(f"moved {src_path} -> {dest_path}")
            else:
                summaries.append(f"updated {dest_path} ({len(op['hunks'])} hunk(s))")

    for target_path, content in staged_writes:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(content, encoding="utf-8")
            os.replace(tmp_path, target_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    for del_path in staged_deletes:
        if del_path.exists():
            del_path.unlink()

    return "Applied patch cleanly:\n" + "\n".join(f"- {s}" for s in summaries)


def _run_cancellable_process(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str],
    timeout: float,
    env: Mapping[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    register_process: Callable[[subprocess.Popen[Any]], None] | None = None,
    unregister_process: Callable[[subprocess.Popen[Any]], None] | None = None,
    merge_stderr: bool = True,
) -> tuple[int, str, str, bool, bool]:
    """Spawn a process group and wait with instant cancellation (`cancel_event`) and timeout tree kill."""
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(stream: Any, bucket: list[bytes]) -> None:
        if stream is None:
            return
        try:
            while True:
                buf = stream.read(16384)
                if not buf:
                    break
                bucket.append(buf)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    proc = subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(env) if env is not None else None,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        **lifecycle.group_popen_kwargs(),
    )
    if callable(register_process):
        try:
            register_process(proc)
        except Exception:
            pass
    out_reader = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    out_reader.start()
    err_reader: threading.Thread | None = None
    if not merge_stderr:
        err_reader = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        err_reader.start()

    deadline = time.monotonic() + max(0.1, float(timeout))
    timed_out = False
    cancelled = False
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                lifecycle.kill_process_tree(proc, grace=0.15)
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                timed_out = True
                lifecycle.kill_process_tree(proc, grace=0.3)
                break
            wait_step = min(0.03, rem)
            if cancel_event is not None:
                if cancel_event.wait(wait_step):
                    cancelled = True
                    lifecycle.kill_process_tree(proc, grace=0.15)
                    break
            else:
                time.sleep(wait_step)
        try:
            proc.wait(timeout=1.5)
        except Exception:
            pass
    finally:
        if callable(unregister_process):
            try:
                unregister_process(proc)
            except Exception:
                pass
        if proc.poll() is None:
            lifecycle.kill_process_tree(proc, grace=0.15)
        out_reader.join(timeout=1.5)
        if err_reader is not None:
            err_reader.join(timeout=1.5)

    stdout_text = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(err_chunks).decode("utf-8", errors="replace")
    rc = -1 if (timed_out or cancelled) else int(proc.returncode or 0)
    return rc, stdout_text, stderr_text, timed_out, cancelled


def _extract_failure_code_slices(raw_output: str, workdir: str | os.PathLike[str], radius: int = 15, max_frames: int = 2) -> str:
    """Parse Python/pytest traceback frames inside `workdir` and return numbered source slices."""
    import re
    root = Path(workdir).resolve()
    candidates: list[tuple[Path, int]] = []
    seen: set[tuple[Path, int]] = set()

    for m in re.finditer(r'File "([^"]+)", line (\d+)', raw_output):
        candidates.append((Path(m.group(1)), int(m.group(2))))
    for m in re.finditer(r'(?m)^([A-Za-z0-9_./\\-]+\.py):(\d+): in ', raw_output):
        candidates.append((Path(m.group(1)), int(m.group(2))))

    blocks: list[str] = []
    # Prefer innermost workspace frames first
    for raw_p, line_no in reversed(candidates):
        if line_no <= 0:
            continue
        p = raw_p if raw_p.is_absolute() else (root / raw_p)
        try:
            rp = p.resolve()
        except Exception:
            continue
        if rp != root and root not in rp.parents:
            continue
        if not rp.is_file():
            continue
        key = (rp, line_no)
        if key in seen:
            continue
        seen.add(key)
        try:
            lines = rp.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue
        if not lines:
            continue
        start = max(1, line_no - radius)
        end = min(len(lines), line_no + radius)
        rel = rp.relative_to(root)
        snippet = [f"[Auto-injected source around failure: {rel}:{line_no}]"]
        for idx in range(start, end + 1):
            marker = ">>>" if idx == line_no else "   "
            snippet.append(f"{marker} {idx}: {lines[idx - 1]}")
        blocks.append("\n".join(snippet))
        if len(blocks) >= max_frames:
            break

    return "\n\n".join(blocks)

def run_command(
    command: str,
    *,
    workdir: str | os.PathLike[str] = ".",
    cwd: str | os.PathLike[str] | None = None,
    timeout: float = 60.0,
    scratch_dir: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    register_process: Callable[[subprocess.Popen[Any]], None] | None = None,
    unregister_process: Callable[[subprocess.Popen[Any]], None] | None = None,
) -> str:
    """Execute one shell command non-interactively with timeout, process-tree cleanup, and output compaction."""
    clean_cmd = str(command or "").strip()
    if not clean_cmd:
        raise ValueError("command is required")

    target_cwd = resolve_sandbox_path(
        cwd if cwd is not None else workdir,
        workdir,
        for_write=True,
        scratch_dir=scratch_dir,
    )
    if not target_cwd.is_dir():
        raise NotADirectoryError(f"Working directory does not exist: {target_cwd}")

    workdir_root = Path(workdir).expanduser().resolve()
    scratch_root = _resolve_scratch_dir(scratch_dir).expanduser().resolve()
    scratch_root.mkdir(parents=True, exist_ok=True)

    eff_timeout = max(1.0, min(300.0, float(timeout or 60.0)))
    shell_kind, shell_argv, _ = resolve_shell()
    if shell_kind in ("bash", "sh") and os.name == "nt":
        # Avoid Windows backslash mangling inside POSIX bash commands when invoking python
        py_rel = workspace_python(workdir_root)
        if clean_cmd.startswith(".venv\\Scripts\\python.exe"):
            clean_cmd = py_rel + clean_cmd[len(".venv\\Scripts\\python.exe") :]

    proc_env = os.environ.copy()
    if env:
        proc_env.update({str(k): str(v) for k, v in env.items()})
    proc_env["TMP"] = str(scratch_root)
    proc_env["TEMP"] = str(scratch_root)
    proc_env["TMPDIR"] = str(scratch_root)

    venv_root = workdir_root / ".venv"
    if venv_root.is_dir():
        proc_env["VIRTUAL_ENV"] = str(venv_root)
    extra_bins = [
        str(venv_root / "Scripts"),
        str(venv_root / "bin"),
        str(Path(sys.executable).parent),
        str(Path.home() / ".cargo" / "bin"),
        str(_shell_paths.OASIS_DIR / "engine" / "target" / "release"),
        str(_shell_paths.OASIS_DIR / "engine" / "target" / "debug"),
    ]
    existing_bins = [b for b in extra_bins if os.path.isdir(b)]
    if existing_bins:
        cur_path = proc_env.get("PATH") or proc_env.get("Path") or ""
        proc_env["PATH"] = os.pathsep.join([*existing_bins, cur_path]) if cur_path else os.pathsep.join(existing_bins)
    if _shell_paths.PACKAGES_DIR.is_dir():
        cur_pp = proc_env.get("PYTHONPATH") or ""
        pp_items = [str(_shell_paths.PACKAGES_DIR), *(p for p in cur_pp.split(os.pathsep) if p)]
        proc_env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(pp_items))

    exit_code, raw_text, _, timed_out, cancelled = _run_cancellable_process(
        [*shell_argv, clean_cmd],
        cwd=target_cwd,
        timeout=eff_timeout,
        env=proc_env,
        cancel_event=cancel_event,
        register_process=register_process,
        unregister_process=unregister_process,
        merge_stderr=True,
    )
    compacted, _, _ = compress_terminal_output(raw_text)

    if len(compacted) > _MAX_CMD_OUTPUT_CHARS:
        log_file = scratch_root / f"cmd_{uuid.uuid4().hex[:8]}.log"
        log_file.write_text(raw_text, encoding="utf-8")
        half = (_MAX_CMD_OUTPUT_CHARS // 2) - 120
        compacted = (
            compacted[:half].rstrip()
            + f"\n\n... [truncated {len(compacted)} chars; full output saved to {log_file}] ...\n\n"
            + compacted[-half:].lstrip()
        )

    if cancelled:
        prefix = f"[cancelled | exit={exit_code}]"
    elif timed_out:
        prefix = f"[timeout after {int(eff_timeout)}s | exit={exit_code}]"
    else:
        prefix = f"[exit={exit_code}]"
    body = compacted.strip() or "(no output)"
    if exit_code != 0 and not cancelled:
        slices = _extract_failure_code_slices(raw_text, target_cwd)
        if slices:
            body = f"{body}\n\n{slices}"
    return f"{prefix}\n{body}"


def search_code(
    pattern: str,
    *,
    workdir: str | os.PathLike[str] = ".",
    path: str | os.PathLike[str] | None = None,
    include: str | None = None,
    literal: bool = True,
    max_results: int = 50,
    context_lines: int = 8,
    scratch_dir: str | os.PathLike[str] | None = None,
    extra_read_roots: Sequence[str | os.PathLike[str]] = (),
    timeout_s: float = 15.0,
) -> str:
    """Search source files inside sandbox roots and return merged numbered context blocks."""
    clean_pat = str(pattern or "").strip()
    if not clean_pat:
        raise ValueError("pattern is required")

    target = resolve_sandbox_path(
        path if path is not None else workdir,
        workdir,
        for_write=False,
        scratch_dir=scratch_dir,
        extra_read_roots=extra_read_roots,
    )
    if not target.exists():
        raise FileNotFoundError(f"Search path does not exist: {target}")

    limit = max(1, min(200, int(max_results or 50)))
    ctx_radius = max(0, min(20, int(context_lines if context_lines is not None else 8)))
    workdir_root = Path(workdir).expanduser().resolve()
    pat_low = clean_pat.lower()
    hits: list[str] = []
    match_count = 0
    block_budget = 8
    deadline = (time.monotonic() + float(timeout_s)) if timeout_s and float(timeout_s) > 0 else None
    timed_out = False

    def _scan_file(fpath: Path, rel_label: str) -> None:
        nonlocal timed_out, match_count, block_budget
        if match_count >= limit:
            return
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            return
        try:
            st = fpath.stat()
            if st.st_size > _MAX_SEARCH_FILE_BYTES:
                return
            with open(fpath, "rb") as bf:
                sample = bf.read(4096)
            if b"\x00" in sample:
                return
            lines = fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return

        file_matches: list[int] = []
        for lineno, line_text in enumerate(lines, 1):
            low = line_text.lower()
            matched = (pat_low in low) if literal else (pat_low in low or fnmatch.fnmatchcase(low, f"*{pat_low}*"))
            if matched:
                file_matches.append(lineno)
                match_count += 1
                if match_count >= limit:
                    break
        if not file_matches:
            return

        if ctx_radius == 0 or block_budget <= 0:
            for ln in file_matches:
                hits.append(f"{rel_label}:{ln}: {lines[ln - 1].strip()[:200]}")
            return

        windows: list[tuple[int, int, set[int]]] = []
        for ln in file_matches:
            w_start = max(1, ln - ctx_radius)
            w_end = min(len(lines), ln + ctx_radius)
            if windows and w_start <= windows[-1][1] + 1:
                prev_s, prev_e, prev_m = windows[-1]
                prev_m.add(ln)
                windows[-1] = (prev_s, max(prev_e, w_end), prev_m)
            else:
                windows.append((w_start, w_end, {ln}))

        for w_start, w_end, m_set in windows:
            if block_budget > 0:
                block_budget -= 1
                block_lines = [f"--- {rel_label}:{w_start}-{w_end} ---"]
                for idx in range(w_start, w_end + 1):
                    prefix = ">>>" if idx in m_set else "   "
                    block_lines.append(f"{prefix} {idx}: {lines[idx - 1][:200]}")
                hits.append("\n".join(block_lines))
            else:
                for ln in sorted(m_set):
                    hits.append(f"{rel_label}:{ln}: {lines[ln - 1].strip()[:200]}")

    if target.is_file():
        rel = (
            target.relative_to(workdir_root).as_posix()
            if target.is_relative_to(workdir_root)
            else str(target)
        )
        _scan_file(target, rel)
    else:
        for root_str, dirs, files in os.walk(target):
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                break
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_SEARCH_DIRS and (not d.startswith(".") or d in (".agents", ".github")))
            root_path = Path(root_str)
            for fname in sorted(files):
                fpath = root_path / fname
                rel = (
                    fpath.relative_to(workdir_root).as_posix()
                    if fpath.is_relative_to(workdir_root)
                    else fpath.relative_to(target).as_posix()
                )
                if include and not (fnmatch.fnmatch(fname, include) or fnmatch.fnmatch(rel, include)):
                    continue
                _scan_file(fpath, rel)
                if timed_out or match_count >= limit:
                    break
            if timed_out or match_count >= limit:
                break

    if not hits:
        if timed_out:
            return f"Search timed out after {float(timeout_s):g}s before finding matches for {clean_pat!r} in {target}."
        return f"No matches for {clean_pat!r} in {target}."
    notes: list[str] = []
    if match_count >= limit:
        notes.append(f"[Showing first {limit} match(es)]")
    if timed_out:
        notes.append(f"[Search timed out after {float(timeout_s):g}s; partial results shown]")
    suffix = ("\n" + "\n".join(notes)) if notes else ""
    return f"Found {match_count} match(es) for {clean_pat!r} in {target}:\n" + "\n".join(hits) + suffix


# ---------------------------------------------------------------------------
# Preserved Sanctuary non-coding helpers (`http_probe` & `update_plan_step`)
# ---------------------------------------------------------------------------


def http_probe(url: str, method: str = "GET", headers: dict[str, str] | None = None) -> str:
    """Send one unauthenticated GET/HEAD/OPTIONS request and report status, headers, and body."""
    clean_url = str(url or "").strip()
    parsed = urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "Error: http_probe requires an http:// or https:// URL."

    clean_method = str(method or "GET").strip().upper()
    if clean_method not in ("GET", "HEAD", "OPTIONS"):
        return "Error: http_probe only supports GET, HEAD, or OPTIONS."

    safe_headers: dict[str, str] = {"User-Agent": "LM-Sanctuary/1.0"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            key_s = str(k or "").strip()
            if not key_s:
                continue
            if key_s.lower() in _BLOCKED_PROBE_HEADERS:
                return f"Error: http_probe never sends credentials or {key_s} headers."
            safe_headers[key_s] = str(v or "")

    try:
        resp = requests.request(clean_method, clean_url, headers=safe_headers, timeout=10.0)
    except Exception as exc:
        return f"Error: http_probe failed ({type(exc).__name__}: {exc})."

    hdr_lines = [
        f"{k}: {v}"
        for k, v in resp.headers.items()
        if k.lower() in ("content-type", "allow", "www-authenticate", "access-control-allow-origin", "location", "server")
    ]
    body = ""
    if clean_method != "HEAD" and resp.content:
        body = (resp.text or "").strip()[:3000]
    parts = [f"[HTTP {resp.status_code} {resp.reason or ''}] {clean_method} {clean_url}".strip()]
    if hdr_lines:
        parts.append("\n".join(hdr_lines))
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def update_plan_step(step: int, status: str, note: str = "") -> str:
    """Update the status of a numbered step in the active session's persisted implementation plan."""
    import sanctuary.tools.tools as tools_mod
    from sebile.artifacts import update_step_status

    runner = tools_mod.current_runner.get()
    sess_id = tools_mod.current_session_id.get()
    if runner is None:
        return "Error: No active session runner for update_plan_step."
    try:
        step_int = int(step)
    except (TypeError, ValueError):
        return "Error: step must be an integer."

    lock_ctx = runner._lock if hasattr(runner, "_lock") else nullcontext()
    active_intent = ""
    with lock_ctx:
        meta = runner._get_memory_meta(sess_id)
        res = update_step_status(meta, step_int, str(status or ""), str(note or ""))
        if not res.startswith("Error:"):
            active_intent = str(((meta.get("coding_state") or {}).get("intent")) or "").strip()
            if hasattr(runner, "_save_session_to_disk"):
                runner._save_session_to_disk(sess_id)
    if not res.startswith("Error:") and sess_id:
        try:
            with tools_mod.session_tool_calls_lock:
                st = tools_mod.session_harness_states.setdefault(sess_id, {})
                if active_intent:
                    st["intent"] = active_intent[:120]
        except Exception:
            pass
    return res


# ---------------------------------------------------------------------------
# ToolRegistry & Domain Extension Hooks (Sanctuary, Browser Gecko IPC, Oasis)
# ---------------------------------------------------------------------------

_TOOL_LOCK = threading.RLock()
_TOOLS: dict[str, ToolSpec] = {}
_ALIASES: dict[str, str] = {}
_EXTENSION_HOOKS: dict[str, Callable[[], Sequence[ToolSpec] | None]] = {}
_LOADED_HOOKS: set[str] = set()
_CORE_REGISTERED = False


def register_tool(spec: ToolSpec, *, replace: bool = True) -> None:
    """Register a clean-room ToolSpec and its aliases into the active registry."""
    if not isinstance(spec, ToolSpec):
        raise TypeError(f"Expected ToolSpec, got {type(spec).__name__}")
    with _TOOL_LOCK:
        if not replace and spec.name in _TOOLS:
            return
        _TOOLS[spec.name] = spec
        _ALIASES[spec.name] = spec.name
        for alias in spec.aliases:
            clean_alias = str(alias or "").strip()
            if clean_alias:
                _ALIASES[clean_alias] = spec.name


def unregister_tool(name: str) -> bool:
    """Remove a registered tool and any aliases pointing to it."""
    key = str(name or "").strip()
    if not key:
        return False
    with _TOOL_LOCK:
        canonical = _ALIASES.get(key, key)
        existed = canonical in _TOOLS
        _TOOLS.pop(canonical, None)
        for alias_key in [k for k, v in _ALIASES.items() if v == canonical]:
            _ALIASES.pop(alias_key, None)
        return existed


def register_extension_hook(
    domain: str,
    hook: Callable[[], Sequence[ToolSpec] | None],
    *,
    eager: bool = False,
) -> None:
    """Register a lazy or eager domain extension callback returning ToolSpecs."""
    clean_domain = str(domain or "").strip()
    if not clean_domain:
        raise ValueError("Extension domain name must be non-empty")
    if not callable(hook):
        raise TypeError("Extension hook must be callable")
    with _TOOL_LOCK:
        _EXTENSION_HOOKS[clean_domain] = hook
        _LOADED_HOOKS.discard(clean_domain)
    if eager:
        ensure_extensions_loaded((clean_domain,))


def _ensure_core_tools_registered() -> None:
    global _CORE_REGISTERED
    with _TOOL_LOCK:
        if _CORE_REGISTERED:
            return
        for spec in _build_core_tool_specs():
            register_tool(spec)
        _CORE_REGISTERED = True


def ensure_extensions_loaded(domains: Sequence[str] | None = None) -> None:
    """Invoke pending extension hooks once so registered domain tools are discoverable."""
    _ensure_core_tools_registered()
    with _TOOL_LOCK:
        targets = (
            [str(d).strip() for d in domains if str(d).strip() in _EXTENSION_HOOKS]
            if domains is not None
            else list(_EXTENSION_HOOKS.keys())
        )
    for dom in targets:
        with _TOOL_LOCK:
            if dom in _LOADED_HOOKS:
                continue
            hook = _EXTENSION_HOOKS.get(dom)
            _LOADED_HOOKS.add(dom)
        if hook is None:
            continue
        specs = hook() or ()
        for spec in specs:
            if isinstance(spec, ToolSpec):
                register_tool(spec)


def get_tool_spec(name: str) -> ToolSpec | None:
    """Look up a registered ToolSpec by canonical name or alias."""
    ensure_extensions_loaded()
    key = str(name or "").strip()
    if not key:
        return None
    with _TOOL_LOCK:
        canonical = _ALIASES.get(key, key)
        return _TOOLS.get(canonical)


def list_registered_tools(*, domain: str | None = None) -> list[ToolSpec]:
    """List registered ToolSpecs, optionally filtered by domain."""
    ensure_extensions_loaded()
    with _TOOL_LOCK:
        specs = list(_TOOLS.values())
    if domain:
        clean_dom = str(domain).strip()
        specs = [s for s in specs if s.domain == clean_dom]
    return specs


def _filter_gated_tool_names(
    names: list[str],
    *,
    coding_gated: bool = False,
    coding_active: bool = False,
) -> list[str]:
    if not coding_gated:
        return names
    if coding_active:
        return [n for n in names if n != "start_coding"]
    return [n for n in names if n not in CODING_GATED_TOOL_NAMES]


def resolve_allowed_tool_names(
    allowed_tools: Sequence[str] | None = None,
    *,
    read_only: bool = False,
    coding_gated: bool = False,
    coding_active: bool = False,
) -> list[str]:
    """Expand alias groups (`file_editor`, `grep`, `glob`, `terminal`, etc.) into canonical tool names."""
    ensure_extensions_loaded()
    with _TOOL_LOCK:
        if allowed_tools is None or any(str(n or "").strip() == "*" for n in allowed_tools):
            specs = list(_TOOLS.values())
            base = [s.name for s in specs if not (read_only and s.is_mutating)]
            return _filter_gated_tool_names(base, coding_gated=coding_gated, coding_active=coding_active)

        resolved: list[str] = []
        seen: set[str] = set()
        for raw_name in allowed_tools:
            clean = str(raw_name or "").strip()
            if not clean:
                continue
            group = _TOOL_GROUP_ALIASES.get(clean)
            candidates = group if group is not None else (_ALIASES.get(clean, clean),)
            for cname in candidates:
                spec = _TOOLS.get(cname)
                if spec is None:
                    continue
                if read_only and spec.is_mutating:
                    continue
                if spec.name not in seen:
                    seen.add(spec.name)
                    resolved.append(spec.name)
        return _filter_gated_tool_names(resolved, coding_gated=coding_gated, coding_active=coding_active)


def get_tool_schemas(
    allowed_tools: Sequence[str] | None = None,
    *,
    read_only: bool = False,
    coding_gated: bool = False,
    coding_active: bool = False,
) -> list[dict[str, Any]]:
    """Return OpenAI-compatible JSON schemas for `allowed_tools` (or all registered tools if None)."""
    names = resolve_allowed_tool_names(
        allowed_tools,
        read_only=read_only,
        coding_gated=coding_gated,
        coding_active=coding_active,
    )
    with _TOOL_LOCK:
        return [_TOOLS[n].to_openai_schema() for n in names if n in _TOOLS]


def execute_tool(
    name: str,
    arguments: Mapping[str, Any] | str | None,
    ctx: ToolContext,
    *,
    allowed_tools: Sequence[str] | None = None,
    catch_errors: bool = True,
) -> str:
    """Validate permissions + arguments and run a clean-room tool executor inside `ctx`."""
    if not isinstance(ctx, ToolContext):
        raise TypeError(f"ctx must be ToolContext, got {type(ctx).__name__}")
    spec = get_tool_spec(name)
    if spec is None:
        msg = f"Error: Unknown tool '{name}'."
        if not catch_errors:
            raise KeyError(msg)
        return msg

    if allowed_tools is not None:
        permitted = set(resolve_allowed_tool_names(allowed_tools, read_only=ctx.read_only))
        if spec.name not in permitted:
            msg = f"Error: Tool '{spec.name}' is not enabled for Program '{ctx.program_id}'."
            if not catch_errors:
                raise PermissionError(msg)
            return msg

    if ctx.coding_gated and not ctx.coding_active and spec.name in CODING_GATED_TOOL_NAMES:
        msg = (
            f"Error: Tool '{spec.name}' is locked outside an active coding session. "
            "Call 'start_coding' first to unlock workspace coding tools."
        )
        if not catch_errors:
            raise PermissionError(msg)
        return msg

    if ctx.read_only and spec.is_mutating:
        msg = f"Error: Tool '{spec.name}' is disabled in read-only mode."
        if not catch_errors:
            raise SandboxViolationError(msg)
        return msg

    if arguments is None:
        parsed_args: dict[str, Any] = {}
    elif isinstance(arguments, str):
        raw_str = arguments.strip()
        if not raw_str:
            parsed_args = {}
        else:
            try:
                loaded = json.loads(raw_str)
            except json.JSONDecodeError as exc:
                if not catch_errors:
                    raise
                return f"Error: Invalid JSON arguments for '{spec.name}': {exc}"
            if not isinstance(loaded, Mapping):
                msg = f"Error: Tool arguments for '{spec.name}' must be a JSON object."
                if not catch_errors:
                    raise TypeError(msg)
                return msg
            parsed_args = dict(loaded)
    elif isinstance(arguments, Mapping):
        parsed_args = dict(arguments)
    else:
        raise TypeError(f"arguments must be Mapping, JSON str, or None, got {type(arguments).__name__}")

    try:
        return str(spec.executor(parsed_args, ctx) or "")
    except SandboxViolationError as exc:
        if not catch_errors:
            raise
        return f"Error: Sandbox violation: {exc}"
    except Exception as exc:
        if not catch_errors:
            raise
        return f"Error executing {spec.name}: {type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# Core ToolSpecs (`read_file`, `write_file`, `apply_patch`, `run_command`, `search_code`)
# ---------------------------------------------------------------------------


def _exec_read_file(args: dict[str, Any], ctx: ToolContext) -> str:
    return read_file(
        args["path"],
        workdir=ctx.workdir,
        start_line=int(args.get("start_line") or 1),
        end_line=int(args["end_line"]) if args.get("end_line") is not None else None,
        scratch_dir=ctx.effective_scratch_dir,
        extra_read_roots=ctx.extra_read_roots,
    )


def _exec_write_file(args: dict[str, Any], ctx: ToolContext) -> str:
    return write_file(
        args["path"],
        args["content"],
        workdir=ctx.workdir,
        append=bool(args.get("append", False)),
        scratch_dir=ctx.effective_scratch_dir,
    )


def _exec_apply_patch(args: dict[str, Any], ctx: ToolContext) -> str:
    return apply_patch(
        args["patch"],
        workdir=ctx.workdir,
        path=args.get("path"),
        scratch_dir=ctx.effective_scratch_dir,
    )


def _exec_run_command(args: dict[str, Any], ctx: ToolContext) -> str:
    return run_command(
        args["command"],
        workdir=ctx.workdir,
        cwd=args.get("cwd"),
        timeout=float(args.get("timeout") or ctx.timeout_s),
        scratch_dir=ctx.effective_scratch_dir,
        env=ctx.env,
        cancel_event=ctx.cancel_event,
        register_process=ctx.register_process,
        unregister_process=ctx.unregister_process,
    )


def _exec_search_code(args: dict[str, Any], ctx: ToolContext) -> str:
    return search_code(
        args["pattern"],
        workdir=ctx.workdir,
        path=args.get("path"),
        include=args.get("include"),
        literal=bool(args.get("literal", True)),
        max_results=int(args.get("max_results") or 50),
        scratch_dir=ctx.effective_scratch_dir,
        extra_read_roots=ctx.extra_read_roots,
        timeout_s=min(float(ctx.timeout_s), 30.0),
    )


def _exec_spawn_subagent(args: dict[str, Any], ctx: ToolContext) -> str:
    depth = int(ctx.env.get("SEBILE_SUBAGENT_DEPTH", "0") or "0")
    if ctx.session_id.endswith(":sub") or depth >= 1:
        return "Error: Nested spawn_subagent calls are disabled (max depth 1)."
    task = str(args.get("task") or "").strip()
    if not task:
        return "Error: task is required."
    prog_id = str(args.get("program_id") or "sebile").strip() or "sebile"
    child_ro = bool(ctx.read_only or args.get("read_only", False))
    raw_sub_iters = int(args.get("max_iterations") or 0)
    max_iters = max(1, raw_sub_iters) if raw_sub_iters > 0 else 0
    from sebile.runner import run_program
    from sebile.types import ProgramPayload
    payload = None
    if prog_id != "sebile":
        try:
            from sanctuary.core.program_config import compile_program_payload
            payload = compile_program_payload(prog_id, root_dir=ctx.workdir)
        except Exception:
            payload = None
    if payload is None:
        base_tools = ["read_file", "search_code"] if child_ro else ["read_file", "write_file", "apply_patch", "run_command", "search_code"]
        payload = ProgramPayload(id=prog_id, name=prog_id, persona_prompt="Complete the delegated subtask concisely using narrow reads and single-line commands. Return a brief factual result.", allowed_tools=base_tools, max_iterations=max_iters, token_budget=0)
    else:
        child_tools = [t for t in payload.allowed_tools if t != "spawn_subagent"] or None
        eff_sub_iters = (
            min(payload.max_iterations, max_iters)
            if (payload.max_iterations > 0 and max_iters > 0)
            else (max_iters if max_iters > 0 else payload.max_iterations)
        )
        payload = ProgramPayload(id=payload.id, name=payload.name, persona_prompt=payload.persona_prompt, skills=payload.skills, allowed_tools=child_tools, model_tier=payload.model_tier, max_iterations=eff_sub_iters, token_budget=payload.token_budget, metadata=payload.metadata)
    res = run_program(
        payload,
        task,
        ctx.workdir,
        session_id=f"{ctx.session_id}:sub",
        read_only=child_ro,
        scratch_dir=ctx.effective_scratch_dir,
        timeout=ctx.timeout_s,
        cancel_event=ctx.cancel_event,
    )
    return json.dumps({"ok": res.ok, "status": res.status, "n_calls": len(res.tool_calls), "edited": list(res.edited_files), "summary": (res.content or res.error or "")[:1500]}, separators=(",", ":"), ensure_ascii=False)


def _resolve_ctx_window_snapshot(ctx: ToolContext) -> tuple[int, int, int, int]:
    ctx_win = int(ctx.context_window_tokens or 0)
    if ctx_win <= 0:
        try:
            from shell import v1_client

            if ctx.model_name and v1_client.is_v1_enabled(require_coop_extensions=False):
                ctx_win = int(v1_client.get_v1_model_info(ctx.model_name).get("context_tokens") or 0)
        except Exception:
            ctx_win = 0
    if ctx_win <= 0:
        raw_local = (os.getenv("LOCAL_CONTEXT") or "16384").strip()
        ctx_win = int(raw_local) if raw_local.isdigit() else 16384

    comp_limit = int(ctx.compaction_limit_tokens or 0)
    if comp_limit <= 0:
        span = min(1.0, max(0.0, (ctx_win - 16_384) / float(262_144 - 16_384)))
        frac = 0.82 if ctx_win >= 524_288 else (0.72 + (0.09 * span))
        comp_limit = max(2_048, int(ctx_win * frac))
    eff_budget = int(ctx.effective_token_budget or 0)
    if eff_budget <= 0:
        eff_budget = max(65_536, int(comp_limit * 16 * 0.65))
    used = max(0, int(ctx.context_used_tokens or 0))
    return ctx_win, comp_limit, used, eff_budget


def _exec_start_coding(args: dict[str, Any], ctx: ToolContext) -> str:
    from sebile.artifacts import (
        active_plan_step_summary,
        format_plan_checklist,
        has_active_plan,
        record_intent_step,
    )

    goal = str(args.get("goal") or "").strip()
    already_active = bool(ctx.coding_active)
    ctx.coding_active = True
    ctx.coding_ended = False

    plan_progress = ""
    active_step_idx = 0
    active_step_title = ""
    try:
        from sanctuary.tools import tools as _tmod

        runner = _tmod.current_runner.get()
        sess_id = _tmod.current_session_id.get() or ctx.session_id
        if runner is not None and hasattr(runner, "_get_memory_meta"):
            lock_ctx = runner._lock if hasattr(runner, "_lock") else nullcontext()
            with lock_ctx:
                meta = runner._get_memory_meta(sess_id)
                if has_active_plan(meta):
                    cs = meta.get("coding_state") or {}
                    plan_progress = format_plan_checklist(cs)
                    active_step_idx, active_step_title = active_plan_step_summary(meta)
                    if not goal and active_step_title:
                        goal = f"Step {active_step_idx}: {active_step_title}"
                if goal:
                    record_intent_step(meta, goal)
                    if hasattr(runner, "_save_session_to_disk"):
                        runner._save_session_to_disk(sess_id)
    except Exception:
        pass

    if goal:
        ctx.coding_goal = goal

    ctx_win, comp_limit, used_toks, eff_budget = _resolve_ctx_window_snapshot(ctx)
    rem_toks = max(0, comp_limit - used_toks)
    pct_used = min(100, int((used_toks / float(comp_limit)) * 100)) if comp_limit > 0 else 0

    try:
        from sanctuary.tools import tools as _tmod

        with _tmod.session_tool_calls_lock:
            st = _tmod.session_harness_states.setdefault(ctx.session_id, {})
            st["phase"] = "coding"
            st["coding_active"] = True
            st["coding_exited"] = False
            st["coding_ended"] = False
            st["context_window_tokens"] = ctx_win
            st["compaction_limit_tokens"] = comp_limit
            st["effective_token_budget"] = eff_budget
            if goal:
                st["intent"] = goal[:120]
    except Exception:
        pass

    unlocked = [
        name
        for name in resolve_allowed_tool_names(
            ctx.allowed_tools,
            read_only=ctx.read_only,
            coding_gated=True,
            coding_active=True,
        )
        if name in CODING_GATED_TOOL_NAMES or name == "query_coding_notes"
    ]

    note_query = f"{goal} {active_step_title}".strip()
    recalled_notes: list[dict[str, Any]] = []
    try:
        from sanctuary.tools.journals import match_coding_notes

        hits = match_coding_notes(
            note_query,
            program_id=ctx.program_id,
            limit=3,
            fallback_recent=True,
            session_id=ctx.session_id,
        )
        for h in hits:
            recalled_notes.append({
                "id": h.get("id", ""),
                "keyphrases": list(h.get("keyphrases") or ()),
                "content": h.get("content", ""),
            })
    except Exception:
        recalled_notes = []

    payload: dict[str, Any] = {
        "ok": True,
        "phase": "coding",
        "goal": goal,
        "intent": goal,
        "already_active": already_active,
        "context_window_tokens": ctx_win,
        "compaction_limit_tokens": comp_limit,
        "effective_token_budget": eff_budget,
        "tokens_used": used_toks,
        "tokens_remaining_before_compaction": rem_toks,
        "compaction_percent_used": pct_used,
        "unlocked_tools": unlocked,
    }
    if ctx.model_name:
        payload["model"] = ctx.model_name
    if plan_progress:
        payload["active_plan"] = {
            "progress": plan_progress,
            "current_step": active_step_idx,
            "current_step_title": active_step_title,
        }
    if recalled_notes:
        payload["recalled_coding_notes"] = recalled_notes
    if already_active:
        payload["notice"] = "Coding session is already active; do not call start_coding again until after end_coding."
    else:
        payload["guidance"] = (
            "Coding tools unlocked. Free-text output during the coding phase is suppressed unless recorded in your "
            "coding diary via add_coding_note (integrated directly with your /plan ledger and active intent). "
            "Context warnings fire at 40%, 60%, and 80% of compaction_limit_tokens—store essential findings in "
            "add_coding_note and call end_coding(summary=...) when finished."
        )
    return json.dumps(payload, ensure_ascii=False)


def _exec_end_coding(args: dict[str, Any], ctx: ToolContext) -> str:
    from sebile.artifacts import _append_ledger

    summary = str(args.get("summary") or "").strip()
    ctx.coding_active = False
    ctx.coding_ended = True
    if summary:
        ctx.end_coding_summary = summary
    try:
        from sanctuary.tools import tools as _tmod

        runner = _tmod.current_runner.get()
        sess_id = _tmod.current_session_id.get() or ctx.session_id
        if summary and runner is not None and hasattr(runner, "_get_memory_meta"):
            lock_ctx = runner._lock if hasattr(runner, "_lock") else nullcontext()
            with lock_ctx:
                meta = runner._get_memory_meta(sess_id)
                cs = meta.setdefault("coding_state", {})
                cs["coding_ended"] = True
                if isinstance(cs.get("ledger"), list) and len(cs["ledger"]) > 2:
                    del cs["ledger"][:-2]
                _append_ledger(cs, f"Completed ({ctx.coding_goal or 'coding'}): {summary[:140]}")
                try:
                    from sanctuary.tools.journals import compact_coding_whiteboard
                    compact_coding_whiteboard(ctx.program_id, extra_summary=summary, session_id=sess_id)
                except Exception:
                    pass
                if hasattr(runner, "_save_session_to_disk"):
                    runner._save_session_to_disk(sess_id)
        with _tmod.session_tool_calls_lock:
            st = _tmod.session_harness_states.setdefault(ctx.session_id, {})
            st["phase"] = "reporting"
            st["coding_active"] = False
            st["coding_exited"] = True
            st["coding_ended"] = True
    except Exception:
        pass
    return json.dumps(
        {
            "ok": True,
            "phase": "reporting",
            "ended": True,
            "exited": True,
            "tools_locked": True,
            "intent": ctx.coding_goal,
            "summary": summary,
        },
        ensure_ascii=False,
    )


def _build_core_tool_specs() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="start_coding",
            description="Start a formal coding session to unlock workspace file/search/command/Oasis tools and inspect your model context window & compaction budget.",
            parameters={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "Brief description of the coding objective."},
                },
                "additionalProperties": False,
            },
            executor=_exec_start_coding,
            domain="core",
            is_mutating=False,
        ),
        ToolSpec(
            name="end_coding",
            description="End the active coding session once edits and verification are complete, relocking workspace coding tools so the final response can be reported.",
            parameters={
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Concise technical summary of completed work, changed files, verification, and remaining items."},
                },
                "additionalProperties": False,
            },
            executor=_exec_end_coding,
            domain="core",
            is_mutating=False,
            aliases=("exit_coding",),
        ),
        ToolSpec(
            name="read_file",
            description="Read a bounded line range of a UTF-8 file (always pass end_line, e.g. 1..120, to conserve context budget) or list a directory inside the active workspace or SCRATCH_DIR.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File or directory path relative to workdir (or inside allowed roots)."},
                    "start_line": {"type": "integer", "minimum": 1, "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "minimum": 1, "description": "1-based inclusive end line."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            executor=_exec_read_file,
            domain="core",
            is_mutating=False,
        ),
        ToolSpec(
            name="write_file",
            description="Create or overwrite a UTF-8 file strictly inside the worker's workdir or SCRATCH_DIR.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Destination path inside workdir or SCRATCH_DIR."},
                    "content": {"type": "string", "description": "Full UTF-8 file content to write."},
                    "append": {"type": "boolean", "description": "Append to existing file instead of overwriting."},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            executor=_exec_write_file,
            domain="core",
            is_mutating=True,
        ),
        ToolSpec(
            name="apply_patch",
            description="Apply a unified diff or '*** Begin Patch' block atomically to files inside workdir or SCRATCH_DIR.",
            parameters={
                "type": "object",
                "properties": {
                    "patch": {"type": "string", "description": "Unified diff (---/+++/@@) or '*** Begin Patch' text."},
                    "path": {"type": "string", "description": "Optional target file path when supplying headerless @@ hunks."},
                },
                "required": ["patch"],
                "additionalProperties": False,
            },
            executor=_exec_apply_patch,
            domain="core",
            is_mutating=True,
        ),
        ToolSpec(
            name="run_command",
            description="Run a non-interactive shell command (chain related read-only checks with `&&` and pipe long outputs through `head -n 80` to conserve context) with cwd constrained to workdir or SCRATCH_DIR.",
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run."},
                    "cwd": {"type": "string", "description": "Optional working directory inside workdir or SCRATCH_DIR."},
                    "timeout": {"type": "number", "minimum": 1, "maximum": 300, "description": "Timeout in seconds (default 60)."},
                },
                "required": ["command"],
                "additionalProperties": False,
            },
            executor=_exec_run_command,
            domain="core",
            is_mutating=True,
        ),
        ToolSpec(
            name="search_code",
            description="Search workspace source files by literal text or filename glob inside workdir or SCRATCH_DIR.",
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Search text or wildcard pattern."},
                    "path": {"type": "string", "description": "Optional subdirectory or file to search."},
                    "include": {"type": "string", "description": "Optional filename glob filter (e.g. '*.py')."},
                    "literal": {"type": "boolean", "description": "Case-insensitive literal search (default true)."},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Maximum matching lines (default 50)."},
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
            executor=_exec_search_code,
            domain="core",
            is_mutating=False,
        ),
        ToolSpec(
            name="spawn_subagent",
            description="Delegate a bounded subtask (multi-file search, audit, or isolated edit) to a fresh subagent with its own context window; returns compact JSON summary.",
            parameters={
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Self-contained subtask prompt with exact file paths or goal."},
                    "program_id": {"type": "string", "description": "Optional specialist program ID (default 'sebile')."},
                    "read_only": {"type": "boolean", "description": "Force read-only tools for exploration/verification."},
                    "max_iterations": {"type": "integer", "minimum": 0, "description": "Optional max subagent tool turns (0 = unbounded, governed by runaway detector)."},
                },
                "required": ["task"],
                "additionalProperties": False,
            },
            executor=_exec_spawn_subagent,
            domain="core",
            is_mutating=True,
        ),
    ]


# ---------------------------------------------------------------------------
# Built-in Domain Extension Hooks: Sanctuary, Browser (Gecko IPC), Oasis
# ---------------------------------------------------------------------------


def _with_sanctuary_context(ctx: ToolContext, fn: Callable[[], str]) -> str:
    from sanctuary.tools import tools as tools_mod

    tok_sess = tools_mod.current_session_id.set(ctx.session_id)
    tok_spk = tools_mod.current_speaker_id.set(ctx.program_id)
    try:
        return str(fn() or "")
    finally:
        tools_mod.current_speaker_id.reset(tok_spk)
        tools_mod.current_session_id.reset(tok_sess)


def register_sanctuary_tools() -> list[ToolSpec]:
    """Extension hook registering Sanctuary Archive stores (`journals`/`lorebook`/`quests`) & Python skills."""

    def _add_journal(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools.journals import add_journal_entry

        entry = add_journal_entry(str(args["keyphrases"]), str(args["content"]), program_id=ctx.program_id)
        return f"Saved Archive journal '{entry.get('id')}': {entry.get('content')}"

    def _query_journals(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools.journals import get_journal_entries, match_journals

        q = str(args.get("query") or "").strip()
        hits = match_journals(q, program_id=ctx.program_id) if q else get_journal_entries(ctx.program_id)
        if not hits:
            return f"No matching journal entries for program '{ctx.program_id}'."
        lines = [f"- [{h.get('id', '?')}] ({', '.join(h.get('keyphrases') or ())}): {h.get('content', '')}" for h in hits]
        return "\n".join(lines)

    def _add_coding_note(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools import tools as _tmod
        from sanctuary.tools.journals import add_coding_note
        from sebile.artifacts import _append_ledger, active_plan_step_summary, has_active_plan

        raw_kps = str(args["keyphrases"])
        raw_content = str(args["content"])
        extra_kps: list[str] = []
        active_intent = ctx.coding_goal
        active_step_label = ""
        try:
            runner = _tmod.current_runner.get()
            sess_id = _tmod.current_session_id.get() or ctx.session_id
            if not active_intent:
                with _tmod.session_tool_calls_lock:
                    active_intent = str((_tmod.session_harness_states.get(sess_id) or {}).get("intent") or "").strip()
            if runner is not None and hasattr(runner, "_get_memory_meta"):
                lock_ctx = runner._lock if hasattr(runner, "_lock") else nullcontext()
                with lock_ctx:
                    meta = runner._get_memory_meta(sess_id)
                    cs = meta.setdefault("coding_state", {})
                    if not active_intent:
                        active_intent = str(cs.get("intent") or "").strip()
                    if has_active_plan(meta):
                        s_idx, s_title = active_plan_step_summary(meta)
                        if s_idx > 0:
                            active_step_label = f"plan_step_{s_idx}"
                            extra_kps.append(active_step_label)
                            if s_title:
                                extra_kps.append(s_title[:48])
                    if active_intent:
                        extra_kps.append(active_intent[:48])
                    ledger_prefix = f"Note ({active_step_label or active_intent[:36]}): " if (active_step_label or active_intent) else "Note: "
                    _append_ledger(cs, f"{ledger_prefix}{raw_content[:140]}")
                    if hasattr(runner, "_save_session_to_disk"):
                        runner._save_session_to_disk(sess_id)
        except Exception:
            pass

        merged_kps = raw_kps
        if extra_kps:
            existing_low = {k.strip().lower() for k in raw_kps.split(",") if k.strip()}
            additions = [k for k in extra_kps if k.strip().lower() not in existing_low]
            if additions:
                merged_kps = f"{raw_kps}, {', '.join(additions)}" if raw_kps.strip() else ", ".join(additions)

        from sanctuary.tools import tools as _tmod

        target_session_id = _tmod.current_session_id.get() or ctx.session_id
        was_trimmed = len(raw_content.strip()) > 400
        entry = add_coding_note(merged_kps, raw_content, program_id=ctx.program_id, session_id=target_session_id)
        trim_hint = " [trimmed to 400-char whiteboard limit; keep notes <= 400 chars]" if was_trimmed else ""
        return f"Saved whiteboard note '{entry.get('id')}'{trim_hint}: {entry.get('content')}"

    def _query_coding_notes(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools.journals import get_coding_notes, match_coding_notes

        q = str(args.get("query") or "").strip()
        hits = (
            match_coding_notes(q, program_id=ctx.program_id, session_id=ctx.session_id)
            if q
            else get_coding_notes(ctx.program_id, session_id=ctx.session_id)
        )
        if not hits:
            return f"No matching coding notes for program '{ctx.program_id}'."
        lines = [f"- [{h.get('id', '?')}] ({', '.join(h.get('keyphrases') or ())}): {h.get('content', '')}" for h in hits]
        return "\n".join(lines)

    def _query_lorebook(args: dict[str, Any], ctx: ToolContext) -> str:
        import sanctuary.variables.settings as vs
        from sanctuary.tools.lorebook import get_active_lore, list_lorebooks

        q = str(args.get("query") or "").strip()
        if not q:
            books = list_lorebooks(ctx.program_id, vs.PROGRAMS_DIR)
            if not books:
                return f"No lorebooks found for program '{ctx.program_id}'."
            return "\n".join(f"- {b.get('id')}: {b.get('name')} ({b.get('entry_count', 0)} entries)" for b in books)
        before, after = get_active_lore(
            ctx.program_id,
            [{"role": "user", "text": q}],
            programs_dir=vs.PROGRAMS_DIR,
        )
        chunks = [*before, *after]
        return "\n\n".join(chunks) if chunks else f"No lore entries triggered by {q!r}."

    def _import_lorebook(args: dict[str, Any], ctx: ToolContext) -> str:
        import sanctuary.variables.settings as vs
        from sanctuary.tools.lorebook import import_lorebook

        book_data = args["book"]
        if not isinstance(book_data, dict):
            raise TypeError("book must be a JSON object")
        eid = import_lorebook(ctx.program_id, book_data, str(args["filename"]), vs.PROGRAMS_DIR)
        return f"Imported lorebook into Universal Archive: {eid}"

    def _add_quest(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.add_quest, "__wrapped__", tools_mod.add_quest)
        return _with_sanctuary_context(
            ctx,
            lambda: fn(
                title=str(args["title"]),
                notes=str(args["notes"]),
                due=args.get("due") or None,
                location=str(args.get("location") or ""),
                reminder_minutes=int(args.get("reminder_minutes") or 15),
                recurrence=str(args.get("recurrence") or ""),
                auto_prompt=str(args.get("auto_prompt") or ""),
            ),
        )

    def _query_databank(args: dict[str, Any], ctx: ToolContext) -> str:
        import sanctuary.variables.settings as vs
        from sanctuary.skills.vectorized_databank.databank import DataBankManager

        db = DataBankManager(db_dir=os.path.join(vs.PROGRAMS_DIR, ctx.program_id))
        out = db.query(str(args["query"]), top_k=int(args.get("top_k") or 5))
        return out or "No matching databank passages found."

    def _ingest_databank(args: dict[str, Any], ctx: ToolContext) -> str:
        import sanctuary.variables.settings as vs
        from sanctuary.skills.vectorized_databank.databank import DataBankManager

        db = DataBankManager(db_dir=os.path.join(vs.PROGRAMS_DIR, ctx.program_id))
        doc_id = db.ingest_text(str(args["text"]), str(args["name"]), source_type="file")
        return f"Ingested databank document '{args['name']}' (id={doc_id})."

    def _synthesize_speech(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.skills.speech_generation.speech import LocalSpeechProvider

        raw_out = str(args.get("output_path") or "").strip()
        dest = (
            resolve_sandbox_path(
                raw_out,
                ctx.workdir,
                for_write=True,
                scratch_dir=ctx.effective_scratch_dir,
            )
            if raw_out
            else (ctx.effective_scratch_dir / f"speech_{uuid.uuid4().hex[:8]}.wav")
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        provider = LocalSpeechProvider()
        ok = provider.generate(str(args["text"]), str(dest))
        if not ok:
            return f"Error: Speech synthesis failed for '{dest}'."
        return f"Synthesized WAV audio to {dest}."

    def _web_search(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.web_search, "__wrapped__", tools_mod.web_search)
        return _with_sanctuary_context(ctx, lambda: fn(str(args["query"])))

    def _read_webpage(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.read_webpage, "__wrapped__", tools_mod.read_webpage)
        return _with_sanctuary_context(ctx, lambda: fn(str(args["url"])))

    def _http_probe(args: dict[str, Any], _ctx: ToolContext) -> str:
        return http_probe(
            str(args["url"]),
            method=str(args.get("method") or "GET"),
            headers=args.get("headers"),
        )

    def _update_plan_step(args: dict[str, Any], ctx: ToolContext) -> str:
        return _with_sanctuary_context(
            ctx,
            lambda: update_plan_step(
                int(args["step"]),
                str(args["status"]),
                str(args.get("note") or ""),
            ),
        )

    return [
        ToolSpec(
            name="add_journal_entry",
            description="Record a biographical fact or milestone into the active Program's Archive journal store.",
            parameters={
                "type": "object",
                "properties": {
                    "keyphrases": {"type": "string", "description": "Comma-separated trigger keyphrases."},
                    "content": {"type": "string", "description": "Memory text (<= 300 chars)."},
                },
                "required": ["keyphrases", "content"],
                "additionalProperties": False,
            },
            executor=_add_journal,
            domain="sanctuary",
            is_mutating=True,
        ),
        ToolSpec(
            name="query_journals",
            description="Search or list encrypted Archive journal entries for the active Program.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional search message; omit to list all entries."},
                },
                "additionalProperties": False,
            },
            executor=_query_journals,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="add_coding_note",
            description="Write a telegraphic bullet to your bounded coding whiteboard (<= 350 chars; keeps 2 recent notes + 1 rolled-up summary). Prefix with `topic:` (e.g. `root_cause:`, `paths:`, `git:`, `next:`) so newer notes replace stale ones on the same topic.",
            parameters={
                "type": "object",
                "properties": {
                    "keyphrases": {"type": "string", "description": "Comma-separated file paths, symbols, or technical keywords."},
                    "content": {"type": "string", "description": "Telegraphic whiteboard note (strictly <= 400 chars; truncated beyond 400)."},
                },
                "required": ["keyphrases", "content"],
                "additionalProperties": False,
            },
            executor=_add_coding_note,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="query_coding_notes",
            description="Search or list encrypted Archive coding notes for the active Program.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional file path, symbol, or topic query; omit to list all coding notes."},
                },
                "additionalProperties": False,
            },
            executor=_query_coding_notes,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="query_lorebook",
            description="Query triggered World Info lore or list Archive lorebooks for the active Program.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Dialogue text to match against lore keys (empty lists books)."},
                },
                "additionalProperties": False,
            },
            executor=_query_lorebook,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="import_lorebook",
            description="Import or update a SillyTavern JSON lorebook inside the Universal Archive vault store.",
            parameters={
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Lorebook filename (e.g. world.json)."},
                    "book": {"type": "object", "description": "Lorebook JSON object with name and entries."},
                },
                "required": ["filename", "book"],
                "additionalProperties": False,
            },
            executor=_import_lorebook,
            domain="sanctuary",
            is_mutating=True,
        ),
        ToolSpec(
            name="add_quest",
            description="Create a quest, reminder, or recurring automation in the Universal Archive quest store.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "notes": {"type": "string"},
                    "due": {"type": "string"},
                    "location": {"type": "string"},
                    "reminder_minutes": {"type": "integer"},
                    "recurrence": {"type": "string"},
                    "auto_prompt": {"type": "string"},
                },
                "required": ["title", "notes"],
                "additionalProperties": False,
            },
            executor=_add_quest,
            domain="sanctuary",
            is_mutating=True,
        ),
        ToolSpec(
            name="query_databank",
            description="Query ingested vectorized databank documents stored in Universal Archive.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            executor=_query_databank,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="ingest_databank_text",
            description="Chunk, embed, and save text into the active Program's Archive databank.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["name", "text"],
                "additionalProperties": False,
            },
            executor=_ingest_databank,
            domain="sanctuary",
            is_mutating=True,
        ),
        ToolSpec(
            name="synthesize_speech",
            description="Generate local speech WAV audio via Kokoro into a path inside workdir or SCRATCH_DIR.",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "output_path": {"type": "string", "description": "Optional WAV output path inside workdir or SCRATCH_DIR."},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
            executor=_synthesize_speech,
            domain="sanctuary",
            is_mutating=True,
        ),
        ToolSpec(
            name="web_search",
            description="Search the web for current documentation or facts via the active `/v1` or local backend.",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
            executor=_web_search,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="read_webpage",
            description="Fetch and extract readable Markdown from an HTTP or HTTPS webpage.",
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
                "additionalProperties": False,
            },
            executor=_read_webpage,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="http_probe",
            description="Send one unauthenticated GET/HEAD/OPTIONS probe and inspect HTTP status, headers, and body.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "method": {"type": "string"},
                    "headers": {"type": "object"},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            executor=_http_probe,
            domain="sanctuary",
            is_mutating=False,
        ),
        ToolSpec(
            name="update_plan_step",
            description="Update status of a numbered step in the active persisted implementation plan.",
            parameters={
                "type": "object",
                "properties": {
                    "step": {"type": "integer"},
                    "status": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["step", "status"],
                "additionalProperties": False,
            },
            executor=_update_plan_step,
            domain="sanctuary",
            is_mutating=True,
        ),
    ]


def register_browser_tools() -> list[ToolSpec]:
    """Extension hook registering Sanctuary Browser Gecko IPC commands."""

    def _browser_action(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.browser_action, "__wrapped__", tools_mod.browser_action)
        return _with_sanctuary_context(
            ctx,
            lambda: fn(
                action=str(args.get("action") or "snapshot"),
                url=str(args.get("url") or ""),
                ref=str(args.get("ref") or ""),
                text=str(args.get("text") or ""),
                tab_id=str(args.get("tab_id") or ""),
                direction=str(args.get("direction") or "down"),
                key=str(args.get("key") or ""),
                clear=bool(args.get("clear", True)),
                split=bool(args.get("split", False)),
                new_tab=bool(args.get("new_tab", False)),
                timeout=float(args.get("timeout") or 22.0),
            ),
        )

    def _open_in_browser(args: dict[str, Any], ctx: ToolContext) -> str:
        from sanctuary.tools import tools as tools_mod

        fn = getattr(tools_mod.open_in_browser, "__wrapped__", tools_mod.open_in_browser)
        return _with_sanctuary_context(
            ctx,
            lambda: fn(str(args["url"]), split=bool(args.get("split", False))),
        )

    return [
        ToolSpec(
            name="browser_action",
            description="Inspect or interact with live tabs in Sanctuary Browser via Gecko IPC.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "list_tabs, snapshot, read, open, navigate, back, forward, close_tab, click, type, select, press, scroll, or wait_text."},
                    "url": {"type": "string"},
                    "ref": {"type": "string"},
                    "text": {"type": "string"},
                    "tab_id": {"type": "string"},
                    "direction": {"type": "string"},
                    "key": {"type": "string"},
                    "clear": {"type": "boolean"},
                    "split": {"type": "boolean"},
                    "new_tab": {"type": "boolean"},
                    "timeout": {"type": "number"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            executor=_browser_action,
            domain="browser",
            is_mutating=False,
            aliases=("gecko_ipc",),
        ),
        ToolSpec(
            name="open_in_browser",
            description="Open an HTTP or HTTPS URL directly inside Sanctuary Browser.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "split": {"type": "boolean"},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            executor=_open_in_browser,
            domain="browser",
            is_mutating=False,
        ),
    ]


def register_oasis_tools() -> list[ToolSpec]:
    """Extension hook registering Oasis `forge-pack` and `oasis_engine` CLI operations."""

    def _forge_pack(args: dict[str, Any], ctx: ToolContext) -> str:
        from shell.modules import shell_kernel

        if not shell_kernel.list_manifests():
            shell_kernel.discover()
        resolve_engine_binary = shell_kernel.get_capability("oasis.resolve_engine_binary")
        if not callable(resolve_engine_binary):
            raise RuntimeError("Oasis module is not installed; forge_pack tool is unavailable.")

        subcmd = str(args.get("subcommand") or "validate").strip().lower()
        if subcmd not in _VALID_FORGE_PACK_CMDS:
            raise ValueError(
                f"Unsupported forge_pack subcommand '{subcmd}'. Valid: {', '.join(sorted(_VALID_FORGE_PACK_CMDS))}"
            )
        if ctx.read_only and subcmd in ("build", "init-assets"):
            raise SandboxViolationError(f"forge_pack '{subcmd}' is disabled in read-only mode.")

        exe = resolve_engine_binary("forge-pack")
        if subcmd == "inspect":
            target_id = str(args.get("target") or "").strip()
            if not target_id:
                raise ValueError("forge_pack inspect requires `target` form/editor ID")
            opak_raw = str(args.get("output_opak") or "").strip()
            opak_path = (
                resolve_sandbox_path(opak_raw, ctx.workdir, for_write=False, scratch_dir=ctx.effective_scratch_dir)
                if opak_raw
                else (_shell_paths.OASIS_DATA_DIR / "world.opak")
            )
            cli_args = [str(exe), "inspect", str(opak_path), target_id, "--json"]
        elif subcmd == "init-assets":
            pdir = str(args.get("loadorder_path") or str(OASIS_PLUGINS_DIR)).strip()
            cli_args = [str(exe), "init-assets", pdir]
        else:
            raw_lo = str(args.get("loadorder_path") or "").strip()
            lo_path = Path(raw_lo).expanduser() if raw_lo else (OASIS_PLUGINS_DIR / "loadorder.yaml")
            if lo_path.is_dir():
                raise ValueError(
                    f"forge_pack '{subcmd}' expects the loadorder.yaml file path, got directory '{lo_path}'."
                )
            if subcmd == "validate":
                cli_args = [str(exe), "validate", str(lo_path), "--json"]
            else:
                out_raw = str(args.get("output_opak") or "world.opak").strip()
                out_path = resolve_sandbox_path(
                    out_raw,
                    ctx.workdir,
                    for_write=True,
                    scratch_dir=ctx.effective_scratch_dir,
                )
                out_path.parent.mkdir(parents=True, exist_ok=True)
                cli_args = [str(exe), "build", str(lo_path), "--out", str(out_path), "--json"]

        if ctx.cancel_event is None and ctx.register_process is None:
            proc = subprocess.run(
                cli_args,
                cwd=str(ctx.workdir),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=float(ctx.timeout_s),
                check=False,
            )
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()
            if proc.returncode != 0:
                raise RuntimeError(f"forge-pack {subcmd} failed ({proc.returncode}): {stderr or stdout}")
            return stdout or json.dumps({"ok": True, "subcommand": subcmd})

        rc, out_raw, err_raw, timed_out, cancelled = _run_cancellable_process(
            cli_args,
            cwd=ctx.workdir,
            timeout=float(ctx.timeout_s),
            cancel_event=ctx.cancel_event,
            register_process=ctx.register_process,
            unregister_process=ctx.unregister_process,
            merge_stderr=False,
        )
        stdout = out_raw.strip()
        stderr = err_raw.strip()
        if cancelled:
            raise RuntimeError(f"forge-pack {subcmd} cancelled")
        if timed_out:
            raise RuntimeError(f"forge-pack {subcmd} timed out after {int(ctx.timeout_s)}s")
        if rc != 0:
            raise RuntimeError(f"forge-pack {subcmd} failed ({rc}): {stderr or stdout}")
        return stdout or json.dumps({"ok": True, "subcommand": subcmd})

    def _oasis_engine(args: dict[str, Any], ctx: ToolContext) -> str:
        argv = [str(a) for a in (args.get("argv") or [])]
        if not argv:
            raise ValueError("oasis_engine requires non-empty `argv` list (e.g. ['validate'])")
        env = dict(os.environ)
        env.update(ctx.env)
        pkgs_path = str(_shell_paths.PACKAGES_DIR)
        existing_pp = env.get("PYTHONPATH", "")
        if pkgs_path not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{pkgs_path}{os.pathsep}{existing_pp}" if existing_pp else pkgs_path
        rc, out_raw, err_raw, timed_out, cancelled = _run_cancellable_process(
            [sys.executable, "-m", "oasis.cli", *argv],
            cwd=ctx.workdir,
            timeout=float(ctx.timeout_s),
            env=env,
            cancel_event=ctx.cancel_event,
            register_process=ctx.register_process,
            unregister_process=ctx.unregister_process,
            merge_stderr=False,
        )
        stdout = out_raw.strip()
        stderr = err_raw.strip()
        if cancelled:
            raise RuntimeError("oasis.cli cancelled")
        if timed_out:
            raise RuntimeError(f"oasis.cli timed out after {int(ctx.timeout_s)}s")
        if rc != 0:
            detail = stderr or stdout or f"oasis.cli exited {rc}"
            raise RuntimeError(detail)
        return stdout or json.dumps({"ok": True})

    return [
        ToolSpec(
            name="forge_pack",
            description="Run Oasis `forge-pack` (`validate`, `build`, `inspect`, `init-assets`) against a loadorder.yaml path.",
            parameters={
                "type": "object",
                "properties": {
                    "subcommand": {"type": "string", "description": "One of: validate, build, inspect, init-assets."},
                    "loadorder_path": {"type": "string", "description": "File path to loadorder.yaml (or plugins dir for init-assets)."},
                    "output_opak": {"type": "string", "description": "Output .opak path inside workdir or SCRATCH_DIR (for build/inspect)."},
                    "target": {"type": "string", "description": "Form or EditorID for inspect."},
                },
                "required": ["subcommand"],
                "additionalProperties": False,
            },
            executor=_forge_pack,
            domain="oasis",
            is_mutating=False,
            aliases=("forge-pack",),
        ),
        ToolSpec(
            name="oasis_engine",
            description="Invoke `oasis.cli` deterministic subcommands (inspect, list-forms, audit-assets, render-inspection, validate, compile, headless-smoke, etc.).",
            parameters={
                "type": "object",
                "properties": {
                    "argv": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "CLI arguments passed to `oasis.cli.execute_cli`.",
                    }
                },
                "required": ["argv"],
                "additionalProperties": False,
            },
            executor=_oasis_engine,
            domain="oasis",
            is_mutating=True,
        ),
    ]


register_extension_hook("sanctuary", register_sanctuary_tools)
register_extension_hook("browser", register_browser_tools)
register_extension_hook("oasis", register_oasis_tools)


__all__ = [
    "CODING_GATED_TOOL_NAMES",
    "CORE_TOOL_NAMES",
    "SandboxViolationError",
    "ToolContext",
    "ToolSpec",
    "apply_patch",
    "ensure_extensions_loaded",
    "execute_tool",
    "get_tool_schemas",
    "get_tool_spec",
    "http_probe",
    "list_registered_tools",
    "read_file",
    "register_browser_tools",
    "register_extension_hook",
    "register_oasis_tools",
    "register_sanctuary_tools",
    "register_tool",
    "resolve_allowed_tool_names",
    "resolve_sandbox_path",
    "resolve_shell",
    "run_command",
    "search_code",
    "unregister_tool",
    "update_plan_step",
    "workspace_python",
    "write_file",
]
