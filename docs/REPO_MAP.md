## Architectural Rules
1. **`packages/` is 100% Immutable Source (`CC0-1.0` / Upstream Licenses):** Tracked in Git. Zero runtime writes, logs, temporary files, or downloaded binaries ever enter `packages/`. (Cargo build targets live under `packages/oasis/engine/target/` and remain gitignored.)
2. **Pillars (`packages/shell/` + `packages/sebile/`):**
   - **Data (`packages/shell/archive/` + `packages/shell/vault/`):** Universal Archive is the single encrypted data manager (`ArchiveEntry` in `vault_store.py`) for journals, quests, lorebooks, sessions, social drafts, user Programs, and promoted artifacts.
   - **Compute (`packages/sebile/`):** Sebile is the stateless client/harness (`scheduler.py`, `runner.py`, `worktrees.py`, `artifacts.py`, `acp_server.py`) that executes any Sanctuary Program or ACP v2 request using `packages/shell/v1_client.py`.
3. **Single Source for `.md` Programs & Skills (`.agents/`):** Built-in specialist worker Programs live in `.agents/agents/*.md` and Markdown skills live in `.agents/skills/*/SKILL.md` — shared across Sanctuary, Sebile, and external agent tools.
4. **`data/tmp/` is the Disposable Junk Zone:** All scratch scripts, raw logs, browser dumps, unsaved artifact working files, and `git worktree` sandboxes live in `data/tmp/` and can be wiped anytime via `python scripts/clean_workspace.py --purge-tmp`.
5. **Hub-and-Socket Module Boundary:** `packages/shell/` is the kernel host (`modules.py`, `web/kernel/{moduleRegistry,paneHost}.js`). Feature packages (`browser`, `fediverse`, `oasis`, `sanctuary`, `sebile`) register via `packages/<id>/module.py` and `packages/<id>/web/module.js` and NEVER import peer modules directly (enforced by `tests/shell/moduleKernel.test.js` and `tests/shell/test_shell_modules.py`; only `shell` and the declared `sanctuary <-> sebile` Python dependency are permitted).

---

## Target Directory Tree

```text
LM-Sanctuary/
├── .agents/                            # SINGLE SOURCE FOR BUILT-IN WORKER PROGRAMS & SKILLS
│   ├── agents/                         # gecko-verifier.md, oasis-modeler.md, oasis-specialist.md
│   └── skills/                         # Scoped Markdown skills (* / SKILL.md)
│
├── docs/
│   ├── REPO_MAP.md                     # Canonical directory & boundary map (this file)
│   ├── ARCHITECTURE.md                 # System architecture, vaults, 3-column shell, PWA/Android
│   ├── index.html                      # GitHub Pages landing page
│   ├── .nojekyll
│   └── assets/                         # app_icon.png, samplechat.jpg
│
├── scripts/
│   ├── buildAndroid.js                 # Capacitor Android build & verify helper
│   ├── buildWeb.js                     # Vite production web bundle builder -> dist/web/
│   ├── clean_workspace.py              # Purges data/tmp/* (keeping .gitkeep) & audits packages/
│   └── verify.py                       # Diff-aware repository verifier
│
├── tests/                              # Unit & integration tests (isolated via pytest tmp_path)
│   ├── {browser,fediverse,mocks,oasis,sanctuary,shell}/
│   ├── test_sanctuary_programs.py
│   ├── test_sebile_acp.py
│   ├── test_sebile_artifacts_and_scheduler.py
│   ├── test_sebile_runner.py
│   └── test_sebile_worktrees.py
│
├── packages/                           # IMMUTABLE SOURCE (100% Git-tracked, zero runtime writes)
│   │
│   ├── shell/                          # KERNEL HOST, MODULE REGISTRY, VAULT, UNIFIED ARCHIVE & /v1 TRANSPORT
│   │   ├── __init__.py
│   │   ├── paths.py                    # Single source of truth for ROOT_DIR, PACKAGES_DIR, DATA_DIR, TMP_DIR
│   │   ├── modules.py                  # BackendModuleManifest, ShellKernel discovery, capabilities & /api/shell/modules
│   │   ├── v1_client.py                # Shared OpenAI-compatible /v1 client (local llama-server + Cloud /v1)
│   │   ├── setup_env.py                # Venv, GPU hardware & Comfy custom-node bootstrapper
│   │   ├── desktop.py                  # Native desktop application entrypoint
│   │   ├── app.py                      # Thin Flask web server entrypoint
│   │   ├── archive/                      # UNIFIED DATA MANAGER (Encrypted Vault, Graph, CRDT, Schema)
│   │   │   ├── __init__.py
│   │   │   ├── adapters.py             # Projects Sanctuary, Sebile artifacts, Oasis, Browser & Fediverse into Archive
│   │   │   ├── crdt_sync.py            # Visibility-partitioned pycrdt sync
│   │   │   ├── graph.py                # Bidirectional [[wiki]]/@mention link graph & semantic search
│   │   │   ├── routes.py               # Archive Flask Blueprint & WebSocket handler
│   │   │   ├── schema.py               # Canonical ArchiveEntry schema & ABAC principal filter
│   │   │   ├── tiler.py                # Slippy map tile slicer & Oasis orthomap baker
│   │   │   └── vault_store.py          # Single encrypted SQLite persistence engine
│   │   ├── routes/                     # keepassxc.py
│   │   ├── templates/                  # splash.html
│   │   ├── utils/                      # lifecycle.py, link_preview.py, url_privacy.py
│   │   ├── vault/                      # keepassxc_client.py, social_vault.py
│   │   └── web/                        # 3-column shell, Archive workspace, UI chrome, assets (incl. sound/sparkle.mp3)
│   │
│   ├── sebile/                         # SEBILE CLIENT / HARNESS (Compute & Control Plane)
│   │   ├── __init__.py                 # Public harness API: SebileScheduler, run_program, acp_server
│   │   ├── types.py                    # Serializable ProgramPayload & RunResult contracts
│   │   ├── output_compaction.py        # Bounded context & terminal-output compaction
│   │   ├── skill_retriever.py          # Injects AGENTS.md & .agents/skills/*/SKILL.md into worker prompts
│   │   ├── tools.py                    # Sandboxed file, patch, shell, web, Gecko IPC & forge-pack tools
│   │   ├── runner.py                   # Stateless /v1 tool-calling while-loop
│   │   ├── worktrees.py                # Ephemeral git worktrees under data/tmp/worktrees/ + checkpoints
│   │   ├── artifacts.py                # Live plan.md, task.md, walkthrough.md in data/tmp/artifacts/ + Archive sync
│   │   ├── scheduler.py                # Supervisor loop: task DAG, parallel worktree fan-out, verifier & merge
│   │   └── acp_server.py               # JSON-RPC 2.0 ACP v2 server (stdio / loopback WS for Zed & VS Code)
│   │
│   ├── sanctuary/                      # SANCTUARY PROGRAMS, PERSONAS, MEDIA & ARCHIVE PROJECTIONS
│   │   ├── __init__.py
│   │   ├── state.py                    # Shared runtime state, auth decorator & SSE helpers
│   │   ├── assets/programs/sebile/     # Immutable starter Sebile card, theme, inversion, portrait & lorebooks
│   │   ├── skills/                     # Executable Python skill modules (speech_generation, vectorized_databank)
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   ├── program_config.py       # Compiles .agents/agents/*.md + data/sanctuary/programs/ + Character Cards -> ProgramPayload
│   │   │   ├── comfy_engine/           # Vendored ComfyUI inference engine (GPL-3.0; runtime dirs under data/sanctuary/comfy/)
│   │   │   ├── engine_diffusion.py     # Local SD / SDXL portrait generation
│   │   │   ├── stt.py                  # Local faster-whisper speech-to-text
│   │   │   ├── banned_words.py         # Token/phrase filtering policy
│   │   │   ├── feed_tuning.py          # Token-free local feed algorithm config
│   │   │   ├── mood_inversion.py       # Mood-inversion policy & CMYK palette state tracking
│   │   │   ├── quest_manager.py        # Thin Archive adapter for quest entries (kind="quest")
│   │   │   └── transmission.py         # Gear-shifting controller (local SLM <-> deep reasoning)
│   │   ├── adapters/                   # history_adapters.py, vram_orchestrator.py
│   │   ├── models/                     # models.py (queries active local llama-server /v1/models)
│   │   ├── routes/                     # chat.py, health.py, knowledge.py, media.py, programs.py, system.py, voice.py
│   │   ├── runners/                    # local_server.py (llama-server subprocess lifecycle manager)
│   │   ├── tools/                      # journals.py, lorebook.py, tools.py (Sanctuary domain tools backed by Archive)
│   │   ├── utils/                      # session_data.py, llm_translate.py, media_pool.py, semantic_scorer.py, etc.
│   │   └── variables/                  # settings.py, banned_words.json, user_profiles/builder.md (defaults seeded into data/)
│   │
│   ├── browser/                        # Embedded Private Gecko Browser & IPC Bridge
│   ├── fediverse/                      # Decentralized Social & Messaging Clients (projected into Archive)
│   └── oasis/                          # Rust + wgpu 3D World Engine & AI Modeling Bridge
│
├── AGENTS.md                           # Root repo rules (used by Sebile & external agent tools)
├── LICENSE                             # AGPL-3.0-or-later combined distribution license
├── LICENSES/                           # Upstream & CC0-1.0 license texts
├── LICENSING.md                        # Multi-license manifest & attributions
├── requirements.txt                    # Python dependencies
└── run_local.{bat,ps1,sh}              # Cross-platform launch scripts
```

---

## Runtime `data/` Tree (100% Git-Ignored)

```text
data/
├── .gitkeep
├── vault/                              # ENCRYPTED SECRETS, CREDENTIALS & UNIFIED ARCHIVE DB
│   ├── sanctuary.kdbx                  # KeePassXC-compatible master password vault
│   ├── archive.sqlite3                   # Encrypted Universal Archive SQLite store (+ archive_maps/)
│   ├── accounts.sqlite3                # Encrypted Fediverse/Bluesky/Threads/Matrix credentials, drafts & links
│   └── social_vault.key                # DPAPI / chmod-600 key wrapper
├── sanctuary/                          # DURABLE SANCTUARY PROGRAMS, MEDIA & USER STATE
│   ├── .gitkeep
│   ├── programs/                       # User-created/overridden Programs, portraits & Character Cards
│   ├── variables/                      # Runtime project_settings.json, .banned_tokens_cache.json, user_profiles/
│   ├── models/                         # checkpoints/, loras/, vae/, workflows/, speech/ (Kokoro ONNX)
│   ├── comfy/                          # ComfyUI runtime custom_nodes/, input/, output/, user/
│   └── media/, certs/, assets/
├── sebile/                             # DURABLE SEBILE HARNESS STATE & LOCAL LLM COMPUTE
│   ├── .gitkeep
│   ├── state/                          # Turn checkpoints, harness_profile.json, skills sync state
│   ├── llama-bin/                      # Local llama.cpp binaries
│   └── models/llm/                     # Local LLM GGUF weights
├── fediverse/                          # Runtime feed_profile.json & keyword_filters.json
├── browser/                            # Embedded Gecko runtime profiles & gecko-build Staging
├── oasis/                              # DURABLE 3D WORLD, SLM & TOOLS
│   ├── .gitkeep
│   ├── models/slm/                     # Local Small Actor Model GGUF weights
│   ├── world.opak                      # Compiled VFS archive built by forge-pack
│   ├── staging.oesl                    # Active Oasis Builder scene staging
│   └── tools/                          # User-installed external tools (blender_mcp, Terrain Studio, etc.)
└── tmp/                                # DISPOSABLE JUNK ZONE (Safe to wipe anytime via purge_tmp())
    ├── .gitkeep
    ├── logs/                           # Runtime service, sidecar & harness logs
    ├── speech_cache/                   # Regenerable Kokoro TTS audio cache
    ├── scratch/                        # Throwaway agent scripts, browser dumps, screenshots, comfy_temp/
    ├── artifacts/                      # In-flight session plan.md, task.md, walkthrough.md working files
    └── worktrees/                      # Ephemeral git worktrees for parallel worker execution
```
