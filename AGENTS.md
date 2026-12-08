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

2. **No financial building:** use-value over volume. Resolve the root
   contradiction, not the symptom. Every change names what it REPLACES and what
   it DELETES; adding a path must remove the old one, leaving no wasted
   contradiction behind. Fallbacks exist only as diagnosis.

3. **Minimum code:** stop at the first rung that holds (delete the need → reuse
   repo helper → stdlib → language native → installed dependency → one line →
   minimum block). One concept, one entry point; prefer a shrinking diff. Mark
   deliberate ceilings with `shortcut: <limit>; <revisit trigger>`.

4. **Lifetime first:** state who calls it and which inputs are guaranteed or
   rejected. No scaffolding, unfinished work, parallel v1/v2, or flags without a removal
   date.

5. **Regex:** only for closed grammars, pinned by a test. Open or messy input is
   parsed structurally or rejected loudly—never absorbed by regex.

6. **Fail loud, verify in practice:** raise a located error; silent recovery is
   a bug. Never cut trust-boundary validation, error handling, auth/secrets/vault
   security, accessibility, user-facing visual craft, public API names, or a
   runnable verification check.

7. **Economy of language:** answer directly, no wind-up or hedging; keep
   identifiers, paths, commands, and errors exact; never abbreviate prose words.
   Step up explanation depth for `why`/`how`/design questions or subtle bugs.
   Name anything skipped in one closing line.

8. **Dense handoffs:** agent-to-agent payloads use compact minified/columnar
   JSON keyed by stable `id` with count `n`—never prose tours.

## Honey Modes & Mechanics
Apply reflexively; default `full` (user can pin `honey lite|full|ultra`; step up—never down—when brevity risks a bug or extra round-trip).
- **lite** (`explain`, `how/why`, design/tradeoffs): full explanation; minimum code still applies.
- **full** (build/fix/refactor, default): terse fragments/lists; answer first.
- **ultra** (`just/quick/one-liner`, trivial): answer-only + one line naming the main edge case.
- **Bulk:** generate N similar files/cases with a small script instead of typing them out.
- **Subagents (Lever 3):** minified/columnar JSON (`{"c":[...],"r":[...],"n":N}`); aggregate/sort/count in code; keep auth/money/migrations/deletes explicit.
- **Input (Lever 3b):** grep declarations/outlines before reading bodies.
- **Loops:** pace `<270s` (warm cache) or `≥1200s` (amortized miss)—never `~300s`; short-circuit unchanged ticks; stop once the exit condition holds.
</rules>


# LM-Sanctuary Agent Context

## Recovery precedent (2026-11-23)
- `git checkout -- <file>` destroys uncommitted work; the repo routinely carries large uncommitted deltas, so never use it for baseline test comparisons. Re-test by other means (isolate one file) instead.
- Phantom ` M` flags: `git status` can list files as modified from stale stat-cache timestamps even when content matches HEAD. If `git diff` is empty, the edits are likely already committed — re-run status and check `git log` before assuming loss or hunting a "revert". (2026-12-06: three files flagged, clean one call later; work was already in ff7c567, pushed.)
- If `packages/sanctuary/web/app/programThread.js` is ever corrupted again: the Firefox cache2 profile at `data/browser/gecko_profile/cache2/entries/` holds full-size copies of served JS/assets (body at byte 0, length encoded in the ETag). Same trick works for `data/browser/webview_data/EBWebView/Default/Service Worker/CacheStorage/**`.

## Oasis Engine (Rust workspace, 2026-12-05)
- **Path trap from engine cwd:** `cd packages/oasis/engine` then `../../plugins` resolves to `packages/plugins` (nonexistent junk tree that forge-pack/asset generators will happily CREATE with mkdir). Real plugin dir is `packages/oasis/plugins` → use `../../oasis/plugins`. Same trap when the shell cwd persists across turns — check `find packages/oasis -name loadorder.yaml` before running forge-pack. forge-pack subcommands: `validate|build|inspect|init-assets <path-to-loadorder.yaml>` (no genmesh). Pass the **file path** `packages/oasis/plugins/loadorder.yaml`, not the plugin dir — passing the dir raises a misleading `E_LOADORDER_IO: Access is denied (os error 5)`.
- **Always build `cargo build --workspace`** inside `packages/oasis/engine`. Partial builds (`-p oasis-game` only) leave `oasis-sim.exe` / `forge-pack.exe` stale on old record enums; the headless smoke then fails with misleading `.opak` parse errors like `unknown variant 'display_mount'` at `data/oasis/world.opak`. The world file is fine — the binary is stale.
- In-game chat chain (`crates/oasis-game/src/behavior.rs` -> POST `/api/oasis/slm/decide` -> `packages/oasis/slm_sidecar.py`): diagnose from both ends with the live probe `curl -s -m 30 -X POST http://127.0.0.1:5000/api/oasis/slm/decide -H "Content-Type: application/json" -d '{"actor_id":"sebile_01","card_id":"sebile",...,"trigger":"player_chat","player_message":"..."}'`. `_resolve_active_chat_endpoint()` tries sidecar :8082, then :8080/:1234 llama-servers; "no response in-game" with all endpoints down was masked because `offline_notice` was suppressed for `player_chat` (fixed 2026-12-05: notice now shown for talk_open AND player_chat).
- Windows locks a running exe: if relinking `oasis-game.exe` is refused, the player has it open (check PID); the on-disk file stays current until they close the game. Verify freshness by timestamps, not by build success.
- Sandbox HUD layout (`crates/oasis-game/src/tween_ui.rs`): MP/SP/HP bars stack at bottom-left anchored to `qb_x=20.0, qb_y=sh-52.0` — do not move them. The [Q] overlay (`MenuScreen::QuickFavorites`, `render_quick_overlay`) is four slot lines only (`[1]`–`[4]`), floats 8px above the MP bar, and reuses `append_resource_bars` so the bars stay visible behind it. Static quick-slot cards in `append_sandbox_hud` were deleted; bindings are made in Bag/Social via keys 1-4.
- Story height is `NAV_PLANE_HEIGHT_M = 3.0` (`crates/oasis-sim/src/navigation.rs`). Every JS mirror in `packages/oasis/web/renderer/webgpuViewport.js` multiplies `activePlane * 3.0` (grid L343, wireframe L356, ref filter L894, per-ref cull L901, drop-ray L1159, drop-y L1164) — grep `activePlane.*\* 2.0` to catch drift. `sample_surface_height` reads all entities immutably: inside a `iter_mut()` player borrow, sample on an immutable position snapshot and write Y in a second short borrow (`game_state.rs` ~L3026 pattern).

## Tests
- Frontend: `node --test tests/shell/*.test.js tests/sanctuary/*.test.js tests/browser/*.test.js tests/fediverse/*.test.js tests/oasis/*.test.js` (npm.ps1 is blocked by execution policy; invoke `node --test` or `npm.cmd` directly).
- Oasis backend & Rust workspace: `.venv/Scripts/python.exe -m unittest tests/oasis/test_oasis_routes.py` and `cargo test --workspace` inside `packages/oasis/engine` (`packages/oasis/plugins/staging.oesl` holds user Oasis Builder overrides — preserve it).
- Use `--test-reporter=tap` when parsing results; default reporter symbols can garble under console encoding.
- Some suites fail on mock-DOM globals when run in parallel; rerun a single file for isolation.

## Program chat composer (`packages/sanctuary/web/app/programThread.js`)
- Attachment state lifecycle: `attachedMediaPath` / `attachedMime` / `attachedFilename` (+ `attachedSharedPost`) → `submitTurn()` forwards as `media_path` / `image_mime` to POST `/chat`; offline turns go through `enqueueTurn` (outboxModel accepts `mediaPath` or raw `imageData`).
- Image capture paths: file input (`change`) and clipboard paste (`paste` listener) both converge on `/upload_media` (multipart FormData via `uploadSanctuaryMedia`), returning `{ file_path: '/images/uploads/...' }`.
- Backend consumes `image_data` (base64 string) + `image_mime` directly in `packages/sanctuary/routes/chat.py` → `history_adapters.py` builds `data:{mime};base64,{data}` URLs.

## Sensitive Data & Vault Security Rule (Mandatory)
- **Put all sensitive data in the vault**: All credentials, social OAuth/session tokens, API keys (`GREENPT_API_KEY`, etc.), private bookmarks, post drafts, chat session histories (`sessions/*.json`), personal journals (`journals.json`), quests (`quest_log.json`), and private databank documents (`databank.json`) MUST be stored encrypted via Sanctuary's vault (`packages/shell/vault/keepassxc_client.py` / `social_vault.py` / `packages/sanctuary/utils/session_data.py`).
- **No plaintext fallback or cache leaks**: Never store secrets in `.env` or `project_settings.json` when the `.kdbx` vault is active, never cache plaintext chat/journal/secret data in browser IndexedDB (`packages/shell/web/storage/nativeStore.js`) when `.kdbx` mode is enabled, and always fail closed (`VaultLockedError` -> HTTP `503 {"locked": true}`, empty chat view with disabled composer, and disabled/grayed-out social post actions) until the vault is unlocked.
## Zero-Cost Mode (Budget $0)
When the API budget is $0, the harness shifts to a "Zero-Cost Loop" to maximize local execution and minimize context retrieval.

1.  **Direct Execution**: Skip the "plan then execute" separation. Execute terminal commands directly.
2.  **Output-Driven Verification**: Only read `stdout`/`stderr` of commands. If a command fails, fix the specific error (e.g., syntax, undefined name) based on the output. Do not re-read source files unless the error is a syntax error or undefined name.
3.  **Atomic Push**: Combine `git add .`, `git commit -m "..."`, and `git push` into a single shell chain to reduce turns.
4.  **Compaction Intervals**: Increase the frequency of context compaction/summary to keep the work within the context window and retrievable for re-evaluation.

