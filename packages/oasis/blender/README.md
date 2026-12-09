# Sanctuary Oasis Tools (Blender 5.3 Extension)

Native Blender 5.3 add-on for authoring LM-Sanctuary animations, character `.glb` meshes/textures, and recompiling `world.opak`.

## Install
Run from PowerShell:
```powershell
.\packages\oasis\blender\install_blender_extension.ps1
```
Then in **Blender 5.3**: **Edit → Preferences → Add-ons** → enable **Sanctuary Oasis Tools**, and press `N` in the 3D Viewport to open the **Sanctuary** sidebar tab.

## Asset libraries
Reference animation and sound assets are in `data/oasis/libraries/` in the repository, for example `C:\LLM\LM-Sanctuary\data\oasis\libraries`. The `Animations` and `Sounds` folders contain source assets and their accompanying documentation.

## Plugin content
- `core.oesm`: shared engine assets, humanoid rigs, animations, weapons, and Visitor.
- `sanctuary.oesp`: Sebile, the Sanctuary room, its furnishings, and its atmosphere.
- `staging.oesl`: local edits and overrides.

The plugin move changes the editor IDs and compiled Form IDs of the moved records. Existing external references and saves using the old IDs may need updating. Restart Sanctuary and reopen affected Blender files after the move.

Rebuild `world.opak` after changing plugin content; separate record files do not make compilation automatic or incremental. Packing re-exports a staged `.blend` animation only if its YAML is missing or older than the `.blend`.

## Workflow
1. **Repo & Rig**: Click **Import Oasis Humanoid Rig** (builds `OasisHumanoid` with 1:1 Oasis local bone frames; secondary physics/hair/cloth bones are grouped in the `Physics / Secondary` bone collection), then **Import Meshes** (`Female (Sebile)` or `Male (Visitor)`).
2. **Animations (YAML)**: Pick any clip (`jog_left`, `stroll_fwd`, `idle_breathe`, etc.), click **Import Clip**, edit in Blender's Action/Graph Editor, and click **Export Override** to write `packages/oasis/plugins/staging.oesl/records/animations/<clip_name>.yaml` with gimbal-lock-free `rot_quat` + `rot_deg`.
3. **Character Models & Textures**: Edit meshes/materials/textures, set the relative path under `staging.oesl/`, select the mesh(es), and click **Export Selected to GLB** (`+Y up`, tangents, shape keys/morphs, skinning, textures).
4. **Build & Test**: Click **Pack `world.opak`** to run `forge-pack.exe build` right from Blender.
