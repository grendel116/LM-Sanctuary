# LM-Sanctuary Architecture

`LM-Sanctuary` combines a 3-column Fediverse/Matrix client, an embedded Gecko browser host, Universal Archive, a local-first AI assistant node, the **Sebile** multi-worker agent/ACP v2 harness, and the **Oasis 3D Engine & Oasis Builder**. Source lives in six packages under `packages/` (`shell`, `sebile`, `sanctuary`, `browser`, `fediverse`, `oasis`) plus shared Markdown Programs/Skills in `.agents/`. Runtime state, vaults, models, and tmp worktrees live under `data/`, compiled Vite & Gecko outputs live in `dist/`, and consolidated suites live in `tests/`. Desktop launches (`packages/shell/desktop.py` / `packages/shell/app.py`), standalone PWA hosting, and Capacitor Android packaging (`capacitor.config.ts`) all serve the same Vite-compiled `dist/web/` bundle.

## 1. Repository Layout (`packages/`, `.agents/`, `data/`, `dist/`, `tests/`)

- **`packages/shell/` — Kernel, Module Socket Host, 3-Column App Shell, Universal Archive & Shared `/v1` Client:**
  - `packages/shell/{paths.py, modules.py, v1_client.py, app.py, desktop.py, setup_env.py}`, `templates/splash.html`
  - `packages/shell/archive/` (`schema.py`, `vault_store.py`, `graph.py`, `adapters.py`, `crdt_sync.py`, `tiler.py`, `routes.py`)
  - `packages/shell/vault/` (`keepassxc_client.py`, `social_vault.py`) & `packages/shell/routes/keepassxc.py`
  - `packages/shell/web/` — `kernel/{moduleRegistry,paneHost,installedModulesManifest,bootstrapModules}.js`, `state/{store,connectionStore,vaultStore}.js`, `queries/{nodeTransport,archiveClient,linkPreview,fetch/}`, `core/sanitizeHtml.js`, `components/{SanctuaryDialog,VaultUnlockModal,SettingsModal,KeyBoxModal,UserModal,MediaLightbox,SearchSuggestions,OfflineNotice,PullToRefresh,ui/}.js`, `app/{_layout,archive}.js`
- **`packages/sebile/` — Clean-Room Agent Harness & ACP v2 Control Plane:**
  - `packages/sebile/{__init__.py, types.py, output_compaction.py, skill_retriever.py, tools.py, runner.py, worktrees.py, artifacts.py, scheduler.py, acp_server.py}`
  - Launches headless/editor ACP v2 sessions via `python -m packages.sebile.acp_server` (`stdio` NDJSON / `Content-Length` and loopback WebSocket).
- **`packages/sanctuary/` — Sanctuary Programs, Personas, Media & Archive Projections:**
  - `packages/sanctuary/{state.py, adapters/, core/, models/, routes/, runners/local_server.py, skills/, tools/, utils/, variables/}` (`assets/programs/sebile/` for immutable defaults)
  - `packages/sanctuary/web/` — `app/programThread.js`, `assets/css/sanctuary.css`, `components/`, `queries/sanctuary.js`, `state/{connection,outboxModel,sessionModel,types}.js`
- **`packages/browser/` — Embedded Gecko Desktop Host & Browser Workspace:**
  - `packages/browser/routes/browser_vault.py` & `packages/browser/gecko/` (`bootstrap_gecko.py`, `branding/`, `chrome/`, `packaging/`, `patches/`)
  - `packages/browser/web/` — `adapters/browserBridge.js`, `app/browser.js`, `core/urlPrivacy.js`, `state/browserStore.js`
- **`packages/fediverse/` — Modular Fediverse / ActivityPub (`FeedModule`) & Activity:**
  - `packages/fediverse/services/` (`instance_source.py` FediDB commons cache + overrides, `activitypub_feed.py` server-to-server ActivityPub/Fediverse fetcher)
  - `packages/fediverse/routes/` (`fediverse_commons.py`, `social_accounts.py`, `social_bridge.py`, `social_drafts.py`, `social_linked_posts.py`)
  - `packages/fediverse/web/` — `feedModule.js`, `module.js`, `adapters/`, `app/`, `components/`, `core/`, `queries/`, `state/`
- **`packages/messages/` — Unified Messages Hub (`MessagesModule`) & Self-Hosted Email:**
  - `packages/messages/services/` (`stalwart_admin.py` Stalwart Management API provisioning, `identity_anchor.py` email-anchored federated identity mapping, `mail_client.py` IMAP/SMTP threading + encrypted cache)
  - `packages/messages/routes/mail.py` (`/api/messages/*`) & `packages/messages/web/` (`module.js`, `app/messagesHub.js`, `components/{EmailOnboardingCard,EmailComposerModal}.js`, `queries/mailClient.js`)
  - `deploy/mail/` — Self-hosted Stalwart Mail Server Docker Compose stack, `stalwart.toml`, and DNS/TLS checklist
- **`packages/oasis/` — Oasis 3D Engine & Oasis Builder:**
  - `packages/oasis/engine/crates/` (`oasis-core`, `forge-pack`, `oasis-sim`, `oasis-mcp`, `oasis-game`)
  - `packages/oasis/plugins/` (`loadorder.yaml`, `core.oesm`, `sanctuary.oesp`)
  - `packages/oasis/{routes/oasis.py, anim_io.py, cli.py, forge3d.py, modeling_bridge.py, record_io.py, slm_sidecar.py}` & `packages/oasis/web/` (`app/oasis.js`, `panels/`, `renderer/`, `state/oasisStore.js`)
- **`.agents/`, `data/`, `dist/`, `android/`, `scripts/`, `tests/`:**
  - `.agents/{agents,skills}/` — Single source for built-in `.md` worker Programs and `SKILL.md` skills
  - `data/{vault,sanctuary,browser,oasis,tmp}/` — gitignored runtime vaults (`sanctuary.kdbx`, `archive.sqlite3`, `accounts.sqlite3`), model weights, ComfyUI `comfy/{custom_nodes,input,output}`, `llama-bin`, compiled `world.opak`, logs, certs, Gecko/WebView2 profiles, and disposable `tmp/{scratch,artifacts,worktrees}`
  - Coding metrics and debug run traces are written to `data/sanctuary/logs/sanctuary_harness.log`. Debug entries (`kind: debug_run`) carry error traces, including prompts, tool arguments, the working model's final response, and the same factual result shown to the user, alongside the plain run summaries in the same file. Keep these private logs off shared or synced storage. Windows trace directories are restricted to the current account and require a local fixed drive.
  - `dist/{web,browser}/` — gitignored Vite web bundle (`npm.cmd run build`) and packaged Gecko desktop binaries
  - `capacitor.config.ts` (`webDir: 'dist/web'`), `android/`, `scripts/{buildWeb.js, buildAndroid.js, clean_workspace.py, verify.py}`, `tests/` (unit/integration suites)

## 2. 3-Column Shell, Single Social Stack & Client-Side Vault

1. **Instant Boot & Persistent Assistant Dock**:
   - `packages/shell/web/app/_layout.js` boots directly into the shell without waiting on `sanctuary/`.
   - Desktop renders a 68px left icon rail (`Home`, `Search`, `Messages`, `Activity`, `User`, `Settings`, and bottom `+` Compose), a hairline center social column (`feed.js` with inline `"What's new?"` bar, `search.js`, `messages.js` with `Direct | Programs`, `activity.js`), and a permanently mounted right Sanctuary dock (`programThread.js`) so social browsing never interrupts AI turns, media streaming, or voice calls.
   - Mobile displays a 5-tab bottom bar (`Home`, `Search`, `Messages`, `Activity`, `Sanctuary`) with compact top-bar triggers for `User`, `Settings`, and `+` Compose.
2. **Protocols & Organic Composer (Single Source of Truth in `web/`)**:
   - All social protocols (**ActivityPub** via FediDB commons + OAuth2/REST, and **Matrix** for DMs/spaces) and social state live in `packages/fediverse/` and register cleanly with the shell module registry (`FeedModule`).
   - Top-level posts from `composeModal.js` or `feed.js`'s inline bar publish organically across all signed-in accounts without per-post toggles, while replies target the post's origin network.
3. **Encrypted Social Vault & Zero AI Social Dispatch**:
   - Clients keep social credentials in their local vault when secure storage is available: Android uses `AndroidKeyStore`; secure browser origins and desktop WebView2 use encrypted storage when unlocked (`packages/shell/web/storage/nativeStore.js` never caches plaintext chat/secret data when `.kdbx` mode is enabled). On Tailscale HTTP browser origins, synced credentials stay in memory and are reloaded from the server after each app load.
   - Clients sync account metadata and tokens through `/api/social/accounts`; the server encrypts account metadata, tokens, Archive entries (`data/vault/archive.sqlite3`), and social credentials (`data/vault/accounts.sqlite3`) via `packages/shell/vault/keepassxc_client.py` and `social_vault.py`, failing closed (`VaultLockedError` -> HTTP `503`) until unlocked.
   - Saved post drafts merge with `/api/social/drafts` across devices, including server-side deletion tombstones, encrypted in the vault DB.
   - Cross-post ID mappings merge through `/api/social/linked-posts` and are encrypted in the same database. If local mappings are missing, the client scans connected own-post histories and restores only unique exact-text matches within ten minutes; ambiguous posts remain unlinked.
   - Ordinary LAN clients must connect over HTTPS; cleartext HTTP is limited to loopback or Tailscale peers (whose traffic is carried in Tailscale's encrypted tunnel). Configure `USE_HTTPS`, `SSL_CERT`, and `SSL_KEY` for ordinary LAN access.
   - The server-side vault only synchronizes credentials; AI Programs still receive no social credentials and have no social publishing or timeline-reading tools.
   - When `connectionStore.get().mode === 'online'`, `packages/shell/web/queries/nodeTransport.js` (`requestSocialBridge`) may call the stateless endpoints in `packages/fediverse/routes/social_bridge.py` (`POST /api/social/link-preview`, `POST /api/social/translate`, `POST /api/social/feed/semantic-score`), always falling back silently on failure or offline mode.
4. **Known Storage & Hosting Limitations**:
   - Browser/WebView2 IndexedDB is origin-scoped: if desktop port `5000` is occupied at startup and `desktop.py` picks a different port, previously stored accounts will appear absent until port `5000` is used again.
   - A publicly hosted `https://` webapp requires any remote Sanctuary node origin to be reachable over `https://` and explicitly listed in `SANCTUARY_ALLOWED_ORIGINS`.

## 3. User-Bubble Share-to-Fediverse Flow

On Program threads (`web/app/programThread.js` + `web/components/sanctuary/MessageRow.js`):
- Program bubbles (`role === 'program'`) render `.speak-btn` (Kokoro TTS / Web Speech fallback) in the 4th trailing `.message-actions` slot.
- User bubbles (`role === 'user'`) render `FediverseShareButton.js` (`.action-icon-btn.fediverse-share-btn`) in that same 4th trailing slot, calling `prefillFromUserBubble()` in `web/state/composeStore.js` and opening `web/app/composeModal.js` with the user's raw draft text and turn media ready for user-initiated posting.

## 4. Sanctuary Node Lifecycle, Outbox & Media Hosting

1. **Dormant by Default**:
   - Standalone installs (`!sanctuary_node_url` on public origins or Capacitor APK) stay in `status: 'dormant'` with zero background polling.
   - Local Flask/desktop launches auto-activate same-origin polling; LAN/Tailscale installs activate once `sanctuary_node_url` is saved under **Settings -> Node**.
2. **Offline Outbox Replay**:
   - When a configured Sanctuary node is offline over LAN or Tailscale, social views remain functional while Program threads serve cached IndexedDB transcripts (`sessionModel.js`) and enqueue outgoing turns into `outbox_queue` (`outboxModel.js`) with stable client `usr_*` `msg_id` values.
   - On `sanctuary:online`, an exclusive FIFO flush submits queued turns with matching `msg_id`s, deduplicated idempotently by `_upsert_history_message` in `sanctuary/adapters/history_adapters.py`.
3. **Preserved Local Infrastructure**:
   - Mutual exclusion between LLM inference (`llama-server`) and ComfyUI diffusion workflows (`packages/sanctuary/adapters/vram_orchestrator.py`), synchronous `RLock` + async per-session locks (`packages/sebile/runner.py`), Archive-backed journal/lorebook/quest and sandboxed coding tools (`packages/sanctuary/tools/tools.py`, `packages/sebile/tools.py`), HITL tool approval cards, Kokoro/Whisper voice calls, SillyTavern PNG/`chara_card_v3` cards, and World Info lorebooks stay cleanly separated between Sanctuary data/personas and Sebile execution.

## 5. PWA Service Worker & Android Packaging

- **Service Worker (`packages/shell/web/sw.js`)**: Precaches `APP_SHELL_ASSETS` and bypasses non-`GET` requests, `text/event-stream` / `application/x-ndjson` streams, opaque `"null"` or cross-origin URLs, and same-origin dynamic Flask routes (`/api/`, `/v1/`, `/images/`, `/programs/`, `/speech_cache/`, `/chat`, etc.).
- **Capacitor & Transport Security**:
  - `capacitor.config.ts` targets `webDir: 'dist/web'`, `androidScheme: 'https'`, and `CapacitorHttp: { enabled: true }`.
  - `android/app/src/main/res/xml/network_security_config.xml` enables cleartext HTTP in `<base-config>` for LAN, `.local`, and Tailscale CGNAT assistant nodes while pinning public social endpoints to HTTPS in `packages/shell/web/constants/endpoints.js`.
- **Verification Commands**:
  - Frontend tests: `node --test tests/shell/*.test.js tests/sanctuary/*.test.js tests/browser/*.test.js tests/fediverse/*.test.js tests/oasis/*.test.js`
  - Python tests: `.\.venv\Scripts\python.exe -m pytest` (and `.\.venv\Scripts\python.exe tests\sanctuary\test_sanctuary_node.py`)
  - Workspace hygiene: `.\.venv\Scripts\python.exe scripts\clean_workspace.py --check`
  - Android bundle check: `node scripts/buildAndroid.js --verify-only`

## 6. Composable Module Interface & Zero-Peer-Import Boundary

- **Hub-and-Socket Architecture**: `packages/shell/` is the kernel host. Every feature package (`browser`, `fediverse`, `oasis`, `sanctuary`, `sebile`) exports a backend manifest (`packages/<id>/module.py` -> `BackendModuleManifest`) and/or frontend manifest (`packages/<id>/web/module.js` -> `SanctuaryWebModule`).
- **Presence Discovery**:
  - Backend: `packages/shell/modules.py` (`ShellKernel.discover`) discovers `packages/<id>/module.py`, topologically orders `requires`, mounts Blueprints & Archive adapters, and exposes `GET /api/shell/modules`. `SANCTUARY_MODULES=oasis,browser` boots any subset cleanly.
  - Frontend: `vite.config.js` (`sanctuaryModulesDiscoveryPlugin`) replaces `#shell/kernel/installedModulesManifest.js` at build/dev time with static ES imports of present `packages/<id>/web/module.js` manifests (filtered by `SANCTUARY_MODULES`), while Node tests scan the filesystem dynamically.
- **Pane Socket (`createPaneHost`)**: Feature panes register `{ id, title, iconSvg, defaultPlacement, singleton, keepAlive, mount(container, hostApi, initParams) -> { destroy, suspend?, resume?, resize?, navigate?, serializeState? } }`, ready for dockable/split-pane workspace layout.
- **Intents & Slots**: Cross-module actions (`web.openUrl`, `media.openLightbox`, `social.composePost`, `vault.refreshStatus`, `browser.executeAgentCommand`, `sanctuary.ingestDatabankText`, `messageDirectoryTab` slot for Sanctuary Programs inside Fediverse Messages) route through `moduleRegistry.js` and degrade cleanly when a peer module is not installed.
- **Enforced Boundary Gates**: `tests/shell/moduleKernel.test.js` and `tests/shell/test_shell_modules.py` fail loud on any peer-to-peer JS import across `packages/*/web/` or unauthorized Python peer import across `packages/*/` (only `#shell/*` / `shell.*` plus the declared `sanctuary <-> sebile` runtime boundary are permitted).
