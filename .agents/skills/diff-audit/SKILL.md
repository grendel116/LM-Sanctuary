---
name: diff-audit
description: Audit staged or targeted diffs for over-engineering, dead code, and repo boundary compliance.
---

# Diff Audit

## Purpose
Strip unnecessary code and prose before commit while keeping Sanctuary security and error boundaries intact.

## Workflow
1. **Material conditions first:** Inspect only changed hunks with narrow line reads (`start_line`/`end_line`). Never dump whole files or repeat identical `git diff` / `git status` checks.
2. **Minimum code check:** Flag speculative flags, unused helpers, wrapper indirection, or redundant abstractions that can collapse into stdlib, native constructs, or existing repo helpers.
3. **Boundary check:** Verify zero writes/caches in `packages/`, all scratch paths routed through `packages/shell/paths.py` (`SCRATCH_DIR`), and zero secrets outside `.kdbx` / Universal Archive.
4. **Safety carve-outs:** Never suggest trimming input validation, auth, `.kdbx` lock checks (`VaultLockedError` -> HTTP 503), migrations, or loud error handling.

## Output Format
- Emit a terse, numbered list (`file:line -> prune/simplify action`). Zero prose wind-up.
