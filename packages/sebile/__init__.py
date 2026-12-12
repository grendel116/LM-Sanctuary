"""Sebile: stateless client/harness that runs Sanctuary Programs and ACP requests over `shell.v1_client`.

See docs/REPO_MAP.md (packages/sebile/).
"""

import importlib

from sebile.skill_retriever import (
    load_agents_md,
    resolve_program_context,
    resolve_program_skills,
)
from sebile.types import ProgramPayload, RunResult

__all__ = [
    "ProgramPayload",
    "RunResult",
    "ScheduleResult",
    "SebileACPServer",
    "SebileScheduler",
    "SubtaskOutcome",
    "SubtaskSpec",
    "WorktreeMergeError",
    "WorktreeSandbox",
    "acp_server",
    "cancel_all_program_sessions",
    "cancel_program_session",
    "close_active_worktrees",
    "load_agents_md",
    "promote_artifact",
    "read_artifact",
    "resolve_program_context",
    "resolve_program_skills",
    "rollback_cancelled_session",
    "rollback_worktree_merge",
    "run_program",
    "steer_active_run",
    "write_artifact",
]

_RUNNER_LAZY_EXPORTS = frozenset({
    "cancel_all_program_sessions",
    "cancel_program_session",
    "rollback_cancelled_session",
    "run_program",
    "steer_active_run",
})

_WORKTREE_LAZY_EXPORTS = frozenset({
    "WorktreeMergeError",
    "WorktreeSandbox",
    "close_active_worktrees",
    "rollback_worktree_merge",
})

_ARTIFACT_LAZY_EXPORTS = frozenset({
    "promote_artifact",
    "read_artifact",
    "write_artifact",
})

_SCHEDULER_LAZY_EXPORTS = frozenset({
    "ScheduleResult",
    "SebileScheduler",
    "SubtaskOutcome",
    "SubtaskSpec",
})

_ACP_LAZY_EXPORTS = frozenset({
    "SebileACPServer",
})


def __getattr__(name: str):
    if name == "acp_server":
        return importlib.import_module("sebile.acp_server")
    if name in _ACP_LAZY_EXPORTS:
        mod = importlib.import_module("sebile.acp_server")
        return getattr(mod, name)
    if name in _RUNNER_LAZY_EXPORTS:
        mod = importlib.import_module("sebile.runner")
        return getattr(mod, name)
    if name in _WORKTREE_LAZY_EXPORTS:
        mod = importlib.import_module("sebile.worktrees")
        return getattr(mod, name)
    if name in _ARTIFACT_LAZY_EXPORTS:
        mod = importlib.import_module("sebile.artifacts")
        return getattr(mod, name)
    if name in _SCHEDULER_LAZY_EXPORTS:
        mod = importlib.import_module("sebile.scheduler")
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
