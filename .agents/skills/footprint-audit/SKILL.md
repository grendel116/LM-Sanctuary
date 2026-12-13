---
name: footprint-audit
title: Token & Energy Footprint Audit
description: Estimate session token savings, tier routing efficiency, and compute footprint across Fast Green Tier and Deep Green Tier workflows.
triggers: [footprint, eco, token audit, energy, green tier, context budget, token savings, efficiency]
---
# SKILL: Token & Energy Footprint Audit

Measure context leanness, tier routing, and code/prose compression without bloating stdout or touching `packages/`.

## 1. Audit Metrics
1. **Context & Read Hygiene:** Verify targets were located via narrow `search_code` and bounded `start_line`/`end_line` reads rather than full-file dumps or repeated `git status` / `git diff` calls.
2. **Tier Routing Check:** Confirm read-only scans and verification routed to **`Fast Green Tier` (`glm-5.3-flash`)** while root-code edits stayed on **`Deep Green Tier` (`glm-5.3`)**.
3. **Compression Yield:** Estimate tokens avoided via YAGNI code pruning, answer-first prose, and minified JSON (`{"id","n","summary"}`) or ESON (`!eson/1`) subagent handoffs.
4. **Safety Intact:** Confirm zero compression of `.kdbx` vault checks, auth, input validation, or loud error paths.

## 2. Output Format
Emit **only** a compact summary table followed by at most two actionable bullets (zero prose preamble):

| Metric | Estimate / Status |
| :--- | :--- |
| **Est. Tokens Saved** | `~X tokens` (prose + pruned diff + bounded reads) |
| **Tier Routing** | `Fast Green` (read/verify) / `Deep Green` (edit) |
| **Relative Footprint** | `Low` / `Moderate` / `High` (vs. full-file baseline) |
| **Boundary Compliance** | `Pass` (`packages/` untouched, `SCRATCH_DIR` only) |
