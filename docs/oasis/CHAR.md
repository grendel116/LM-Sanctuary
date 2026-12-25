# Oasis Character, Modular VFS & Oasis Studio Pipeline

Clean-room CC0/MIT character, outfit, and animation pipeline built around the standalone zero-MPFB2 **`Oasis Studio`** Blender 4.2+/5.x add-on, Quaternius UAL animations, Meshy (`sanitize_meshy.py`), and `core:actor_skeleton_humanoid`.
- CLI, plugin rules & error codes: [DEV.md](DEV.md)
- Visual gates & inspection: [CELL.md](CELL.md)

## Rules
- **Engine first:** All actor morph weights (`body_morphs`), modular slots (`body_meshes`), physics configs (`cloth_sim`), socket mounts, and animation protocols live in `packages/oasis/engine/` with synthetic tests in `tests/oasis/`. Never hardcode plugin IDs or character paths in engine code.
- **Keep `packages/` immutable at runtime:** Scratch `.blend` files, gold backups, and inspection renders live under `data/tmp/scratch/`. Ship core base meshes, morph banks, and locomotion animations in `packages/oasis/plugins/core.oesm/` and plugin character/gear content in `data/oasis/plugins/<active_plugin>/`.
- **Template-Fitted Meshy Hair Pipeline:** Generate orthographic actor templates via `oasis.tools.hair_pipeline`, paint hair directly onto `<actor>_torso_up_front.png`, erase the mannequin leaving only the aligned wig, **present draft 2D images to the user for approval BEFORE generating 3D**, then run `image_to_3d` and `oasis.tools.ingest_meshy_hair` to auto-fit and XPBD-rig (`hair_chain`).

## Modular VFS Folder Layout (`core.oesm` + `.oesp` Load-Order Additions & Overrides)
Every Oasis Studio modular asset category lives in VFS under `ASSET_ROOTS` (`meshes`, `animations`, `textures`, `morphs`, ...), so `.oesp` plugins can add new parts/sliders or override `core.oesm` entries cleanly by load order:
```text
<plugin>.oesm / <plugin>.oesp/
├── animations/                           # Canonical 53-bone .glb clips (57 core non-combat clips)
├── meshes/actors/humanoid/
│   ├── skeleton.glb                      # Pure 53-bone Quaternius-aligned rig (+extras.sockets & morph_bone_deltas)
│   ├── body_base.glb                     # Symmetric Iterations:2 quad body (3,124 verts, 14-chart tailoring UVs)
│   ├── body_shell.glb                    # +0.5 mm normal-offset 2D cutout apparel shell (identical UVs & morphs)
│   ├── heads/head_default.glb            # Modular head (1,317 verts, 0.0000 m lower-collar neck seam lock)
│   ├── eyes/eyes_default.glb             # Standalone eyeballs (144 verts, weighted 1.0 to Head, iris tint shader)
│   ├── head_mount/                       # Modular head attachments mounted at head_mount (horns, crowns, halos)
│   ├── hair/                             # Modular hairstyles (mounted at head_mount with 0–N local hair chains)
│   ├── facial_hair/                      # Beards, goatees, mustaches
│   ├── brows/                            # Eyebrow meshes/decals
│   ├── back/                             # Back-mounted modular parts (wings, capes, backpacks mounted at back_mount)
│   ├── tail/                             # Tails (mounted at tail_mount with local chain sub-rig)
│   ├── pelvis/                           # Pelvis attachments (mounted at pelvis_mount with 0–5 bone local sub-rig)
│   └── outfits/                          # Conformed 3D garments & XPBD cloth_sim wraps/skirts/cloaks
├── textures/actors/humanoid/
│   └── shells/
│       ├── body_shell_blank.png          # 2048x2048 transparent RGBA starter for 2D cutout outfits
│       └── body_uv_guide.png             # Labeled 14-chart tailoring UV map for painting 2D outfits
└── morphs/actors/humanoid/
    ├── core_bodyslide.yaml               # Bipolar (-1..+1) BodySlide & Focused Face UI slider schema
    ├── core_bodyslide.npz                # CC0 MakeHuman targets (head_deltas, body_deltas, eyes_deltas)
    └── neck_seam_contract.json           # Locked lower-collar seam ring indices (0.0000 m gap invariant)
```
- `oasis-game` lazily skips unreferenced `.glb` files under `meshes/actors/` at startup so large modular part libraries incur zero startup overhead.

## Canonical 53-Bone Pure Rig, Standardized Logical Sockets & Attachment Sub-Rigs
- **Canonical 53-Bone Humanoid Skeleton (`core:actor_skeleton_humanoid`):** `skeleton.glb` (`MAX_BONES = 128`, identity local rest rotations, `+Y` up, `+Z` forward, `extras.morph_bone_deltas["female"]` shifting all pivots to exact female joint centers with `IDENTITY` rest palette):
  - **23 Core Body Bones:** `Root`, `Pelvis`, `Spine0`, `Spine1`, `Chest`, `Neck`, `Head`, `Clavicle.L/R`, `UpperArm.L/R`, `Forearm.L/R`, `Hand.L/R`, `Thigh.L/R`, `Calf.L/R`, `Foot.L/R`, `Toe.L/R`.
  - **30 Finger Bones:** `Thumb1..3`, `Index1..3`, `Middle1..3`, `Ring1..3`, `Pinky1..3` × `.L/.R` under `Hand.L/R`.
  - **0-Bone Logical Sockets (`extras.sockets`):**
    - `head_mount` (`Head`) — hair, hats, horns, crowns
    - `back_mount` (`Chest`) — wings, capes, backpacks
    - `back_sheath` (`Chest`) — stowed 2H weapons
    - `tail_mount` (`Pelvis`) — tails
    - `pelvis_mount` (`Pelvis`) — `pelvis` (`pelvis_attachment` alias kept)
    - `hip_sheath_l` / `hip_sheath_r` (`Pelvis`) — holstered weapons/pouches
    - `left_shield` / `right_shield` (`Forearm.L` / `Forearm.R`) — shields (`ShieldNode.L` alias kept)
    - `left_hand` / `right_hand` (`Hand.L` / `Hand.R`) — held weapons (`WeaponHand.L/R`, `EquipNode.L/R` aliases kept)
- **Self-Contained Socket Attachments (`extras.oasis_attachment`):** Modular wings, pelvis attachments, tails, hair, and props NEVER embed the 53-bone humanoid rig. They live at socket-local `(0,0,0)` with either `0` bones (static / socket-pinned `cloth_sim`) or `2–8` local bones (`attach_socket`, `physics_mode`: `"wings"`, `"pelvis_pendulum"`, `"chain"`). Both Rust (`xpbd::step_actor_attachment_subrig` + `renderer.rs`) and Web Builder (`webgpuViewport.js` + `glbLoader.js`) mount the attachment at `actor_model * socket_world_matrix` and evaluate its compact local skinning slice independently.
- **Bone-Free Cartoony Shader Spring Jiggle:** `xpbd::step_actor_softbody_and_cloth` (and Web Builder preview) tracks damped 2nd-order linear inertia on `Chest` and `Pelvis` (packed into `joint_palettes[base + 126]`) and applies subtle smooth anatomical displacement directly in WGSL (`eval_body_shader_jiggle`) identically across `body_base.glb`, `body_shell.glb`, and conformed non-cloth outfits with `0.0 mm` clipping and `0` extra bones.
- **WebGPU Skinning Contract:** Max **4 bone influences per vertex**, normalized weights (`sum == 1.0`), `missing_byte_offset_views == 0`, canonical 53-joint order (`0..52`) for full-body meshes (`0..K-1` local order for socket attachments) with translation-only `inverseBindMatrices`, unit object scale `(1, 1, 1)`, and soles grounded at `Y = 0` (`+Z` forward).
- **Watertight & Zero-Seam (`0/0/0`):** Modular bodies (`3,124` verts) and heads (`1,317` verts) share `neck_seam_contract.json` (`< 0.0001 m` gap and zero non-`female` seam morph deltas).

## Web Builder vs. `Oasis Studio` Blender Workflow

### 1. Oasis Web Builder (Quick Customization & Isolated 3D Previews)
- **Simple Character Controls:** Select any `Actor` in Object Window to isolate it on the studio turntable with live sliders for **`Female` (`0..1`)**, **`Scale` (`scale`, `0.50x..1.50x`)**, **`Slim`**, **`Muscular`**, and **`Large`**, plus a live Pose/Clip selector and `Save to Actor`.
- **Apparel & Animation Previews:** Apparel `Item` records drape `worn_mesh_path` on a toggleable Male/Female humanoid mannequin (with `Worn Outfit / World Pickup` toggle and `alpha < 0.5` cutout support for `body_shell.glb`). `Animation` records lazy-load tracks on demand (`/api/oasis/ck/animation/tracks`) keeping `/api/oasis/ck/catalog` `< 0.5 MB`.
- **Context-Aware Launch & Live Sync:** Clicking **`Open in Blender (Oasis Studio)`** opens Blender directly on the matching tab (`Actor` → `BodySlide` / `Head & Parts`, `Item` → `Outfit Studio`, `Animation` → `Animation`). Clicking **`Export & Sync to Oasis`** inside Blender validates geometry/neck-seams, writes `.glb` + non-destructive slider recipe (`studio_body_sliders` / `studio_face_sliders`) + YAML updates to the target plugin, recompiles `world.opak`, and bumps `/api/oasis/ck/asset_rev` so Web Builder reloads automatically.

### 2. `Oasis Studio` Blender 4.2+/5.x Add-on (`packages/oasis/blender/oasis_studio/`)
Standalone, zero-MPFB2, zero-PyPI add-on in `View3D > Sidebar (N-panel) > Oasis Studio`:
- **Tab 1 — `BodySlide`:** Live core runtime sliders (`Female`, `Scale`, `Slim`, `Muscular`, `Large`), collapsible regional bipolar sliders (`Shoulders & Arms`, `Chest & Breasts`, `Torso & Waist`, `Hips & Glutes`, `Legs`), and **Body Parts** (`Back`, `Tail`, `Pelvis`) mounted to their logical sockets. Non-destructively evaluates `core_neutral_basis + slider_deltas + sculpt_delta`, preserving `studio_body_sliders` across exports. **`Sculpt Body (Lock Seam)`** enables X-symmetry sculpting and automatically pins all `neck_seam_contract` vertices to `0.000000 m` delta on exit/export.
- **Tab 2 — `Head & Parts`:** Strictly above-the-neck **Head Parts** (`Head`, `Eyes`, `Hair`, `Facial Hair`, `Brows`, `Head Attachment`) plus focused Face sliders (`Head & Jaw`, `Ears` with `elf_ears`, `Eyes & Brows` moving `eyes_default.glb` synchronously via `eyes_deltas`, `Nose`, `Mouth`), preserving `studio_face_sliders` non-destructively.
- **Tab 3 — `Outfit Studio`:**
  - **2D Skin-Tight Apparel (`body_shell.glb`):** Spawn `body_shell.glb`, open `body_uv_guide.png` in Blender's Image Editor, export blank UV PNG guides, and assign `textures/actors/humanoid/shells/*.png` (`alpha < 0.5` cutout).
  - **3D Apparel & Hair (`Conform & Batch-Build Morphs`):** Pass raw Meshy exports through `packages/oasis/blender/sanitize_meshy.py` (`0/0/0`, `<= 8k` tris), then 1-click conform to transfer region-masked canonical 53-bone weights + `female`/`slim`/`muscular`/`large` morphs with outward BVH anti-clipping clearance (`0.0 mm` poke-through), OR use `export_socket_attachment_to_glb` for local-rigged / static socket attachments.
  - **Flowing Garments (`Item.cloth_sim` Per-Vertex XPBD):** Toggle `Enable XPBD cloth_sim`, configure `pin_mode` (`top_ring` / `waistband_y` / `bone_weight`), `pin_threshold`, compliance, `world_velocity_scale`, `thickness_m`, and `collider_groups`, and preview pinned anchor vertices in Weight Paint.
- **Tab 4 — `Animation`:** Loads canonical 53-bone `OasisHumanoid` + preview character + active `.glb` clip onto Blender's Action timeline. Use the **Additive Posture Tuner** (`Pelvis Height`, `Pelvis Pitch`, `Spine/Chest Pitch`, `Neck/Head Pitch`, `Arm Abduction`) to adjust postures across all frames non-destructively, then click **`Bake Additive Offset`** and **`Export & Sync Animation`** (enforcing `< 1e-5` loop start/end quaternion parity).

## Batch Retargeting & CLI Verification
```bash
# Batch-retarget 57 non-combat UAL1/UAL2 clips onto canonical 53-bone skeleton.glb
PYTHONPATH=packages .venv/bin/python -m oasis.retarget_ual \
  --ual1 "data/oasis/libraries/Animations/UAL1_Standard.glb" \
  --ual2 "data/oasis/libraries/Animations/UAL2_Standard.glb" \
  --batch-core packages/oasis/plugins/core.oesm

# Validate, compile, and smoke-test
PYTHONPATH=packages .venv/bin/python -m oasis.cli validate && PYTHONPATH=packages .venv/bin/python -m oasis.cli compile
PYTHONPATH=packages .venv/bin/python -m oasis.cli headless-smoke --ticks 300
```
