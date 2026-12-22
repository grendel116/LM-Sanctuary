# Oasis Studio (Blender 4.2+/5.x Add-on)

Standalone, zero-MPFB2 Blender 4.2+/5.x add-on (`packages/oasis/blender/oasis_studio/`) for authoring Oasis characters, modular heads/parts, outfits (`body_shell.glb` 2D cutouts, conformed 3D garments, XPBD `cloth_sim`), and canonical 53-bone animations.

## Quick Launch (Recommended)
Click **`Open in Blender (Oasis Studio)`** on any `Actor`, `Item`, or `Animation` inside Oasis Web Builder. Blender opens directly into the matching tab (`BodySlide`, `Head & Parts`, `Outfit Studio`, or `Animation`) with live HTTP sync back to Oasis Builder via **`Export & Sync to Oasis`**.

## Manual Install (Optional)
1. Copy or symlink `packages/oasis/blender/oasis_studio` into your Blender `extensions/user_default/oasis_studio` folder (or run `packages/oasis/blender/setup_modeling_stack.ps1` on Windows).
2. In Blender: **Edit → Preferences → Add-ons** → enable **Oasis Studio**.
3. Press `N` in the 3D Viewport and select the **Oasis Studio** tab.

## 4 Focused Tabs
1. **BodySlide:** Live core sliders (`Female`, `Scale`, `Slim`, `Muscular`, `Large`), regional bipolar `-1..+1` sliders from `morphs/actors/humanoid/core_bodyslide.{yaml,npz}` (+ `.oesp` extensions), **Body Parts** (`Back`, `Tail`, `Pelvis` from `back/`, `tail/`, `pelvis/`), and **Sculpt Body (Lock Seam)** (`0.000000 m` seam lock).
2. **Head & Parts:** Focused Face sliders (`Head & Jaw`, `Ears` including `elf_ears`, `Eyes & Brows` synchronously moving `eyes_default.glb` via `eyes_deltas`, `Nose`, `Mouth`) and **Head Parts** (`Head`, `Eyes`, `Hair`, `Facial Hair`, `Brows`, `Head Attachment` from `heads/`, `eyes/`, `hair/`, `facial_hair/`, `brows/`, `head_mount/`).
3. **Outfit Studio:** Reference humanoid mannequin + live fit test sliders, 1-click **Conform & Batch-Build Morphs**, `body_shell.glb` + `body_uv_guide.png` 2D cutout workflow, Weight Paint toggle, and `cloth_sim` pin preview.
4. **Animation:** Canonical 53-bone `OasisHumanoid` timeline loader + non-destructive **Additive Posture Tuner** (`Pelvis Height`, `Pelvis Pitch`, `Spine/Chest Pitch`, `Neck/Head Pitch`, `Arm Abduction`) with seamless loop closure export.
