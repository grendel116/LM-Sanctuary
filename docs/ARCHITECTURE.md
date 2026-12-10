# LM-Sanctuary Architecture

`LM-Sanctuary` combines a 3-column Fediverse/Matrix client, an embedded Gecko browser host, a local-first AI assistant node, and the **Oasis 3D Engine & Oasis Builder**, organized into five vertical workspace packages under `packages/` (`shell`, `sanctuary`, `browser`, `fediverse`, `oasis`), with runtime state/models/vaults in `data/`, compiled Vite & Gecko outputs in `dist/`, and consolidated tests in `tests/`. Desktop launches (`packages/shell/desktop.py` / `packages/shell/app.py`), standalone PWA hosting, and Capacitor Android packaging (`capacitor.config.ts`) all serve the same Vite-compiled `dist/web/` bundle.

## 1. Repository Layout (`packages/`, `data/`, `dist/`, `tests/`)

- **`packages/shell/` — Shared Host, 3-Column App Shell & KDBX Vault Core:**
  - `packages/shell/paths.py`, `app.py`, `desktop.py`, `setup_env.py`, `templates/splash.html`
  - `packages/shell/vault/` (`keepassxc_client.py`, `social_vault.py`) & `packages/shell/routes/keepassxc.py`
  - `packages/shell/web/` — `index.html`, `manifest.json`, `sw.js`, `app/_layout.js`, `components/ui/`, `components/{SanctuaryDialog,SettingsModal,KeyBoxModal,UserModal,OfflineNotice,PullToRefresh}.js`, `constants/`, `queries/fetch/`, `state/store.js`, `storage/{kvStorage,nativeStore}.js`
- **`packages/sanctuary/` — Self-Contained Local AI Node & Assistant UI:**
  - `packages/sanctuary/{state.py, adapters/, core/, models/, routes/, runners/, tools/, utils/, variables/}`
  - `packages/sanctuary/web/` — `app/programThread.js`, `assets/css/sanctuary.css`, `components/`, `queries/sanctuary.js`, `state/{connection,outboxModel,sessionModel,types}.js`
- **`packages/browser/` — Embedded Gecko Desktop Host & Browser Workspace:**
  - `packages/browser/routes/browser_vault.py` & `packages/browser/gecko/` (`bootstrap_gecko.py`, `branding/`, `chrome/`, `packaging/`, `patches/`)
  - `packages/browser/web/` — `adapters/browserBridge.js`, `app/browser.js`, `core/urlPrivacy.js`, `state/browserStore.js`
- **`packages/fediverse/` — Fediverse / Bluesky / Threads / Matrix Client & Social Bridge:**
  - `packages/fediverse/routes/` (`social_accounts.py`, `social_bridge.py`, `social_drafts.py`, `social_linked_posts.py`)
  - `packages/fediverse/web/` — `adapters/`, `app/`, `components/`, `core/`, `queries/`, `state/`
- **`packages/oasis/` — Oasis 3D Engine & Oasis Builder:**
  - `packages/oasis/engine/crates/` (`oasis-core`, `forge-pack`, `oasis-sim`, `oasis-mcp`, `oasis-game`)
  - `packages/oasis/plugins/` (`loadorder.yaml`, `core.oesm`, `sanctuary.oesp`, `shader_preset.oesl`, `staging.oesl`)
  - `packages/oasis/{routes/oasis.py, anim_io.py, forge3d.py, slm_sidecar.py}` & `packages/oasis/web/` (`app/oasis.js`, `panels/`, `renderer/`, `state/oasisStore.js`)
- **`data/`, `dist/`, `android/`, `scripts/`, `tests/`:**
  - `data/{vault,sanctuary,browser,oasis}/` — gitignored runtime vaults (`sanctuary.kdbx`, `accounts.sqlite3`), model weights, `llama-bin`, compiled `world.opak`, logs, certs, Gecko/WebView2 profiles
  - Coding metrics and debug run traces are written to `data/sanctuary/logs/sanctuary_harness.log`. Debug entries (`kind: debug_run`) carry error traces, including prompts, tool arguments, the working model's final response, and the same factual result shown to the user, alongside the plain run summaries in the same file. Keep these private logs off shared or synced storage. Windows trace directories are restricted to the current account and require a local fixed drive.
  - `dist/{web,browser}/` — gitignored Vite web bundle (`npm.cmd run build`) and packaged Gecko desktop binaries
  - `capacitor.config.ts` (`webDir: 'dist/web'`), `android/`, `scripts/{buildWeb.js, buildAndroid.js}`, `tests/{mocks,shell,sanctuary,browser,fediverse,oasis}/`

## 2. 3-Column Shell, Single Social Stack & Client-Side Vault

1. **Instant Boot & Persistent Assistant Dock**:
   - `web/app/_layout.js` boots directly into the shell without waiting on `sanctuary/`.
   - Desktop renders a 68px left icon rail (`Home`, `Search`, `Messages`, `Activity`, `User`, `Settings`, and bottom `+` Compose), a hairline center social column (`feed.js` with inline `"What's new?"` bar, `search.js`, `messages.js` with `Direct | Programs`, `activity.js`), and a permanently mounted right Sanctuary dock (`programThread.js`) so social browsing never interrupts AI turns, media streaming, or voice calls.
   - Mobile displays a 5-tab bottom bar (`Home`, `Search`, `Messages`, `Activity`, `Sanctuary`) with compact top-bar triggers for `User`, `Settings`, and `+` Compose.
2. **Protocols & Organic Composer (Single Source of Truth in `web/`)**:
   - All social protocols (**ActivityPub** via OAuth2 + REST, **AT Protocol** for `Bluesky`, and **Threads Graph API** for `Threads`) and social state live exclusively in `web/` so the Capacitor APK and static webapp run standalone with zero desktop dependency.
   - Top-level posts from `composeModal.js` or `feed.js`'s inline bar publish organically across all signed-in accounts without per-post toggles, while replies target the post's origin network.
3. **Encrypted Social Vault & Zero AI Social Dispatch**:
   - Clients keep social credentials in their local vault when secure storage is available: Android uses `AndroidKeyStore`; secure browser origins and desktop WebView2 use the encrypted `social_vault` IndexedDB store. On Tailscale HTTP browser origins, synced credentials stay in memory and are reloaded from the server after each app load. Social-vault endpoints do not require Sanctuary app credentials; app login may still protect other app APIs.
   - Clients sync account metadata and tokens unconditionally through `/api/social/accounts`; this vault API does not require the optional app login. The server encrypts account metadata and tokens in `social/data/accounts.sqlite3` using `social/data/social_vault.key`, protected by Windows DPAPI or POSIX file permissions. Conversation session files are encrypted with the same key and existing JSON sessions are migrated at startup.
   - Saved post drafts merge with `/api/social/drafts` across devices, including server-side deletion tombstones. Drafts are encrypted in the same SQLite database. This endpoint also does not require app credentials, so any client that can reach the social API can retrieve synchronized drafts.
   - Cross-post ID mappings merge through `/api/social/linked-posts` and are encrypted in the same database. If local mappings are missing, the client scans connected own-post histories and restores only unique exact-text matches within ten minutes; ambiguous posts remain unlinked.
   - Ordinary LAN clients must connect over HTTPS; cleartext HTTP is limited to loopback or Tailscale peers (whose traffic is carried in Tailscale's encrypted tunnel). Configure `USE_HTTPS`, `SSL_CERT`, and `SSL_KEY` for ordinary LAN access.
   - The server-side vault only synchronizes credentials; AI Programs still receive no social credentials and have no social publishing or timeline-reading tools.
   - When `connectionStore.get().mode === 'online'`, `web/queries/sanctuary.js` (`requestSocialBridge` / `requestThreadsProxy`) may call the four stateless endpoints in `sanctuary/routes/social_bridge.py` (`POST /api/social/link-preview`, `POST /api/social/translate`, `POST /api/social/feed/semantic-score`, and `POST /api/social/threads-proxy` strictly pinned to `https://graph.threads.net` for browser CORS bypass; Capacitor Android uses `CapacitorHttp` directly), always falling back silently on failure or offline mode.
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
   - Mutual exclusion between LLM inference (`llama-server`) and ComfyUI diffusion workflows (`sanctuary/adapters/vram_orchestrator.py`), synchronous `RLock` + async per-session locks (`sanctuary/runners/runner.py`), workspace/code/memory/quest/music tools (`sanctuary/tools/tools.py`), HITL tool approval cards, Kokoro/Whisper voice calls, SillyTavern PNG/`chara_card_v3` cards, and World Info lorebooks remain intact inside `sanctuary/`.

## 5. PWA Service Worker & Android Packaging

- **Service Worker (`web/sw.js`)**: Precaches `APP_SHELL_ASSETS` and bypasses non-`GET` requests, `text/event-stream` / `application/x-ndjson` streams, opaque `"null"` or cross-origin URLs, and same-origin dynamic Flask routes (`/api/`, `/v1/`, `/images/`, `/programs/`, `/speech_cache/`, `/chat`, etc.).
- **Capacitor & Transport Security**:
  - `capacitor.config.ts` targets `webDir: 'web'`, `androidScheme: 'https'`, and `CapacitorHttp: { enabled: true }`.
  - `android/app/src/main/res/xml/network_security_config.xml` enables cleartext HTTP in `<base-config>` for LAN, `.local`, and Tailscale CGNAT assistant nodes while pinning public social endpoints to HTTPS in `web/constants/endpoints.js`.
- **Verification Commands**:
  - Frontend tests: `npm test` (`node --test __tests__/*.test.js`)
  - Backend tests: `.\.venv\Scripts\python.exe __tests__\backend\test_sanctuary_node.py`
  - Android bundle check: `node scripts/buildAndroid.js --verify-only`
