---
name: multi-agent-workflow
title: Multi-Agent Swarm & Staged Workflows
description: Coordinate parallel or staged multi-agent software engineering using Sebile ProgramPayload workers, compact boards, and git worktrees.
triggers: [swarm, subagent, parallel, workflow, pipeline, fan out, multi-agent, researcher, implementer, verifier, worktree]
---
# Multi-Agent Swarm & Staged Workflows

Orchestrate multi-file tasks across Sebile `ProgramPayload` workers without sidecar daemons:

## 1. Subagent Roles & Energy Tiering
- **`researcher`** *(Fast Green Tier — `glm-5.3-flash`)*: Read-only investigation via narrow `search_code` and bounded `start_line`/`end_line` reads (never whole-file dumps). Fan out in parallel across independent subsystems.
- **`implementer`** *(Deep Green Tier — `glm-5.3`)*: Minimal root-code edits along the YAGNI ladder (`stdlib -> native -> repo helper -> minimum block`). Keep safety carve-outs (auth, validation, `.kdbx` vault checks, loud errors) 100% intact.
- **`verifier`** *(Fast Green Tier — `glm-5.3-flash`)*: Independent post-edit verification via single-file targeted tests and non-repeating `git diff` checks.

## 2. Staged Pipeline Pattern
1. **Track**: Create a crisp checklist with `task_tracker` before multi-step work.
2. **Explore -> Edit -> Verify**: Fan out `researcher`, synthesize root-code plan, apply minimal edits via `implementer`, then run `verifier`.
3. **Compact Coordination Board (3+ Slices)**: Maintain `data/tmp/scratch/board.md` (inside `SCRATCH_DIR`, never `packages/`) using compact JSON/ESON rows (`{"id":"...","owner":"...","files":[...],"status":"open|done"}`).
4. **Parallel Edit Isolation**: Partition strictly disjoint file sets or use temporary `git worktree` branches; merge only after `verifier` passes.

## 3. Compact Handoff Protocol
- Emit strictly minified JSON (`{"id":"...","n":1,"summary":"..."}`) or ESON (`!eson/1`) between `spawn_subagent` workers and `SebileScheduler` worktrees—zero narrative prose.
