# LM-Sanctuary Agent Rules

## Coding & Execution Workflow
- **Material conditions first:** Locate targets with narrow `search_code` / `findstr` and bounded line reads (`start_line`/`end_line`); never dump whole files or re-read unchanged code.
- **Bite-sized, single-line steps:** Run non-interactive single-line commands (`&&` chains), keep outputs small, and never repeat an identical `git status` or `git diff` check.
- **Delegate to subagents:** For multi-file exploration, parallel edits, or independent verification, call `spawn_subagent` (mid-turn) or `/plan` (`SebileScheduler` worktrees + `.agents/agents/*.md`) so main context stays lean. Return compact minified JSON (`id`, `n`, summary) between agents.
- **Minimum code & fail loud:** Reuse repo helpers, avoid speculative scaffolding/flags, raise located errors loudly, and verify with a targeted test.
- **Commit authorship:** Commit as the user's configured git identity only; never add AI `Co-authored-by` trailers.

## Mandatory Repo & Security Boundaries (`docs/REPO_MAP.md`)
- **`packages/` is 100% immutable source:** Zero runtime writes, logs, caches, or `.bak` files in `packages/`. Put all scratch files/logs strictly in `data/tmp/scratch/` (`SCRATCH_DIR`) and paths only in `packages/shell/paths.py`.
- **Single encrypted data manager:** All secrets, tokens, keys, chats, journals, quests, drafts, and Archive entries MUST go through Sanctuary's `.kdbx` vault / Universal Archive (`packages/shell/archive/`, `packages/shell/vault/`). Fail closed (`VaultLockedError` -> HTTP 503) when locked; never leak secrets to `.env`, `project_settings.json`, or browser IndexedDB.
- **Canonical dirs:** Built-in Programs `.agents/agents/*.md`, skills `.agents/skills/*/SKILL.md`, user Programs `data/sanctuary/programs/`.

## Git, Oasis & Testing Traps
- **Git:** Never run `git checkout -- <file>` (destroys uncommitted work). For simple commit/push requests: `git status --short`, `git add -A`, `git commit -m "..."`, `git push`—stop immediately once pushed.
- **Oasis Rust (`packages/oasis/engine`):** Cwd `packages/oasis/engine` makes `../../plugins` wrong; pass `packages/oasis/plugins/loadorder.yaml` (file path, not dir) to `forge-pack`. Always run `cargo build --workspace` (not `-p` alone) and verify `.exe` timestamps on Windows.
- **Tests:** Frontend: `node --test --test-reporter=tap tests/<pkg>/*.test.js` (never `npm.ps1`). Python: `.venv/Scripts/python.exe -m pytest <test_file> -q` (run single files if mock-DOM globals collide).
- **Oasis Engine Testing Scope:** Oasis is a general-purpose 3D game engine and builder. Tests MUST ONLY exercise engine mechanics (asset compilation, VFS/GLB loading, skeletal rigs, XPBD physics, camera/input, Rhai VM) and Oasis Builder capabilities using self-contained synthetic fixtures. Never write tests against specific plugins (`core.oesm`, `sanctuary.oesp`), characters, items, cells, or game builds.
- **Meshy 3D / Hair Pipeline Gate:** Use template-fitted flow (actor template -> hair on actor -> remove actor -> 3D -> `ingest_meshy_hair.py`). ALWAYS present draft 2D images to the user and get approval BEFORE generating 3D models.
