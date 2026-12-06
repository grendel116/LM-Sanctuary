# LM-Sanctuary

**A private browser, open social client, 3D world engine, and local-first AI assistant on your own computer.**

Chats, memories, bookmarks, and credentials stay on your hardware.

> **The Sanctuary Ethos**: AI and public communication are means of production. Seize them from the hyperscale data centers and walled gardens, and return them to the people. The code, the models, and the social graph belong to users and workers—not shareholders.

<p align="center">
  <img src="./packages/shell/web/assets/img/samplechat.jpg" alt="LM-Sanctuary Workspace Preview" width="100%">
</p>

---

## What's Inside

* **Social feeds & Direct Messages** — Read and post on Mastodon/Fediverse with optional Bluesky and Threads cross-posting. **Following** stays chronological; **Feed** ranks locally (custom feeds, `#hashtags`, trusted servers, Interested/Not Interested, JSON export). **Messages → Direct** unifies Fediverse DMs, Bluesky chat, **Matrix** (`@user:server`, MSC2965 OIDC SSO, rooms & spaces), and Program chats.
* **Local AI chat, voice & portraits** — Chat or voice-call AI Programs on your PC using local GGUF models (`llama.cpp`), generate character portraits locally via ComfyUI, keep quests and journals, and import SillyTavern character cards and lorebooks.
* **Coding harness & endpoint-agnostic `/v1`** — Plan (`/plan`), edit files, search the web, and run commands via the in-process OpenHands + Git Bash harness with **Honey** token discipline (`off`/`lite`/`full`/`ultra`, repo map, compact subagent handoffs). Works offline on local GGUF by default, or connects to any OpenAI-compatible `/v1` endpoint (e.g. [Inference Cooperative](https://inference.coop)) with **Auto Baton**, **Confidential TEE**, **Sovereign Open / ZDR**, Metis `/v1/systemone` calibration, and `/v1/images/generations`—shifting cleanly back to local models when offline or out of credits.
* **Oasis 3D Engine & Oasis Builder** — Native Rust + `wgpu` 3D world (`oasis-game`) paired with the in-app **Oasis Builder** (`packages/oasis/`). Inspect, manually edit, or **Send to Program** any Form (`Item`, `Actor`, `Animation`, `BehaviorPackage`, `Light`, `Cell`, `ShaderFeatureOverride`), sculpt keyframes in the 3D Animation Studio or round-trip rigged `.glb` assets with Blender, and save non-destructive overrides via YAML plugins (`core.oesm` → `sanctuary.oesp` → `staging.oesl` → `world.opak`) with conserved periodic-table resource pools (`Δmass = 0 mg`) and live AI embodiment (`oasis_engine`).
* **Private browser & `.kdbx` vault** — Embedded Gecko browser with split view, reader mode, ad/tracker blocking, and encrypted bookmarks. Lock logins, social/Matrix tokens, chats, journals, quests, and API keys behind one master password in a KeePassXC/KeePassDX-compatible `.kdbx` vault (fails closed until unlocked).

---

## How to Run

**Requirements**: Python 3.11 or 3.12 on Windows, Linux, or macOS. (Rust toolchain optional, only needed when rebuilding Oasis engine binaries from source.)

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

**Oasis Rust engine & procedural VFS assets (optional)**
```bash
cd packages/oasis/engine
cargo test --workspace
cargo build --release --workspace
./target/release/forge-pack init-assets ../plugins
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
| Gemma 4 31B Abliterated | `Gemma-4-31B-Abliterated-Uncensored.i1-Q4_K_M.gguf` | ~19 GB | Long-form dialogue |

**Green, co-op AI (optional)**: [Inference Cooperative](https://inference.coop) — a member-governed, open-source AI co-op. Dues are a sliding scale from $5/month, every member gets the same $15 monthly credit for chat and the OpenAI-compatible API, and each membership carries a vote in how the co-op is run. Choose models by your values: encrypted-enclave privacy, 100% renewable energy, or publicly developed open weights. LM-Sanctuary works with it out of the box at `https://gateway.inference.coop/v1`.

---

## Docs

* [Architecture & Module Map](./docs/ARCHITECTURE.md)
* [Licensing, Attribution & Legal Notices](./LICENSING.md)
* [Desktop Gecko Browser Guide](./packages/browser/gecko/README.md)

---

## ⚖️ Legal Notice & Licensing

**LM-Sanctuary** is an unofficial, non-commercial, personal project created for educational and hobbyist purposes. It is **not affiliated with, endorsed by, or sponsored by** any of the involved component creators. All third-party copyrights, trademarks, and intellectual property belong to their respective owners.

* **Original LM-Sanctuary Code & Clean-Room Assets (`CC0-1.0`)**: Original code authored for LM-Sanctuary (`packages/{shell,sanctuary,browser,fediverse,oasis}/` excluding `packages/sanctuary/core/comfy_engine/`, plus `packages/oasis/engine/crates/`, `android/`, and `packages/browser/gecko/chrome/`) and clean-room procedural Oasis assets are dedicated to the public domain under **Creative Commons Zero 1.0 Universal (`CC0-1.0`)** ([LICENSES/CC0-1.0.txt](./LICENSES/CC0-1.0.txt)).
* **Combined Distribution (`AGPL-3.0-or-later`)**: When distributed as a combined work carrying upstream copyleft components, the combined distribution is licensed under **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)** ([LICENSE](./LICENSE)) with no additional restrictions beyond the upstream licenses:
  * **Copyleft & Weak-Copyleft Components**: Combines Mozilla Gecko / Firefox ESR (`MPL-2.0`, [LICENSES/MPL-2.0.txt](./LICENSES/MPL-2.0.txt), per MPL-2.0 Section 3.3), [ComfyUI](https://github.com/comfyanonymous/ComfyUI) (`GPL-3.0`, [LICENSES/GPL-3.0.txt](./LICENSES/GPL-3.0.txt), combined via GNU AGPLv3 Section 13), [Ultralytics](https://github.com/ultralytics/ultralytics) (`AGPL-3.0`), and [SillyTavern](https://github.com/SillyTavern/SillyTavern) (`AGPL-3.0` / `MIT` Character Card V2/V3 spec).
  * **Permissive & Ecosystem Libraries**: Uses `wgpu`, `winit`, `blake3`, `serde`, `llama.cpp`, `OpenHands` (`openhands-sdk` / `openhands-tools`), `PyTorch`, `Hugging Face Transformers / Diffusers / Safetensors`, `Kokoro ONNX`, `faster-whisper`, `Flask`, `marked`, `Cropper.js`, `Highlight.js`, and `@capacitor/*` under their respective `MIT`, `Apache-2.0`, `BSD-3-Clause`, and `CC0-1.0` licenses ([LICENSES/](./LICENSES/)).

Distributed in the hope that it will be useful, but **WITHOUT ANY WARRANTY**. See [LICENSING.md](./LICENSING.md) for the complete multi-license breakdown and attribution notices.
