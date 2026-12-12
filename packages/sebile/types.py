"""Serializable execution contracts shared between Sanctuary and Sebile."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

MODEL_TIERS: tuple[str, ...] = ("inherit", "local", "fast", "deep", "vision")
DEFAULT_MAX_ITERATIONS: int = 35
DEFAULT_TOKEN_BUDGET: int = 65_536
VALID_RUN_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "max_iterations", "token_budget", "cancelled"}
)


def _require_str(value: Any, field_name: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a str, got {type(value).__name__}")
    if not allow_empty and not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def _normalize_str_list(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{field_name} must be a list or tuple of strings, got {type(value).__name__}")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(value):
        if not isinstance(item, str):
            raise TypeError(f"{field_name}[{idx}] must be a str, got {type(item).__name__}")
        cleaned = item.strip()
        if not cleaned:
            raise ValueError(f"{field_name}[{idx}] must be a non-empty string")
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _require_int(value: Any, field_name: str, *, min_value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an int, got {type(value).__name__}")
    if value < min_value:
        raise ValueError(f"{field_name} must be >= {min_value}, got {value}")
    return value


def _opt(data: Mapping[str, Any], key: str, default: Any) -> Any:
    val = data.get(key, default)
    return default if val is None else val


def _parse_json_mapping(raw: str | bytes, cls_name: str) -> Mapping[str, Any]:
    if not isinstance(raw, (str, bytes)):
        raise TypeError(f"{cls_name}.from_json expects str or bytes, got {type(raw).__name__}")
    parsed = json.loads(raw)
    if not isinstance(parsed, Mapping):
        raise ValueError(f"{cls_name}.from_json expects a JSON object, got {type(parsed).__name__}")
    return parsed


@dataclass(slots=True)
class ProgramPayload:
    """Normalized Sanctuary Program specification passed to Sebile's runner."""

    id: str
    name: str = ""
    description: str = ""
    persona_prompt: str = ""
    model_tier: str = "inherit"
    allowed_tools: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    max_iterations: int = DEFAULT_MAX_ITERATIONS
    token_budget: int = DEFAULT_TOKEN_BUDGET
    requires_worktree: bool = False

    def __post_init__(self) -> None:
        raw_id = _require_str(self.id, "id", allow_empty=False).strip()
        if raw_id in (".", "..") or any(ch in raw_id for ch in ("/", "\\", "\x00")):
            raise ValueError(f"id contains invalid path characters: {self.id!r}")
        self.id = raw_id

        name = _require_str(self.name, "name").strip()
        self.name = name or self.id
        self.description = _require_str(self.description, "description")
        self.persona_prompt = _require_str(self.persona_prompt, "persona_prompt")
        self.model_tier = _require_str(self.model_tier, "model_tier", allow_empty=False).strip()
        self.allowed_tools = _normalize_str_list(self.allowed_tools, "allowed_tools")
        self.skills = _normalize_str_list(self.skills, "skills")
        self.max_iterations = _require_int(self.max_iterations, "max_iterations", min_value=1)
        self.token_budget = _require_int(self.token_budget, "token_budget", min_value=1)
        if not isinstance(self.requires_worktree, bool):
            raise TypeError(
                f"requires_worktree must be a bool, got {type(self.requires_worktree).__name__}"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this payload to a JSON-safe dictionary."""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "persona_prompt": self.persona_prompt,
            "model_tier": self.model_tier,
            "allowed_tools": list(self.allowed_tools),
            "skills": list(self.skills),
            "max_iterations": self.max_iterations,
            "token_budget": self.token_budget,
            "requires_worktree": self.requires_worktree,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProgramPayload:
        """Deserialize a ProgramPayload from a mapping, rejecting missing id or bad types."""
        if not isinstance(data, Mapping):
            raise TypeError(f"ProgramPayload.from_dict expects a Mapping, got {type(data).__name__}")
        raw_id = data.get("id")
        if raw_id is None:
            raise ValueError("ProgramPayload.from_dict requires 'id'")
        return cls(
            id=raw_id,
            name=_opt(data, "name", ""),
            description=_opt(data, "description", ""),
            persona_prompt=_opt(data, "persona_prompt", ""),
            model_tier=_opt(data, "model_tier", "inherit"),
            allowed_tools=_opt(data, "allowed_tools", []),
            skills=_opt(data, "skills", []),
            max_iterations=_opt(data, "max_iterations", DEFAULT_MAX_ITERATIONS),
            token_budget=_opt(data, "token_budget", DEFAULT_TOKEN_BUDGET),
            requires_worktree=_opt(data, "requires_worktree", False),
        )

    def to_json(self) -> str:
        """Serialize this payload to a JSON string."""
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> ProgramPayload:
        """Deserialize a ProgramPayload from a JSON object string or bytes."""
        return cls.from_dict(_parse_json_mapping(raw, cls.__name__))


@dataclass(slots=True)
class RunResult:
    """Structured outcome returned by Sebile's runner after executing a ProgramPayload."""

    status: str = "completed"
    summary: str = ""
    diff: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0
    tokens_used: int = 0
    program_id: str = ""
    error: str | None = None

    def __post_init__(self) -> None:
        status = _require_str(self.status, "status", allow_empty=False).strip()
        if status not in VALID_RUN_STATUSES:
            raise ValueError(
                f"status must be one of {sorted(VALID_RUN_STATUSES)}, got {self.status!r}"
            )
        self.status = status
        self.summary = _require_str(self.summary, "summary")
        self.diff = _require_str(self.diff, "diff")
        if not isinstance(self.tool_calls, (list, tuple)):
            raise TypeError(
                f"tool_calls must be a list or tuple of dicts, got {type(self.tool_calls).__name__}"
            )
        normalized_calls: list[dict[str, Any]] = []
        for idx, item in enumerate(self.tool_calls):
            if not isinstance(item, dict):
                raise TypeError(f"tool_calls[{idx}] must be a dict, got {type(item).__name__}")
            normalized_calls.append(dict(item))
        self.tool_calls = normalized_calls
        self.iterations = _require_int(self.iterations, "iterations", min_value=0)
        self.tokens_used = _require_int(self.tokens_used, "tokens_used", min_value=0)
        self.program_id = _require_str(self.program_id, "program_id")
        if self.error is not None and not isinstance(self.error, str):
            raise TypeError(f"error must be str or None, got {type(self.error).__name__}")

    @property
    def ok(self) -> bool:
        """Return True when the run reached completed status."""
        return self.status == "completed"

    def to_dict(self) -> dict[str, Any]:
        """Serialize this result to a JSON-safe dictionary."""
        return {
            "status": self.status,
            "summary": self.summary,
            "diff": self.diff,
            "tool_calls": [dict(item) for item in self.tool_calls],
            "iterations": self.iterations,
            "tokens_used": self.tokens_used,
            "program_id": self.program_id,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunResult:
        """Deserialize a RunResult from a mapping."""
        if not isinstance(data, Mapping):
            raise TypeError(f"RunResult.from_dict expects a Mapping, got {type(data).__name__}")
        return cls(
            status=_opt(data, "status", "completed"),
            summary=_opt(data, "summary", ""),
            diff=_opt(data, "diff", ""),
            tool_calls=_opt(data, "tool_calls", []),
            iterations=_opt(data, "iterations", 0),
            tokens_used=_opt(data, "tokens_used", 0),
            program_id=_opt(data, "program_id", ""),
            error=data.get("error"),
        )

    def to_json(self) -> str:
        """Serialize this result to a JSON string."""
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> RunResult:
        """Deserialize a RunResult from a JSON object string or bytes."""
        return cls.from_dict(_parse_json_mapping(raw, cls.__name__))
