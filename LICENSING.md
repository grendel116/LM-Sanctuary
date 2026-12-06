# LM-Sanctuary Licensing, Attribution & Legal Notices

**LM-Sanctuary** (including **Sanctuary Browser**, **Oasis Engine**, and **Oasis Builder**) is sovereign free software combining LM-Sanctuary's Fediverse/Matrix social client, local AI node, and Rust/WebGPU 3D engine with Mozilla's Gecko platform, [SillyTavern](https://github.com/SillyTavern/SillyTavern) interoperability schemas, and [ComfyUI](https://github.com/comfyanonymous/ComfyUI).

---

## 1. License Matrix

- **LM-Sanctuary Core, Oasis Engine, Oasis Builder, Web/Mobile Client & Sanctuary Browser Host (`AGPL-3.0-or-later`)**:
  - `packages/{shell,sanctuary,browser,fediverse,oasis}/`, `packages/oasis/engine/crates/{oasis-core,forge-pack,oasis-sim,oasis-mcp,oasis-game}/`, `android/`, and Sanctuary's native Gecko host modules (`packages/browser/gecko/chrome/`) are licensed under the **GNU Affero General Public License, version 3 or (at your option) any later version** ([LICENSE](./LICENSE)).
- **Embedded ComfyUI Diffusion Engine (`GPL-3.0`)**:
  - The embedded diffusion workflow engine in `packages/sanctuary/core/comfy_engine/` is derived from [ComfyUI](https://github.com/comfyanonymous/ComfyUI) and remains licensed under the **GNU General Public License v3.0** ([LICENSES/GPL-3.0.txt](./LICENSES/GPL-3.0.txt)), combined with LM-Sanctuary's AGPLv3 node under **GNU AGPLv3 Section 13, paragraph 2**.
- **Ultralytics Vision Detector (`AGPL-3.0`)**:
  - Optional FaceDetailer / object detection integration (`ultralytics` in `requirements.txt`) is licensed under the **GNU Affero General Public License v3.0** (Copyright (c) Ultralytics Inc.), directly compatible with LM-Sanctuary's `AGPL-3.0-or-later` license.
- **SillyTavern Character Card & World Info Interoperability (`AGPL-3.0` / `MIT` spec)**:
  - LM-Sanctuary interoperates with [SillyTavern](https://github.com/SillyTavern/SillyTavern) (`AGPL-3.0`) PNG/`chara_card_v2`/`chara_card_v3` character cards and World Info `.json` lorebook schemas ([Character Card V2/V3 specification](https://github.com/kwaroran/character-card-spec-v3), `MIT` / public specification) inside `packages/sanctuary/`.
- **Mozilla Gecko / Firefox ESR / GeckoView Components (`MPL-2.0`)**:
  - Upstream Firefox ESR, Mozilla `GeckoView`, and Mozilla-derived patches used in `packages/browser/gecko/` remain licensed under the **Mozilla Public License 2.0** ([LICENSES/MPL-2.0.txt](./LICENSES/MPL-2.0.txt)), combined into an AGPLv3 Larger Work per **MPL-2.0 Section 3.3**.
- **In-App KDBX 4.0 Vault & KeePassXC-Protocol Interoperability (`AGPL-3.0-or-later`)**:
  - Built-in encrypted password, API-key, social/Matrix token, and `.kdbx` master-key escrow support (`packages/shell/vault/keepassxc_client.py`, `packages/shell/routes/keepassxc.py`) uses a clean-room KDBX 4.0 (Argon2id + ChaCha20/AES-256-CBC + HMAC-SHA256) and NaCl `crypto_box` implementation under LM-Sanctuary's `AGPL-3.0-or-later` license, keeping `.kdbx` vaults portable with KeePassXC and KeePassDX.
- **Oasis 3D Engine & Oasis Builder Rust Dependencies (`MIT` / `Apache-2.0` / `CC0-1.0`)**:
  - `wgpu` & `naga` (`MIT OR Apache-2.0`, Copyright (c) gfx-rs developers)
  - `winit` (`Apache-2.0`, Copyright (c) The winit contributors)
  - `blake3` (`CC0-1.0 OR Apache-2.0`, Jack O'Connor & Samuel Neves)
  - `serde`, `serde_json`, `serde_yaml` (`MIT OR Apache-2.0`, Erickson & Tolnay)
  - `rand_core`, `rand_chacha` (`MIT OR Apache-2.0`, The Rand Project Developers)
  - `rodio` (`MIT OR Apache-2.0`, the Rodio contributors)
  - `tiny_http` (`MIT OR Apache-2.0`), `pollster` (`Apache-2.0 OR MIT`)
  - *Compatibility note*: `Apache-2.0` works combine with `AGPL-3.0-or-later` under standard FSF GPLv3 / Apache-2.0 compatibility ([LICENSES/Apache-2.0.txt](./LICENSES/Apache-2.0.txt), [LICENSES/MIT.txt](./LICENSES/MIT.txt)).
- **Bundled Web Vendor Scripts & Runtime Libraries (`MIT` / `BSD-3-Clause` / `Apache-2.0`)**:
  - `marked` (`packages/shell/web/assets/vendor/marked.min.js`): `MIT` — Copyright (c) 2011–2025, Christopher Jeffrey and contributors ([LICENSES/MIT.txt](./LICENSES/MIT.txt)).
  - `Cropper.js` (`packages/shell/web/assets/vendor/cropper.min.js`): `MIT` — Copyright (c) 2015–present, Chen Fengyuan ([LICENSES/MIT.txt](./LICENSES/MIT.txt)).
  - `Highlight.js` (`packages/shell/web/assets/vendor/highlight.min.js`): `BSD-3-Clause` — Copyright (c) 2006–2023, Ivan Sagalaev and Highlight.js contributors ([LICENSES/BSD-3-Clause.txt](./LICENSES/BSD-3-Clause.txt)).
  - `OpenHands` (`openhands-sdk`, `openhands-tools`, `openhands-agent-server`): `MIT` — Copyright (c) All Hands AI ([LICENSES/MIT.txt](./LICENSES/MIT.txt)).
  - `llama.cpp` / `llama-server`: `MIT` — Copyright (c) Georgi Gerganov and contributors.
  - `Kokoro ONNX` (`kokoro-onnx` / Kokoro TTS): `MIT` / `Apache-2.0`; `faster-whisper`: `MIT` (SYSTRAN).
  - `PyTorch`, `torchvision`, `torchaudio`, `Flask` (Pallets), `NumPy`, `SciPy`, `scikit-image`, `pywebview`: `BSD-3-Clause` ([LICENSES/BSD-3-Clause.txt](./LICENSES/BSD-3-Clause.txt)).
  - `Hugging Face Transformers`, `Diffusers`, `Safetensors`, `Accelerate`, `Sentence-Transformers`, `Kornia`, `OpenCV`, `Segment Anything`: `Apache-2.0` ([LICENSES/Apache-2.0.txt](./LICENSES/Apache-2.0.txt)).
  - `Cryptography` & `pyOpenSSL` (`Apache-2.0 OR BSD-3-Clause`), `Pillow` (`MIT-CMU`), `BeautifulSoup4` & `PyYAML` (`MIT`), `MusicBrainzNGS` (`BSD-2-Clause`), `@capacitor/*` (`MIT`, Ionic / Drifty Co.).
  - Workspace engineering skill `.agents/skills/modern-web-guidance`: `Apache-2.0` / `CC-BY-4.0`.

---

## 2. Clean-Room 3D Assets & Local BYO Asset Policy

- **Bundled Oasis Assets (`AGPL-3.0-or-later`)**: Every bundled `.glb` mesh, `.png` skin/eye texture, `.wgsl` shader, and YAML Form/plugin definition (`core.oesm`, `sanctuary.oesp`, `shader_preset.oesl`) generated by `forge-pack init-assets` (`packages/oasis/engine/crates/oasis-core/src/{mesh_gen,actor_sculpt,texture_gen,skeleton}.rs`) is original, clean-room procedural code/data authored for LM-Sanctuary.
- **User-Supplied Local Imports (Never Redistributed)**: Optional local conversion utilities (such as Blender `.glb` import bridges) exist solely so users who own licensed local copies of compatible games, mods, or DCC rigs can convert assets on their own machine for personal local use. Output paths for user-imported assets (`packages/oasis/plugins/local_bodies.oesp/` and `packages/oasis/plugins/core.oesm/meshes/actors/humanoid/animations/*.anim.glb`) are gitignored and **must never be committed or redistributed** without explicit license permission from their respective copyright holders.
- **MakeHuman CC0 Reference Pose Pack (`CC0-1.0`)**: `packages/oasis/poses/{MakeHumanPoses.glb,makehuman_poses_cc0.json}` bundles 99 public-domain reference poses from [MakeHuman System Poses](https://static.makehumancommunity.org/assets/assetpacks/makehuman_system_poses.html) and MakeHuman Community pose packs ([LICENSES/CC0-1.0.txt](./LICENSES/CC0-1.0.txt)), pre-retargeted to Oasis's 20-bone humanoid rig for authoring Animation Forms.
- **Model Weights**: AI/ML model checkpoints (`.gguf`, `.safetensors`, `.onnx`) are not distributed in this repository and remain subject to the upstream model licenses chosen by the user when downloaded.

---

## 3. Attribution, Non-Affiliation & Trademarks

- Copyright (C) 2026 Davy & Sebile

LM-Sanctuary, Sanctuary Browser, Oasis Engine, and **Oasis Builder** are independent open-source projects and are **not affiliated with, endorsed by, or sponsored by**:
- The Mozilla Foundation (*Firefox*, *Gecko*, *GeckoView*)
- SillyTavern or ComfyUI
- All Hands AI (*OpenHands*) or Ultralytics Inc.
- Blender Foundation (*Blender*)
- The Matrix.org Foundation (*Matrix*), Mastodon gGmbH (*Mastodon*), Bluesky Social PBC (*Bluesky*, *AT Protocol*), or Meta Platforms, Inc. (*Threads*)

All Firefox brand artwork, product names, and logos are excluded from user-facing surfaces and replaced with **Sanctuary Browser** / **LM-Sanctuary** branding, and Oasis's world authoring suite is named **Oasis Builder**. Any third-party product, protocol, or file-format names mentioned in documentation or interoperability tooling are trademarks of their respective owners and are used strictly for descriptive interoperability identification.
