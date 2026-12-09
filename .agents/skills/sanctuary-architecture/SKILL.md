---
name: sanctuary-architecture
title: LM-Sanctuary Architecture & Customizations
description: Core architectural map, Root Code Focus rules, OpenAI-compatible /v1 compliance, and skill/subagent conventions for LM-Sanctuary.
---
# LM-Sanctuary Architecture Guide

## Key Subsystems
- **Workspace Layout**: `packages/{shell,sanctuary,browser,fediverse,oasis}/` (pure source; Vite builds web assets to `dist/web/`), `data/{vault,sanctuary,browser,oasis}/` (gitignored runtime state, KDBX vault, models, profiles, compiled `world.opak`), and `tests/{mocks,shell,sanctuary,browser,fediverse,oasis}/`.
- **3-Gear Continuum**:
  - Gear 1 (Local GGUF): `packages/sanctuary/runners/runner.py` + `packages/sanctuary/adapters/history_adapters.py`
  - Gear 2 (Cloud `/v1` Endpoint): `packages/sanctuary/core/v1_client.py` + `packages/sanctuary/core/transmission.py` (`websearch`, `scrape_markdown`, `convert_document`, `rerank`, `sync_skill`, `chat_completion`) + `consult_cloud` in `packages/sanctuary/tools/tools.py`
  - Gear 3 (In-Process OpenHands + Git Bash Coding): `packages/sanctuary/core/openhands_harness.py` (`GitBashTerminalTool`, `FileEditorTool`, `GrepTool`, `GlobTool`, `OasisBodyTool`, `LLMSummarizingCondenser`, `stuck_detection=True`, subagents)
- **Oasis 3D Engine & Oasis Builder (`packages/oasis/`)**:
  - Rust workspace (`packages/oasis/engine/crates/{oasis-core,forge-pack,oasis-sim,oasis-mcp,oasis-game}`), YAML plugin stack (`packages/oasis/plugins/{core.oesm,sanctuary.oesp,shader_preset.oesl,staging.oesl}`), Oasis Builder routes (`packages/oasis/routes/oasis.py`), deterministic CLI (`packages/oasis/cli.py`), and Oasis Builder WebGPU UI (`packages/oasis/web/`). Forms sent via **Send to Program** arrive as `[Shared Oasis Form: ...]` cards (`network: 'oasis'`). Run `python -m oasis.cli inspect --form "<ns:id>"` / `list-forms` via `terminal` and load `invoke_skill(name="oasis-engine")` or `invoke_skill(name="oasis-modeling")` when working on Oasis Forms, 3D models, animations, plugins, or Rust engine crates.
- **Skills & Subagents**:
  - Assistant skills (`packages/sanctuary/core/skills/*/SKILL.md`): Indexed by `packages/sanctuary/core/skill_retriever.py` and synced lazily to `/v1/skills` when supported. Must keep `name` (`[a-z0-9-_]`), `title`, and `description` (`<= 500` chars).
  - Engineering skills (`.agents/skills/*/SKILL.md`) & custom subagents (`.agents/agents/*.md`): Auto-loaded by OpenHands `AgentContext(load_project_skills=True)`.
- **Frontend (`packages/*/web/`) & Tests (`tests/`)**:
  - ES modules using `#shell/*`, `#sanctuary/*`, `#browser/*`, `#fediverse/*` subpath imports (Vite-bundled into `dist/web/` via `node scripts/buildWeb.js`): `packages/shell/web/app/_layout.js`, `packages/browser/web/app/browser.js`, `packages/fediverse/web/app/feed.js`, `packages/sanctuary/web/app/programThread.js`, etc.
  - Embedded Gecko desktop browser host & web UI: `packages/browser/gecko/chrome/browser/components/sanctuary/SanctuaryWindowHost.sys.mjs` (native Gecko chrome/tabs/downloads) and `packages/browser/web/app/browser.js` (Sanctuary browser pane; Gecko artifacts in `dist/browser/` — repack `omni.ja` with `.venv/Scripts/python.exe packages/browser/gecko/bootstrap_gecko.py --rebrand-dist dist/browser/lm-sanctuary` and clear `data/browser/gecko_profile/startupCache`).
  - Backend Flask entrypoints & Blueprints: `packages/shell/app.py`, `packages/shell/routes/keepassxc.py`, `packages/sanctuary/routes/`, `packages/browser/routes/browser_vault.py`, `packages/fediverse/routes/`.
  - Verify backend changes with `.venv/Scripts/python.exe tests/<pkg>/test_*.py` (or `.venv/bin/python` on Linux) and frontend changes with `node --test tests/<pkg>/*.test.js`.
