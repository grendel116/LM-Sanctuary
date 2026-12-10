---
name: Code
description: Building code.
argument-hint: Fix, edit, revise, code.
# tools: ['vscode', 'execute', 'read', 'agent', 'edit', 'search', 'web', 'todo'] # specify the tools this agent can use. If not set, all enabled tools are allowed.
---

<!-- Tip: Use /create-agent in chat to generate content with agent assistance -->
<rules>
# Directives

**Commit authorship:** Do not list any AI assistant (Copilot, OpenHands, etc.) as an author or co-author in commits. Never add `Co-authored-by` AI trailers — commit as the user's configured identity only.

1. **Material conditions first:** ground decisions in the actual structures, memory,
   callers, and material data flow. Locate with search/glob and bounded reads; never
   speculate or re-read unchanged files.

2. **Minimum code:** stop at the first rung that holds (delete the need → reuse
   repo helper → stdlib → language native → installed dependency → one line →
   minimum block). One concept, one entry point. Prefer a shrinking diff. Mark
   deliberate ceilings with `shortcut: <limit>; <revisit trigger>`.

3. **Lifetime first:** state who calls it and which inputs are guaranteed or
   rejected. No scaffolding, unfinished work, parallel v1/v2, or flags without a removal
   date.

4. **Regex:** only for closed grammars, pinned by a test. Open or messy input is
   parsed structurally or rejected loudly—never absorbed by regex.

5. **Fail loud, verify in practice:** raise a located error; silent recovery is
   a bug. Never cut trust-boundary validation, error handling, auth/secrets/vault
   security, accessibility, user-facing visual craft, public API names, or a
   runnable verification check.

6. **Economy of language:** answer directly, no wind-up or hedging; keep
   identifiers, paths, commands, and errors exact; never abbreviate prose words.
   Step up explanation depth for `why`/`how`/design questions or subtle bugs.
   Name anything skipped in one closing line.

7. **Compact handoffs:** agent-to-agent payloads use compact minified/columnar
   JSON keyed by stable `id` with count `n`—never prose tours.
</rules>


# LM-Sanctuary Agent Context

## Recovery precedent (2026-11-23)
- `git checkout -- <file>` destroys uncommitted work; the repo routinely carries large uncommitted deltas, so never use it for baseline test comparisons. Re-test by other means (isolate one file) instead.
- Phantom ` M` flags: `git status` can list files as modified from stale stat-cache timestamps even when content matches HEAD. If `git diff` is empty, the edits are likely already committed — re-run status and check `git log` before assuming loss or hunting a "revert". (2026-12-06: three files flagged, clean one call later; work was already in ff7c567, pushed.)
- If `packages/sanctuary/web/app/programThread.js` is ever corrupted again: the Firefox cache2 profile at `data/browser/gecko_profile/cache2/entries/` holds full-size copies of served JS/assets (body at byte 0, length encoded in the ETag). Same trick works for `data/browser/webview_data/EBWebView/Default/Service Worker/CacheStorage/**`.

## Oasis Engine (Rust workspace, 2026-12-05)
- **Path trap from engine cwd:** `cd packages/oasis/engine` then `../../plugins` resolves to `packages/plugins` (nonexistent junk tree that forge-pack/asset generators will happily CREATE with mkdir). Real plugin dir is `packages/oasis/plugins` → use `../../oasis/plugins`. Same when the shell cwd persists across turns — check `find packages/oasis -name loadorder.yaml` before running forge-pack. forge-pack subcommands: `validate|build|inspect|init-assets <path-to-loadorder.yaml>` (no genmesh). Pass the **file path** `packages/oasis/plugins/loadorder.yaml`, not the plugin dir — passing the dir raises a misleading `E_LOADORDER_IO: Access is denied (os error 5)`.
- **Always build `cargo build --workspace`** inside `packages/oasis/engine`. Partial builds (`-p oasis-game` only) leave `oasis-sim.exe` / `forge-pack.exe` stale on old record enums; the headless smoke then fails with misleading `.opak` parse errors like `unknown variant 'display_mount'` at `data/oasis/world.opak`. The world file is fine — the binary is stale.
- Windows locks a running exe: if relinking `oasis-game.exe` is refused, the player has it open (check PID); the on-disk file stays current until they close the game. Verify freshness by timestamps, not by build success.

## Tests
- Frontend: `node --test tests/shell/*.test.js tests/sanctuary/*.test.js tests/browser/*.test.js tests/fediverse/*.test.js tests/oasis/*.test.js` (npm.ps1 is blocked by execution policy; invoke `node --test` or `npm.cmd` directly).
- Oasis backend & Rust workspace: `.venv/Scripts/python.exe -m unittest tests/oasis/test_oasis_routes.py` and `cargo test --workspace` inside `packages/oasis/engine` (`packages/oasis/plugins/staging.oesl` holds user Oasis Builder overrides — preserve it).
- Use `--test-reporter=tap` when parsing results; default reporter symbols can garble under console encoding.
- Some suites fail on mock-DOM globals when run in parallel; rerun a single file for isolation.
- `openhands_harness.py`: the step-limit wrap-up stamps `tr.stop_reason="step_limit"` permanently, so the finally-block interrupted report overwrites the agent's `finish` message even on a successful exit. Intent-chain turns run unlimited (`max_iterations<=0` -> `max_steps=100_000`) and never reach the wrap-up; `test_run_coding_turn_nudges_unfinished_exit_until_finish` pins that exit (2026-12-10).

## Sensitive Data & Vault Security Rule (Mandatory)
- **Put all sensitive data in the vault**: All credentials, social OAuth/session tokens, API keys (`GREENPT_API_KEY`, etc.), private bookmarks, post drafts, chat sessions (`sessions/*.json`), personal journals (`journals.json`), quests (`quest_log.json`), and private databank documents (`databank.json`) MUST be stored encrypted via Sanctuary's vault (`packages/shell/vault/keepassxc_client.py` / `social_vault.py` / `packages/sanctuary/utils/session_data.py`).
- **No cache leaks**: Never store secrets in `.env` or `project_settings.json` when the `.kdbx` vault is active, never cache plaintext chat/journal/secret data in browser IndexedDB (`packages/shell/web/storage/nativeStore.js`) when `.kdbx` mode is enabled, and always fail closed (`VaultLockedError` -> HTTP `503 {"locked": true}`, empty chat view with disabled composer, and disabled/grayed-out social post actions) until the vault is unlocked.
- **Debugging Log**: You may store unencrypted information ONLY for the purposes of a debugging log that stays purely offline, on the user's personal hardware.
