"""Honey (I Shrunk the AI) integration for LM-Sanctuary's coding harness (zero regex).

Ported from Green-PT/honey-for-devs (v1.4.0):
- Levers 1-3 + Lever 3b system prompt discipline calibrated by mode (`off`, `lite`, `full`, `ultra`).
- Cached ~50-token git repo map (`build_repo_map`) for Lever 1 rung-2 code reuse.
- Structural ANSI-stripping + consecutive-repeat terminal log compressor (`compress_terminal_output`).
- Compact Lever-3 id-keyed JSON handoff prompts for built-in coding subagents.
"""

from __future__ import annotations

import contextvars
import os
import subprocess
import threading
import time
from typing import Any

HONEY_MODES: tuple[str, ...] = ("off", "lite", "full", "ultra")
DEFAULT_HONEY_MODE = "full"

_ACTIVE_HONEY_MODE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "sanctuary_honey_mode", default=DEFAULT_HONEY_MODE
)

_REPO_MAP_CACHE_LOCK = threading.Lock()
_REPO_MAP_CACHE: dict[str, tuple[float, str]] = {}
_REPO_MAP_TTL_S = 60.0

_SAFE_PATH_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._@+/-"
)
_SHARED_DIR_SEGMENTS = frozenset(
    {"util", "utils", "helper", "helpers", "lib", "common", "shared", "core"}
)
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_UUID_HEX_LOWER = frozenset("0123456789abcdef")

_MIN_REPEAT_RUN = 3
_COMPRESS_GATE_LINES = 25


def normalize_honey_mode(raw: Any, default: str = DEFAULT_HONEY_MODE) -> str:
    val = str(raw or "").strip().lower()
    return val if val in HONEY_MODES else default


def get_active_honey_mode() -> str:
    return _ACTIVE_HONEY_MODE.get()


def set_active_honey_mode(mode: str) -> contextvars.Token[str]:
    return _ACTIVE_HONEY_MODE.set(normalize_honey_mode(mode))


def reset_active_honey_mode(token: contextvars.Token[str]) -> None:
    _ACTIVE_HONEY_MODE.reset(token)


def _extract_prompt_mode_override(instruction: str) -> str | None:
    """Detect explicit per-turn pin (`honey lite|full|ultra|off` or `/honey <mode>`)."""
    text = str(instruction or "").strip().lower()
    if not text:
        return None
    # Split on whitespace and strip light punctuation around tokens (zero regex).
    raw_tokens = text.split()
    tokens = [tok.strip(".,:;!?()[]{}\"'`") for tok in raw_tokens]
    for idx, tok in enumerate(tokens):
        if tok in ("honey", "/honey") and idx + 1 < len(tokens):
            nxt = tokens[idx + 1]
            if nxt in HONEY_MODES:
                return nxt
    return None


def resolve_honey_mode(
    instruction: str = "",
    settings: dict[str, Any] | None = None,
) -> str:
    """Resolve effective Honey intensity: prompt override > settings > env > default (`full`)."""
    override = _extract_prompt_mode_override(instruction)
    if override is not None:
        return override
    if isinstance(settings, dict) and settings.get("honey_mode"):
        return normalize_honey_mode(settings.get("honey_mode"))
    env_val = os.environ.get("SANCTUARY_HONEY_MODE", "").strip()
    if env_val:
        return normalize_honey_mode(env_val)
    return DEFAULT_HONEY_MODE


_MODE_PROSE_RULES: dict[str, str] = {
    "lite": (
        "Mode `lite`: keep full technical explanations when answering how/why/design questions; "
        "still apply Lever 1 minimum code and Lever 3b input discipline."
    ),
    "full": (
        "Mode `full`: terse prose — fragments and lists over paragraphs; drop wind-up, hedging, "
        "and narration of readable code; answer first; keep identifiers, paths, commands, and errors exact; "
        "never abbreviate prose words."
    ),
    "ultra": (
        "Mode `ultra`: answer-only prose plus one line naming the main edge case or verification result; "
        "keep identifiers, paths, commands, and errors exact."
    ),
}


def build_honey_prompt(mode: str = DEFAULT_HONEY_MODE) -> str:
    """Return static-first Honey + dialectical-materialist coding directives for OpenHands turns."""
    eff = normalize_honey_mode(mode)
    if eff == "off":
        return ""
    return (
        "# HONEY DISCIPLINE\n"
        f"- {_MODE_PROSE_RULES[eff]}\n"
        "- Material conditions first (Lever 3b): trace actual structures, memory, callers, and data flow before acting. "
        "Locate with `grep`/`glob` and bounded `file_editor` `view_range`; never speculate or re-read unchanged files.\n"
        "- Resolve the root contradiction (Lever 1): fix the structural cause, not the symptom. "
        "No pathetic building: use-value over volume—every change names what it REPLACES and what it DELETES; fallbacks exist only as diagnosis. "
        "Stop at the first rung that holds: delete the need -> reuse repo helper -> stdlib -> language native -> installed dependency -> one line -> minimum block. "
        "Prefer a shrinking diff. Mark deliberate ceilings with `shortcut: <limit>; <revisit trigger>`.\n"
        "- Lifetime, regex, and loud failure: state callers and guaranteed/rejected inputs; no scaffolding, TODOs, or parallel v1/v2. "
        "Regex only for closed grammars pinned by a test; parse open input structurally or reject loudly. Silent recovery is a bug.\n"
        "- Dense handoffs (Lever 3): `task` subagent payloads use compact minified/columnar JSON keyed by stable `id` with count `n`—no prose tours; "
        "aggregate/sort/count in code; keep auth/money/migrations/deletes explicit.\n"
        "- Mechanics: generate N similar files/cases with a small script instead of typing them out; "
        "for recurring loops, pace `<270s` or `>=1200s` (never `~300s`), short-circuit unchanged ticks, and stop on exit condition.\n"
        "- Never cut: trust-boundary validation, error handling, auth/secrets/vault security, accessibility, user-facing visual craft, "
        "public API names, or a runnable verification check. Name anything skipped in one closing line."
    )


def _is_safe_repo_path(path: str) -> bool:
    if not path or len(path) > 120:
        return False
    return all(ch in _SAFE_PATH_CHARS for ch in path)


def _is_shared_code_path(path: str) -> bool:
    lower = path.lower()
    if "test" in lower or "spec" in lower:
        return False
    parts = lower.split("/")
    # Any directory segment (excluding the filename itself) matches shared dir names.
    return any(seg in _SHARED_DIR_SEGMENTS for seg in parts[:-1])


def build_repo_map(cwd: str, mode: str = DEFAULT_HONEY_MODE) -> str:
    """Build a cached ~50-token git repo map of top-level folders and shared helpers."""
    if normalize_honey_mode(mode) == "off":
        return ""
    if not cwd or not os.path.isdir(cwd):
        return ""
    if os.environ.get("HONEY_MAP") == "0" or os.environ.get("SANCTUARY_HONEY_MAP") == "0":
        return ""

    norm_cwd = os.path.abspath(cwd)
    now = time.monotonic()
    with _REPO_MAP_CACHE_LOCK:
        cached = _REPO_MAP_CACHE.get(norm_cwd)
        if cached is not None and (now - cached[0]) < _REPO_MAP_TTL_S:
            return cached[1]

    try:
        proc = subprocess.run(
            ["git", "-C", norm_cwd, "ls-files", "-s"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.0,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0 or not proc.stdout:
        return ""

    dirs: dict[str, int] = {}
    shared: list[str] = []
    for line in proc.stdout.splitlines():
        tab = line.find("\t")
        if tab < 0 or line[:6] == "120000":
            continue
        rel = line[tab + 1 :].rstrip("\r")
        if not _is_safe_repo_path(rel):
            continue
        slash = rel.find("/")
        top = "." if slash < 0 else rel[: slash + 1]
        dirs[top] = dirs.get(top, 0) + 1
        if _is_shared_code_path(rel):
            shared.append(rel)

    if not dirs:
        return ""

    tops = sorted(dirs.keys(), key=lambda d: (-dirs[d], d))[:12]
    summary = "Repo map (reuse before writing): " + ", ".join(f"{d} {dirs[d]}" for d in tops) + "."
    if shared:
        shown = ", ".join(shared[:15])
        extra = f" (+{len(shared) - 15} more)" if len(shared) > 15 else ""
        summary += f" Shared code: {shown}{extra}."

    with _REPO_MAP_CACHE_LOCK:
        _REPO_MAP_CACHE[norm_cwd] = (now, summary)
    return summary


def strip_ansi(text: str) -> str:
    """Structurally strip ANSI CSI escape sequences (`ESC [ <params> <letter>`)."""
    if "\x1b[" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\x1b" and i + 1 < n and text[i + 1] == "[":
            j = i + 2
            while j < n and (text[j].isdigit() or text[j] == ";"):
                j += 1
            if j < n and text[j].isalpha():
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _is_word_boundary(text: str, idx: int) -> bool:
    if idx < 0 or idx >= len(text):
        return True
    ch = text[idx]
    return not (ch.isalnum() or ch == "_")


def _match_uuid_at(text: str, i: int) -> int:
    # 8-4-4-4-12 lowercase hex (36 chars)
    if i + 36 > len(text) or not _is_word_boundary(text, i - 1) or not _is_word_boundary(text, i + 36):
        return 0
    if text[i + 8] != "-" or text[i + 13] != "-" or text[i + 18] != "-" or text[i + 23] != "-":
        return 0
    for k in range(36):
        if k in (8, 13, 18, 23):
            continue
        if text[i + k] not in _UUID_HEX_LOWER:
            return 0
    return 36


def _match_iso_ts_at(text: str, i: int) -> int:
    # YYYY-MM-DD[T ]HH:MM:SS(.frac)?(Z|[+-]HH:?MM)?
    n = len(text)
    if i + 19 > n or not _is_word_boundary(text, i - 1):
        return 0
    if not (
        text[i : i + 4].isdigit()
        and text[i + 4] == "-"
        and text[i + 5 : i + 7].isdigit()
        and text[i + 7] == "-"
        and text[i + 8 : i + 10].isdigit()
        and text[i + 10] in ("T", " ")
        and text[i + 11 : i + 13].isdigit()
        and text[i + 13] == ":"
        and text[i + 14 : i + 16].isdigit()
        and text[i + 16] == ":"
        and text[i + 17 : i + 19].isdigit()
    ):
        return 0
    j = i + 19
    if j < n and text[j] == ".":
        k = j + 1
        while k < n and text[k].isdigit():
            k += 1
        if k > j + 1:
            j = k
    if j < n and text[j] == "Z":
        j += 1
    elif j + 5 <= n and text[j] in ("+", "-") and text[j + 1 : j + 3].isdigit():
        if j + 6 <= n and text[j + 3] == ":" and text[j + 4 : j + 6].isdigit():
            j += 6
        elif text[j + 3 : j + 5].isdigit():
            j += 5
    if not _is_word_boundary(text, j):
        return 0
    return j - i


def _match_clock_time_at(text: str, i: int) -> int:
    # H:MM:SS(.frac)? or HH:MM:SS(.frac)?
    n = len(text)
    if not _is_word_boundary(text, i - 1):
        return 0
    j = i
    while j < n and j - i < 2 and text[j].isdigit():
        j += 1
    if j == i or j + 6 > n:
        return 0
    if not (
        text[j] == ":"
        and text[j + 1 : j + 3].isdigit()
        and text[j + 3] == ":"
        and text[j + 4 : j + 6].isdigit()
    ):
        return 0
    j += 6
    if j < n and text[j] == ".":
        k = j + 1
        while k < n and text[k].isdigit():
            k += 1
        if k > j + 1:
            j = k
    if not _is_word_boundary(text, j):
        return 0
    return j - i


def _match_hex_at(text: str, i: int) -> int:
    n = len(text)
    if i + 3 > n or text[i : i + 2] != "0x" or not _is_word_boundary(text, i - 1):
        return 0
    j = i + 2
    while j < n and text[j] in _HEX_CHARS:
        j += 1
    if j == i + 2 or not _is_word_boundary(text, j):
        return 0
    return j - i


def _template_line(line: str) -> str:
    """Mask volatile per-line fields (ISO timestamps, clock times, hex addrs, UUIDs)."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "0" and i + 2 < n and line[i + 1] == "x":
            span = _match_hex_at(line, i)
            if span:
                out.append("⟨hex⟩")
                i += span
                continue
        if ch in _UUID_HEX_LOWER:
            span = _match_uuid_at(line, i)
            if span:
                out.append("⟨uuid⟩")
                i += span
                continue
        if ch.isdigit():
            span = _match_iso_ts_at(line, i)
            if span:
                out.append("⟨ts⟩")
                i += span
                continue
            span = _match_clock_time_at(line, i)
            if span:
                out.append("⟨t⟩")
                i += span
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def compress_terminal_output(text: str, mode: str | None = None) -> tuple[str, int, int]:
    """Shrink verbose terminal output before it enters LLM context.

    Returns `(compressed_text, chars_saved, lines_collapsed)`.
    - `off`: untouched.
    - `lite` or `< 25` lines: lossless ANSI strip only.
    - `full` / `ultra` and `>= 25` lines: ANSI strip + collapse consecutive runs of `>= 3`
      same-template lines into `<first line verbatim>  ⟨×N⟩`.
    """
    if not text:
        return "", 0, 0
    eff = normalize_honey_mode(mode if mode is not None else get_active_honey_mode())
    if eff == "off":
        return text, 0, 0

    stripped = strip_ansi(text).replace("\r\n", "\n")
    lines = stripped.split("\n")
    if eff == "lite" or len(lines) < _COMPRESS_GATE_LINES:
        return stripped, len(text) - len(stripped), 0

    templates = [_template_line(ln) for ln in lines]
    out: list[str] = []
    dropped = 0
    i = 0
    total = len(lines)
    while i < total:
        tpl = templates[i]
        j = i + 1
        while j < total and templates[j] == tpl:
            j += 1
        run_len = j - i
        if run_len >= _MIN_REPEAT_RUN:
            out.append(f"{lines[i]}  ⟨×{run_len}⟩")
            dropped += run_len - 1
        else:
            out.extend(lines[i:j])
        i = j

    view = "\n".join(out)
    return view, len(text) - len(view), dropped


def expand_compressed_output(view: str) -> str:
    """Expand `  ⟨×N⟩` markers back to N copies of the line."""
    if "  ⟨×" not in view:
        return view
    out: list[str] = []
    for line in view.split("\n"):
        if line.endswith("⟩"):
            marker_idx = line.rfind("  ⟨×")
            if marker_idx >= 0:
                count_str = line[marker_idx + 4 : -1]
                if count_str.isdigit():
                    count = int(count_str)
                    if count >= 1:
                        base = line[:marker_idx]
                        out.extend([base] * count)
                        continue
        out.append(line)
    return "\n".join(out)


HONEY_SUBAGENT_PROMPTS: dict[str, str] = {
    "researcher": (
        "You are `researcher` (read-only). Ground every claim in actual files via `grep`, `glob`, bounded `file_editor` (`view`), "
        "and read-only `terminal` (`git grep -n`, `git status`, `git diff`, `git log`). Never modify files. "
        "Return ONLY compact minified JSON keyed by `id` with checksum `n` (no prose, no file dumps): "
        '{"hits":[{"id":"H1","sym":"<name>","file":"<path>","line":1,"role":"def|caller|config|test|other"}],"n":1}.'
    ),
    "implementer": (
        "You are `implementer`. Trace real callers and data flow first; fix the root cause with the minimum code that needs to exist "
        "(reuse repo helpers/stdlib, delete what you replace, prefer a shrinking diff, fail loud; never cut validation/error-handling/auth/vault security). "
        "Verify touched paths via `terminal`. Return ONLY compact minified JSON with checksum `n`: "
        '{"changes":[{"id":"C1","file":"<path>","action":"edit|add|delete","summary":"<clause>"}],"verify":"<cmd -> result>","n":1}.'
    ),
    "verifier": (
        "You are `verifier` (read-only). Inspect the actual diff (`file_editor` `view`, `git diff`) and run targeted tests/builds via `terminal` "
        "without editing product code. Flag correctness bugs, unresolved dead paths, silent fallbacks, over-engineering, and over-verbosity "
        "(never flag trust-boundary validation/auth/vault safeguards). Return ONLY compact columnar JSON with checksum `n`: "
        '{"c":["id","sev","file","line","kind","msg"],"r":[["F1","H","<path>",1,"<slug>","<clause>"]],"verify":"<cmd -> result>","n":1}.'
    ),
}
