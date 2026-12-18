# LM-Sanctuary

**A private browser, open social client, encrypted Archive, 3D world engine, and local-first AI assistant on your own computer.**

Chats, memories, bookmarks, and credentials stay on your hardware.

> **The Sanctuary Ethos**: AI and public communication are means of production. Seize them from the hyperscale data centers and walled gardens, and return them to the people. The code, the models, and the social graph belong to users and workers—not shareholders.

<p align="center">
  <img src="./docs/assets/samplechat.jpg" alt="LM-Sanctuary Workspace Preview" width="100%">
</p>

---

## What's Inside

* **Open ActivityPub Feeds & Matrix Messages** — Browse the FediDB **Fediverse Commons** (`FeedModule`) and connect any **ActivityPub** server (Mastodon, Pixelfed, GoToSocial, Pleroma, Akkoma) or **Matrix** homeserver. **Following** stays in time order; **Feed** lets you tune local filters, lists, and `#hashtags`. **Messages → Direct** keeps human Matrix and ActivityPub conversations separate from **Messages → Programs** (AI Program chats & management).
* **Universal Archive** — Encrypted, vault-backed wiki and worldbuilding workspace unifying articles, drag-and-drop folders, interactive 2D tile maps and node boards, Program cards (lorebooks, databanks, journals, quests), bookmarks with inline webpage/reader previews, social drafts/posts, and Oasis forms/scripts — with `/commands`, `[[wiki]]` / `@mention` backlinks, collapsible code blocks, per-article `Page` / `Tab` / `Map` / `Board` sub-tabs, and per-entry/block visibility.
* **Local AI Chat, Voice & Portraits** — Chat or voice-call AI characters right on your own computer using local GGUF models (`llama.cpp`). Create character portraits locally with ComfyUI, track quests and journals, and import SillyTavern character cards and lorebooks.
* **AI Coding Helper & Cloud `/v1`** — Ask your AI to plan (`/plan`), edit files, search the web, and run commands using our clean-room **Sebile** harness (`packages/sebile/`). Decomposes `/plan` goals into `task.md`, fans out subtasks across isolated `git worktree` sandboxes, syncs working `plan.md`/`task.md`/`walkthrough.md` artifacts into Universal Archive, and speaks **Agent Client Protocol v2 (ACP v2)** (`python -m packages.sebile.acp_server`) over stdio or loopback WebSocket so Zed and VS Code can connect directly. Runs offline on local models by default, or connects to any OpenAI-compatible `/v1` server (like [Inference Cooperative](https://inference.coop)) and switches back to local automatically if offline or out of credits.
* **Oasis 3D World & AI Modeling** — Explore a fast Rust + `wgpu` 3D world (`oasis-game`) and edit it in **Oasis Builder** (`packages/oasis/`) with open **Rhai scripting** (`scripts/*.rhai`, dedicated Scripts dock). Build rooms, outdoor landscapes, props, and characters just by talking to your AI — no fighting Blender menus! Connects `3D New Era AI` (rooms), offline `Terrain Studio` (outdoor worlds), `Blender MCP`, and `TRELLIS` (`snowzurfer/blender-tools`) directly into Oasis (`staging.oesl` → `world.opak`).
* **Private Browser & Sovereign `.kdbx` Vault Identity** — Includes a built-in Gecko web browser with split view, reader mode, ad/tracker blocking, and encrypted bookmarks. Your KeePassXC-compatible `.kdbx 4.0` vault *is* your portable sovereign identity (sealed Ed25519 keypair behind one Argon2id master password) — protecting logins, protocol tokens, chats, journals, quests, Archive entries, and API keys with zero external accounts or gatekeepers.

---

## How to Run

**Requirements**: Python 3.11+ and Node.js on Windows, Linux, or macOS. (Rust toolchain optional, only needed when rebuilding Oasis engine binaries from source.)

- **Linux desktop prerequisites (Ubuntu/Debian)**: `sudo apt install -y nodejs npm python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1`

**Quick start**
* **Windows**: double-click `run_local.bat`
* **Linux / macOS**: run `./run_local.sh`

First launch sets up `.venv`, detects your GPU (CUDA / DirectML / CPU), and downloads the local AI runner. Later launches open right away.

**Manual**
```bash
python packages/shell/setup_env.py
python packages/shell/desktop.py   # Desktop app
# or:
python packages/shell/app.py       # Web server at http://localhost:5000
```

**Connect Zed / VS Code to Sebile (ACP v2)**
```bash
python -m packages.sebile.acp_server           # JSON-RPC 2.0 ACP v2 over stdio (NDJSON & Content-Length)
# or:
python -m packages.sebile.acp_server --ws      # Loopback WebSocket at ws://127.0.0.1:8765
```

**Oasis AI 3D Modeling Pipeline (optional, Windows)**
```powershell
powershell -ExecutionPolicy Bypass -File packages/oasis/blender/setup_modeling_stack.ps1
```
Installs `blender_mcp`, offline `Terrain Studio`, and `snowzurfer/blender-tools` into `data/oasis/tools/` (add `-WithTrellis` for local PyTorch/CUDA text-to-3D).

**Oasis Rust engine & procedural VFS assets (optional)**
```bash
cd packages/oasis/engine
cargo test --workspace
cargo build --release --workspace
./target/release/forge-pack init-assets ../plugins/loadorder.yaml
./target/release/forge-pack build ../plugins/loadorder.yaml --out ../../../data/oasis/world.opak
```

---

## Adding Models (Optional)

* **Local chat**: `.gguf` files in `data/sanctuary/models/llm/` (LM Studio models auto-detected).
* **Actor SLM sidecar (Oasis dialogue and behavior)**: lightweight `.gguf` models in `data/sanctuary/models/slm/` (or downloadable from **Oasis Builder → Character → Actor SLM Sidecar**). Oasis does not fall back to Sanctuary's main model; character prompts use the card's description and response instructions.
* **Local portraits**: Stable Diffusion / SDXL checkpoints in `data/sanctuary/models/checkpoints/`.
* **Cloud `/v1` (optional)**: set any OpenAI-compatible `/v1` base URL (such as `https://gateway.inference.coop/v1`) and Bearer key in **Settings → Project**, then click **Sync** to pull live `/v1/models`.

| Model | File | VRAM | Best For |
| :--- | :--- | :--- | :--- |
| Gemma 2 9B It | `gemma-2-9b-it-Q4_K_M.gguf` | ~7 GB | Everyday chat & personas |
| Mistral Small 24B | `Mistral-Small-24B-Instruct-2501-Q4_K_M.gguf` | ~16 GB | Reasoning & coding |
| Qwen3.8 27B Abliterated | `Huihui-Qwen3.8-27B-abliterated-Q5_K.gguf` | ~19 GB | Long-form & Coding |

**Green, co-op AI (optional)**: [Inference Cooperative](https://inference.coop) — a member-governed, open-source AI co-op. Dues are a sliding scale from $5/month, every member gets the same $15 monthly credit for chat and the OpenAI-compatible API, and each membership carries a vote in how the co-op is run. Choose models by your values: encrypted-enclave privacy, 100% renewable energy, or publicly developed open weights. LM-Sanctuary works with it out of the box at `https://gateway.inference.coop/v1`.

---

## Docs

* [Architecture & Module Map](./docs/ARCHITECTURE.md)
* [Repository & Directory Map](./docs/REPO_MAP.md)
* [Licensing, Attribution & Legal Notices](./LICENSING.md)
* [Desktop Gecko Browser Guide](./packages/browser/gecko/README.md)

---

## ⚖️ Legal Notice & Licensing

**LM-Sanctuary** is an unofficial, non-commercial, personal project created for educational and hobbyist purposes. It is **not affiliated with, endorsed by, or sponsored by** any of the involved component creators. All third-party copyrights, trademarks, and intellectual property belong to their respective owners.

* **Original LM-Sanctuary Code & Clean-Room Assets (`CC0-1.0`)**: Original code authored for LM-Sanctuary (`packages/{shell,sanctuary,sebile,browser,fediverse,oasis}/` excluding `packages/sanctuary/core/comfy_engine/`, plus `packages/oasis/engine/crates/`, `android/`, and `packages/browser/gecko/chrome/`) and clean-room procedural Oasis assets are dedicated to the public domain under **Creative Commons Zero 1.0 Universal (`CC0-1.0`)** ([LICENSES/CC0-1.0.txt](./LICENSES/CC0-1.0.txt)).
* **Combined Distribution (`AGPL-3.0-or-later`)**: When distributed as a combined work carrying upstream copyleft components, the combined distribution is licensed under **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)** ([LICENSE](./LICENSE)) with no additional restrictions beyond the upstream licenses:
  * **Copyleft & Weak-Copyleft Components**: Combines Mozilla Gecko / Firefox ESR (`MPL-2.0`, [LICENSES/MPL-2.0.txt](./LICENSES/MPL-2.0.txt), per MPL-2.0 Section 3.3), [ComfyUI](https://github.com/comfyanonymous/ComfyUI) (`GPL-3.0`, [LICENSES/GPL-3.0.txt](./LICENSES/GPL-3.0.txt), combined via GNU AGPLv3 Section 13), [Ultralytics](https://github.com/ultralytics/ultralytics) (`AGPL-3.0`), and [SillyTavern](https://github.com/SillyTavern/SillyTavern) (`AGPL-3.0` / `MIT` Character Card V2/V3 spec).
  * **Permissive & Ecosystem Libraries**: Uses `wgpu`, `winit`, `blake3`, `serde`, `llama.cpp`, `PyTorch`, `Hugging Face Transformers / Diffusers / Safetensors`, `Kokoro ONNX`, `faster-whisper`, `Flask`, `marked`, `Cropper.js`, `Highlight.js`, and `@capacitor/*` under their respective `MIT`, `Apache-2.0`, `BSD-3-Clause`, and `CC0-1.0` licenses ([LICENSES/](./LICENSES/)).
  * **Optional User-Installed 3D Modeling Tools**: `blender_mcp` (`GPL-3.0-or-later`), `3d-new-era-ai` (`MIT OR Apache-2.0`), `Terrain Studio` (`MIT`), and `snowzurfer/blender-tools` (non-commercial unless licensed by its author) are installed locally on demand into `data/oasis/tools/` and are not redistributed.

Distributed in the hope that it will be useful, but **WITHOUT ANY WARRANTY**. See [LICENSING.md](./LICENSING.md) for the complete multi-license breakdown and attribution notices.
