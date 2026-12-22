"""Paper-doll hair reference template generator + shared VFS actor asset resolver.

Usage:
    PYTHONPATH=packages .venv/bin/python -m oasis.tools.hair_pipeline \
        --out-dir data/tmp/scratch/hair_templates
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
ROOT_DIR = _REPO_ROOT
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_PKGS_ROOT = _REPO_ROOT / "packages"
if str(_PKGS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKGS_ROOT))

Z_MIN_M = 1.05
Z_MAX_M = 1.90
ORTHO_SCALE_M = Z_MAX_M - Z_MIN_M
CENTER_Z_M = 0.5 * (Z_MIN_M + Z_MAX_M)
EXCLUDED_ACTOR_SLOTS = {"hair", "facial_hair", "head_mount", "back", "wings", "tail", "pelvis", "genital", "pelvis_attachment"}


def _default_loadorder_path(repo_root: Path) -> Path:
    data_lo = repo_root / "data/oasis/plugins/loadorder.yaml"
    if data_lo.is_file():
        return data_lo
    return repo_root / "packages/oasis/plugins/loadorder.yaml"


def _load_catalog(repo_root: Path, loadorder_path: Path | None = None) -> dict[str, Any]:
    from oasis import vfs
    from shell.paths import OASIS_DATA_DIR, OASIS_PLUGINS_DIR

    lo = loadorder_path or _default_loadorder_path(repo_root)
    plugins_dir = repo_root / "packages/oasis/plugins"
    user_plugins_dir = repo_root / "data/oasis/plugins"
    if not plugins_dir.is_dir():
        plugins_dir = OASIS_PLUGINS_DIR
    if not user_plugins_dir.is_dir():
        user_plugins_dir = OASIS_DATA_DIR / "plugins"
    return vfs.scan_two_tier_catalog(lo, plugins_dir=plugins_dir, user_plugins_dir=user_plugins_dir)


def resolve_actor_reference_assets(
    actor_spec: str,
    *,
    repo_root: Path = ROOT_DIR,
    loadorder_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve core body/head/eyes/skeleton VFS paths & body_morphs for a preset or Actor FormID."""
    from oasis import vfs
    lo = loadorder_path or _default_loadorder_path(repo_root)
    plugins_dir = repo_root / "packages/oasis/plugins"
    user_plugins_dir = repo_root / "data/oasis/plugins"

    def _res(rel: str | None) -> str | None:
        if not rel:
            return None
        p = vfs.resolve_vfs_asset(rel, lo, plugins_dir=plugins_dir, user_plugins_dir=user_plugins_dir)
        return str(p) if p is not None else None

    spec = str(actor_spec or "").strip()
    if spec in ("core:female", "core:male"):
        is_fem = spec == "core:female"
        return {
            "spec": spec,
            "body_glb": _res("meshes/actors/humanoid/body_base.glb"),
            "head_glb": _res("meshes/actors/humanoid/heads/head_default.glb"),
            "eyes_glb": _res("meshes/actors/humanoid/eyes/eyes_default.glb"),
            "back_glb": None,
            "skeleton_glb": _res("meshes/actors/humanoid/skeleton.glb"),
            "body_morphs": {"female": 1.0} if is_fem else {},
        }

    catalog = _load_catalog(repo_root, lo)
    records_raw = catalog.get("records") or {}
    records = records_raw.values() if isinstance(records_raw, dict) else records_raw
    rec = next(
        (
            r for r in records
            if isinstance(r, dict)
            and r.get("record_type") == "Actor"
            and (r.get("editor_id") == spec or str(r.get("editor_id") or "").endswith(f":{spec}"))
            and not r.get("deleted")
        ),
        None,
    )
    if rec is None:
        raise KeyError(f"Actor record not found in VFS catalog: {spec!r}")
    data = rec.get("data") or {}
    bm = data.get("body_meshes") or {}

    def _slot_vpath(key: str) -> str | None:
        entry = bm.get(key)
        if isinstance(entry, str):
            return entry
        if isinstance(entry, dict):
            return entry.get("path")
        return None

    return {
        "spec": str(rec.get("editor_id") or spec),
        "body_glb": _res(_slot_vpath("body") or "meshes/actors/humanoid/body_base.glb"),
        "head_glb": _res(_slot_vpath("head") or "meshes/actors/humanoid/heads/head_default.glb"),
        "eyes_glb": _res(_slot_vpath("eyes") or "meshes/actors/humanoid/eyes/eyes_default.glb"),
        "back_glb": _res(_slot_vpath("back") or _slot_vpath("wings")),
        "skeleton_glb": _res(data.get("skeleton_path") or "meshes/actors/humanoid/skeleton.glb"),
        "body_morphs": {str(k): float(v) for k, v in (data.get("body_morphs") or {}).items()},
    }


def composite_templates(panel_jobs: list[dict[str, Any]], calibration_path: Path) -> None:
    """Composite transparent RGBA Blender renders onto pure flat #DCDCDC PNGs."""
    from PIL import Image

    bg_rgb = (220, 220, 220)
    for job in panel_jobs:
        mode = job["mode"]
        out_png = Path(job["out_png"])
        out_png.parent.mkdir(parents=True, exist_ok=True)
        if mode == "front":
            fg = Image.open(job["front_raw"]).convert("RGBA")
            canvas = Image.new("RGBA", fg.size, (*bg_rgb, 255))
            canvas.alpha_composite(fg)
            canvas.convert("RGB").save(out_png)
            Path(job["front_raw"]).unlink(missing_ok=True)
        elif mode == "front_side":
            fg_f = Image.open(job["front_raw"]).convert("RGBA")
            fg_s = Image.open(job["side_raw"]).convert("RGBA")
            w = fg_f.width + fg_s.width
            h = max(fg_f.height, fg_s.height)
            canvas = Image.new("RGBA", (w, h), (*bg_rgb, 255))
            canvas.alpha_composite(fg_f, (0, 0))
            canvas.alpha_composite(fg_s, (fg_f.width, 0))
            canvas.convert("RGB").save(out_png)
            Path(job["front_raw"]).unlink(missing_ok=True)
            Path(job["side_raw"]).unlink(missing_ok=True)

    if calibration_path.is_file():
        cal = json.loads(calibration_path.read_text(encoding="utf-8"))
        for k, entry in (cal.get("templates") or {}).items():
            entry["z_min_m"] = Z_MIN_M
            entry["z_max_m"] = Z_MAX_M
            entry["ortho_scale_m"] = round(float(ORTHO_SCALE_M), 4)
            entry["center_z_m"] = CENTER_Z_M
        calibration_path.write_text(json.dumps(cal, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Headless Blender Worker Section
# ---------------------------------------------------------------------------

def _blender_import_baked(glb_path: Path, name: str, morphs: dict[str, float]) -> Any:
    import bpy
    import numpy as np
    from mathutils import Matrix

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))
    added = [o for o in bpy.data.objects if o not in before]
    meshes = [
        o for o in added
        if o.type == "MESH" and not o.name.startswith(("Icosphere", "glTF_not_exported"))
    ]
    if not meshes:
        meshes = [o for o in added if o.type == "MESH"]
    obj = max(meshes, key=lambda o: len(o.data.vertices))
    bpy.context.view_layer.update()
    world_bake = obj.matrix_world.copy()
    if obj.parent:
        obj.parent = None
    for other in added:
        if other != obj:
            bpy.data.objects.remove(other, do_unlink=True)
    obj.name = name
    obj.matrix_world = Matrix.Identity(4)

    kb = getattr(obj.data, "shape_keys", None)
    if kb and "Basis" in kb.key_blocks:
        n_v = len(obj.data.vertices)
        pos = np.empty(n_v * 3, dtype=np.float32)
        kb.key_blocks["Basis"].data.foreach_get("co", pos)
        basis = pos.copy()
        w_fem = max(0.0, min(1.0, float(morphs.get("female", 0.0))))
        handled: set[str] = set()
        eff_w: dict[str, float] = {}
        for bk, fk in (("slim", "female_slim"), ("muscular", "female_muscular"), ("large", "female_large")):
            if fk in kb.key_blocks:
                wb = max(0.0, min(1.0, float(morphs.get(bk, 0.0))))
                wdf = max(0.0, min(1.0, float(morphs.get(fk, 0.0))))
                eff_w[bk] = (1.0 - w_fem) * wb
                eff_w[fk] = min(1.0, w_fem * wb + wdf)
                handled.update((bk, fk))
        for kblk in kb.key_blocks:
            if kblk.name == "Basis" or kblk.name in handled:
                continue
            eff_w[kblk.name] = max(0.0, min(1.0, float(morphs.get(kblk.name, 0.0))))
        buf = np.empty(n_v * 3, dtype=np.float32)
        for kname, w in eff_w.items():
            if w > 1e-6 and kname in kb.key_blocks:
                kb.key_blocks[kname].data.foreach_get("co", buf)
                pos += (buf - basis) * w
        for mod in list(obj.modifiers):
            obj.modifiers.remove(mod)
        obj.shape_key_clear()
        obj.data.vertices.foreach_set("co", pos)
        obj.data.update()
    else:
        for mod in list(obj.modifiers):
            obj.modifiers.remove(mod)

    if world_bake.to_translation().length > 1e-6 or world_bake.to_quaternion().angle > 1e-5:
        obj.data.transform(world_bake)
        obj.data.update()
    return obj


def _measure_head_landmarks(head_obj: Any, body_obj: Any, head_mount_bl: Any) -> dict[str, Any]:
    hm_pos = head_mount_bl.to_translation()
    h_vs = [v.co.copy() for v in head_obj.data.vertices]
    b_vs = [v.co.copy() for v in body_obj.data.vertices]

    crown_z = max(v.z for v in h_vs)
    upper_cran = [v for v in h_vs if v.z >= hm_pos.z - 0.015]
    cran_half_w = max((abs(v.x) for v in upper_cran), default=0.078)
    cran_y_min = min((v.y for v in upper_cran), default=-0.10)
    cran_y_max = max((v.y for v in upper_cran), default=0.10)

    # Ear detection: vertices protruding laterally outside cranial width in ear vertical band
    ear_thresh_x = cran_half_w * 0.96
    ear_vs = [v for v in h_vs if abs(v.x) > ear_thresh_x and hm_pos.z - 0.12 <= v.z <= hm_pos.z + 0.03]
    if not ear_vs:
        ear_vs = [v for v in h_vs if abs(v.x) > 0.074 and hm_pos.z - 0.11 <= v.z <= hm_pos.z + 0.02]

    ear_max_abs_x = max((abs(v.x) for v in ear_vs), default=cran_half_w + 0.015)
    ear_z_min = min((v.z for v in ear_vs), default=hm_pos.z - 0.085)
    ear_z_max = max((v.z for v in ear_vs), default=hm_pos.z + 0.005)
    ear_y_min = min((v.y for v in ear_vs), default=-0.02)
    ear_y_max = max((v.y for v in ear_vs), default=0.02)

    chin_vs = [v for v in h_vs if v.y < -0.055]
    chin_z = min(v.z for v in chin_vs) if chin_vs else hm_pos.z - 0.165
    face_front_y = min(v.y for v in h_vs)
    sh_band = [v for v in b_vs if hm_pos.z - 0.34 <= v.z <= hm_pos.z - 0.23 and abs(v.x) < 0.28]
    shoulder_z = sum(v.z for v in sh_band) / max(1, len(sh_band)) if sh_band else hm_pos.z - 0.27
    shoulder_half_w = max((abs(v.x) for v in sh_band), default=0.19)

    jaw_z_min = min(v.z for v in h_vs)
    return {
        "head_mount_blender_zup": [round(float(hm_pos.x), 5), round(float(hm_pos.y), 5), round(float(hm_pos.z), 5)],
        "head_mount_gltf_yup": [round(float(hm_pos.x), 5), round(float(hm_pos.z), 5), round(float(-hm_pos.y), 5)],
        "head_min_z_m": round(float(jaw_z_min), 5),
        "crown_apex_z_m": round(float(crown_z), 5),
        "cranium_half_width_m": round(float(cran_half_w), 5),
        "cranium_y_bounds_bl": [round(float(cran_y_min), 5), round(float(cran_y_max), 5)],
        "forehead_front_y_bl": round(float(face_front_y), 5),
        "ear_tip_half_width_m": round(float(ear_max_abs_x), 5),
        "ear_z_bounds_m": [round(float(ear_z_min), 5), round(float(ear_z_max), 5)],
        "ear_y_bounds_bl": [round(float(ear_y_min), 5), round(float(ear_y_max), 5)],
        "ear_lobe_rel_head_mount_z_m": round(float(ear_z_min - hm_pos.z), 5),
        "chin_z_m": round(float(chin_z), 5),
        "shoulder_z_m": round(float(shoulder_z), 5),
        "shoulder_half_width_m": round(float(shoulder_half_w), 5),
    }


def _blender_worker(manifest_path: Path) -> None:
    import bpy
    from mathutils import Vector

    if str(ROOT_DIR / "packages") not in sys.path:
        sys.path.insert(0, str(ROOT_DIR / "packages"))
    from oasis.blender.oasis_studio import rig_ops

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    calibration: dict[str, Any] = {
        "projection": {
            "type": "ORTHOGRAPHIC",
            "ortho_scale_m": round(float(ORTHO_SCALE_M), 4),
            "z_min_m": Z_MIN_M,
            "z_max_m": Z_MAX_M,
            "center_z_m": CENTER_Z_M,
            "front_view_resolution": [1536, 1536],
            "front_side_view_resolution": [2048, 1024],
            "background_hex": "#DCDCDC",
        },
        "templates": {},
    }

    for entry in manifest["actors"]:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        scene.unit_settings.system = "METRIC"
        scene.unit_settings.scale_length = 1.0

        morphs = entry.get("body_morphs") or {}
        body_obj = _blender_import_baked(Path(entry["body_glb"]), "TemplateBody", morphs)
        head_obj = _blender_import_baked(Path(entry["head_glb"]), "TemplateHead", morphs)
        eyes_obj = _blender_import_baked(Path(entry["eyes_glb"]), "TemplateEyes", morphs) if entry.get("eyes_glb") else None

        skel_path = Path(entry["skeleton_glb"])
        w_fem = float(morphs.get("female", 0.0))
        _, head_mount_bl = rig_ops.resolve_socket_bl_matrix(skel_path, "head_mount", female_weight=w_fem)

        # Medium-tone velvety clay-matte mannequin so sculptural face/ear/clavicle relief never blows out
        clay_mat = bpy.data.materials.new("ClayMatteMannequin")
        clay_mat.use_nodes = True
        bsdf = next((n for n in clay_mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.42, 0.40, 0.39, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.80
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.18

        eye_mat = bpy.data.materials.new("ClayMatteEye")
        eye_mat.use_nodes = True
        bsdf_e = next((n for n in eye_mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf_e:
            bsdf_e.inputs["Base Color"].default_value = (0.28, 0.26, 0.27, 1.0)
            bsdf_e.inputs["Roughness"].default_value = 0.45

        for m_obj, m_use in ((body_obj, clay_mat), (head_obj, clay_mat), (eyes_obj, eye_mat)):
            if m_obj is None:
                continue
            m_obj.data.materials.clear()
            m_obj.data.materials.append(m_use)
            for p in m_obj.data.polygons:
                p.use_smooth = True

        landmarks = _measure_head_landmarks(head_obj, body_obj, head_mount_bl)
        calibration["templates"][entry["key"]] = {
            "actor_spec": entry["spec"],
            **landmarks,
        }

        engines = [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
        scene.render.engine = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in engines else "CYCLES"
        if scene.render.engine == "CYCLES":
            scene.cycles.samples = 24
        scene.render.film_transparent = True
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.view_settings.view_transform = "Standard"

        world = bpy.data.worlds.new("TemplateWorld")
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs["Color"].default_value = (0.72, 0.72, 0.74, 1.0)
            bg.inputs["Strength"].default_value = 0.22
        scene.world = world

        # Sculptural 3-point studio lighting (35-deg top-right key, soft cool fill, gentle rim)
        for lname, loc, rot, eng in [
            ("Key", (1.4, -2.0, 2.35), (math.radians(56), 0.0, math.radians(34)), 24.0),
            ("Fill", (-1.6, -1.7, 1.75), (math.radians(74), 0.0, math.radians(-42)), 9.5),
            ("Rim", (0.1, 1.8, 2.25), (math.radians(-42), 0.0, math.radians(180)), 14.0),
        ]:
            ld = bpy.data.lights.new(lname, type="AREA")
            ld.energy = eng
            ld.size = 1.8
            lo = bpy.data.objects.new(lname, ld)
            lo.location = loc
            lo.rotation_euler = rot
            scene.collection.objects.link(lo)

        cam_data = bpy.data.cameras.new("OrthoTemplateCam")
        cam_data.type = "ORTHO"
        cam_data.ortho_scale = ORTHO_SCALE_M
        cam_data.clip_start = 0.05
        cam_data.clip_end = 20.0
        cam_obj = bpy.data.objects.new("OrthoTemplateCam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj

        tgt = Vector((0.0, 0.0, CENTER_Z_M))
        for render_job in entry["renders"]:
            view_dir = Vector(render_job["eye"])
            cam_obj.location = view_dir
            cam_obj.rotation_euler = (tgt - view_dir).normalized().to_track_quat("-Z", "Y").to_euler()
            scene.render.resolution_x = int(render_job["res"][0])
            scene.render.resolution_y = int(render_job["res"][1])
            scene.render.filepath = str(render_job["raw_png"])
            bpy.ops.render.render(write_still=True)

    cal_path = Path(manifest["calibration_path"])
    cal_path.parent.mkdir(parents=True, exist_ok=True)
    cal_path.write_text(json.dumps(calibration, indent=2), encoding="utf-8")


def generate_default_templates(
    out_dir: Path,
    *,
    repo_root: Path = ROOT_DIR,
    blender_exe: str | Path | None = None,
) -> dict[str, Path]:
    """Render all canonical torso-up orthographic hair templates and calibration JSON."""
    from oasis import forge3d

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dcc = str(blender_exe or forge3d.detect_dcc_executable() or "blender")

    specs = [
        ("core_female", "core:female", True),
        ("sebile", "sanctuary:actor_sebile", True),
        ("core_male", "core:male", False),
    ]

    tmp_dir = out_dir / "_tmp_work"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        actor_jobs = []
        comp_jobs = []
        output_paths: dict[str, Path] = {}

        for key, spec, include_front_side in specs:
            assets = resolve_actor_reference_assets(spec, repo_root=repo_root)
            front_out = out_dir / f"{key}_torso_up_front.png"
            front_raw = tmp_dir / f"{key}_front_1536.png"
            renders = [
                {"eye": [0.0, -2.5, CENTER_Z_M], "res": [1536, 1536], "raw_png": str(front_raw)},
            ]
            comp_jobs.append({"mode": "front", "front_raw": str(front_raw), "out_png": str(front_out)})
            output_paths[f"{key}_front"] = front_out

            if include_front_side:
                fs_out = out_dir / f"{key}_torso_up_front_side.png"
                fs_front_raw = tmp_dir / f"{key}_fs_front_1024.png"
                fs_side_raw = tmp_dir / f"{key}_fs_side_1024.png"
                renders.extend([
                    {"eye": [0.0, -2.5, CENTER_Z_M], "res": [1024, 1024], "raw_png": str(fs_front_raw)},
                    {"eye": [-2.5, 0.0, CENTER_Z_M], "res": [1024, 1024], "raw_png": str(fs_side_raw)},
                ])
                comp_jobs.append({
                    "mode": "front_side",
                    "front_raw": str(fs_front_raw),
                    "side_raw": str(fs_side_raw),
                    "out_png": str(fs_out),
                })
                output_paths[f"{key}_front_side"] = fs_out

            actor_jobs.append({"key": key, **assets, "renders": renders})

        cal_path = out_dir / "template_calibration.json"
        manifest_path = tmp_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps({"actors": actor_jobs, "calibration_path": str(cal_path)}, indent=2),
            encoding="utf-8",
        )
        cmd = [
            dcc,
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            str(Path(__file__).resolve()),
            "--",
            "--blender-worker",
            "--manifest",
            str(manifest_path),
        ]
        res = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Blender template render failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")

        composite_templates(comp_jobs, cal_path)
        output_paths["calibration"] = cal_path
        return output_paths
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    if "--blender-worker" in sys.argv:
        p = argparse.ArgumentParser()
        p.add_argument("--blender-worker", action="store_true")
        p.add_argument("--manifest", required=True)
        args = p.parse_args(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
        _blender_worker(Path(args.manifest))
        return 0

    p = argparse.ArgumentParser(description="Generate orthographic torso-up hair concepting templates.")
    p.add_argument("--out-dir", default="data/tmp/scratch/hair_templates", help="Directory to write PNGs & calibration JSON.")
    args = p.parse_args(argv)
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = (ROOT_DIR / out_dir).resolve()
    paths = generate_default_templates(out_dir, repo_root=ROOT_DIR)
    print(json.dumps({k: str(v) for k, v in paths.items()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
