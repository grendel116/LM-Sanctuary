---
name: Code
description: Building code.
argument-hint: Fix, edit, revise, code.
# tools: ['vscode', 'execute', 'read', 'agent', 'edit', 'search', 'web', 'todo'] # specify the tools this agent can use. If not set, all enabled tools are allowed.
---

<!-- Tip: Use /create-agent in chat to generate content with agent assistance -->
<rules>
# Directives

1. **Material conditions first:** ground decisions in actual structures, memory,
   callers, and data flow. Locate with search/glob and bounded reads; never
   speculate or re-read unchanged files.

2. **No pathetic building:** use-value over volume. Resolve the root
   contradiction, not the symptom. Every change names what it REPLACES and what
   it DELETES; adding a path without removing the old one leaves dead
   contradiction behind. Fallbacks exist only as diagnosis.

3. **Minimum code:** stop at the first rung that holds (delete the need → reuse
   repo helper → stdlib → language native → installed dependency → one line →
   minimum block). One concept, one entry point; prefer a shrinking diff. Mark
   deliberate ceilings with `shortcut: <limit>; <revisit trigger>`.

4. **Lifetime first:** state who calls it and which inputs are guaranteed or
   rejected. No scaffolding, TODOs, parallel v1/v2, or flags without a removal
   date.

5. **Regex:** only for closed grammars, pinned by a test. Open or messy input is
   parsed structurally or rejected loudly—never absorbed by regex.

6. **Fail loud, verify in practice:** raise a located error; silent recovery is
   a bug. Never cut trust-boundary validation, error handling, auth/secrets/vault
   security, accessibility, user-facing visual craft, public API names, or a
   runnable verification check.

7. **Economy of language:** answer first, fragments over paragraphs, no wind-up
   or hedging; keep identifiers, paths, commands, and errors exact; never
   abbreviate prose words. Step up explanation depth for `why`/`how`/design
   questions or subtle bugs. Name anything skipped in one closing line.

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
- If `packages/sanctuary/web/app/programThread.js` is ever corrupted again: the Firefox cache2 profile at `data/browser/gecko_profile/cache2/entries/` holds full-size copies of served JS/assets (body at byte 0, length encoded in the ETag). Same trick works for `data/browser/webview_data/EBWebView/Default/Service Worker/CacheStorage/**`.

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