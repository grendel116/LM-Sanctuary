"""Deterministic Oasis Engine & 3D Forge CLI (`python -m oasis.cli <subcommand>`)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from shell.paths import ROOT_DIR, SANCTUARY_DIR, ensure_packages_path

ensure_packages_path()

READONLY_SUBCOMMANDS: frozenset[str] = frozenset({
    "perceive",
    "inspect",
    "inspect-glb",
    "inspect_glb",
    "list-forms",
    "list_forms",
    "validate",
    "simulate",
    "headless-smoke",
    "headless_smoke",
    "modeling-status",
    "modeling_status",
    "render-inspection",
    "render_inspection",
    "audit-assets",
    "audit_assets",
})


def _resolve_input_path(raw_path: str) -> Path:
    cand = Path(str(raw_path or "").strip()).expanduser()
    if cand.is_absolute():
        return cand.resolve()
    for base in (ROOT_DIR, SANCTUARY_DIR):
        probe = (base / cand).resolve()
        if probe.is_file():
            return probe
    return (ROOT_DIR / cand).resolve()


def _parse_float_list(raw: str | Sequence[float] | None) -> list[float] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        return [float(x) for x in raw]
    text = str(raw).strip()
    if not text:
        return None
    if text.startswith("["):
        return [float(x) for x in json.loads(text)]
    return [float(part.strip()) for part in text.split(",") if part.strip()]


def perceive_actor(actor_id: str = "sebile_01", cell_id: str = "sanctuary:cell_sanctuary_pool") -> dict[str, Any]:
    import requests
    from oasis.routes.oasis import GAME_IPC_URL, game_status_dict, run_headless_simulation

    if game_status_dict().get("running"):
        return requests.get(f"{GAME_IPC_URL}/actor/perceive?actor={actor_id}", timeout=3.0).json()
    rep = run_headless_simulation(cell_id=cell_id, ticks=0)
    return {
        "mode": "offline_preview",
        "actor": next((a for a in rep.get("final_actors", []) if a.get("ref_id") == actor_id), None),
    }


def act_actor(
    intent_action: str = "idle",
    *,
    actor_id: str = "sebile_01",
    target_pos: list[float] | None = None,
    target_id: str | None = None,
    intensity: float | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    import requests
    from oasis.routes.oasis import GAME_IPC_URL, game_status_dict

    if not game_status_dict().get("running"):
        raise RuntimeError("Oasis window is not running. Click 'Launch Oasis' first.")
    payload: dict[str, Any] = {
        "actor_id": actor_id,
        "action": str(intent_action or "idle").strip().lower(),
    }
    if target_pos is not None:
        payload["target"] = target_pos
    if target_id:
        payload["target_id"] = target_id
    if intensity is not None:
        payload["intensity"] = float(intensity)
    if text:
        payload["kind" if payload["action"] == "gesture" else "text"] = text
    return requests.post(f"{GAME_IPC_URL}/actor/intent", json=payload, timeout=3.0).json()


def _exec_run_blender_script(script_path: str | None, code_text: str | None, glb_path: str | None) -> dict[str, Any]:
    from oasis import forge3d

    dcc_exe = forge3d.detect_dcc_executable()
    if not dcc_exe:
        raise RuntimeError("Blender executable not found. Set BLENDER_EXE or install Blender.")
    if script_path:
        script_file = _resolve_input_path(script_path)
        if not script_file.is_file():
            raise FileNotFoundError(f"Blender script not found: {script_file}")
    elif code_text and str(code_text).strip():
        script_file = ROOT_DIR / "data" / "oasis" / "dcc_staging" / "objects" / "_run_script.py"
        script_file.parent.mkdir(parents=True, exist_ok=True)
        script_file.write_text(str(code_text), encoding="utf-8")
    else:
        raise ValueError("--script or --code required for run-blender-script")

    proc = subprocess.run(
        [str(dcc_exe), "-b", "--factory-startup", "-P", str(script_file)],
        cwd=str(ROOT_DIR),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    glb_info = None
    if glb_path:
        out_glb = _resolve_input_path(glb_path)
        if out_glb.is_file():
            glb_info = forge3d.inspect_glb_bytes(out_glb.read_bytes())
    if proc.returncode != 0:
        tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1500:]
        raise RuntimeError(f"Blender exited with code {proc.returncode}: {tail}")
    return {
        "ok": True,
        "exit_code": proc.returncode,
        "script_path": str(script_file),
        "stdout_tail": (proc.stdout or "")[-1500:],
        "stderr_tail": (proc.stderr or "")[-1500:],
        "glb_info": glb_info,
    }


def _exec_override_mesh(
    editor_id: str,
    glb_path: str,
    *,
    ground_y: bool = True,
    primary_element: str = "AlSi",
    mass_mg: int = 5000000,
) -> dict[str, Any]:
    from oasis import forge3d
    from oasis.routes import oasis as oasis_routes

    rec = oasis_routes.inspect_form_detailed(editor_id)
    mesh_rel = str((rec.get("data") or {}).get("mesh_path") or "").replace("\\", "/").lstrip("/")
    if not mesh_rel or ".." in mesh_rel.split("/"):
        raise ValueError(f"Form '{editor_id}' has no valid data.mesh_path")
    src = _resolve_input_path(glb_path)
    if not src.is_file():
        raise FileNotFoundError(f"GLB file not found: {src}")

    raw_glb = src.read_bytes()
    extracted_maps = forge3d.extract_glb_textures(raw_glb)
    norm_bytes, vert_count, dims, parts = forge3d.prepare_oasis_glb_bytes(raw_glb, ground_y=ground_y)
    payload = oasis_routes._read_opak_payload() if extracted_maps else {}
    all_records = payload.get("records", [])

    def _tx() -> dict[str, Any]:
        staging_dir = oasis_routes._ensure_staging_plugin()
        dst = staging_dir / mesh_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(norm_bytes)
        tex_vpaths: dict[str, str | None] = {}
        if extracted_maps:
            slug = forge3d._slug(editor_id or "asset")
            tex_vpaths = forge3d.write_texture_maps_to_staging(staging_dir, slug, extracted_maps)
            forge3d.apply_forged_assets_to_record(
                editor_id=editor_id,
                item_class=str((rec.get("data") or {}).get("item_class") or "Furniture"),
                primary_element=primary_element,
                mass_mg=mass_mg,
                dimensions_m=None,
                mesh_vpath=None,
                diffuse_vpath=tex_vpaths.get("d"),
                normal_vpath=tex_vpaths.get("n"),
                pbr_vpath=tex_vpaths.get("pbr"),
                emissive_vpath=tex_vpaths.get("e"),
                existing_records=all_records,
                ensure_staging_fn=oasis_routes._ensure_staging_plugin,
                next_local_id_fn=oasis_routes._next_staging_local_id,
                safe_stem_fn=oasis_routes._safe_file_stem,
            )
        return {
            "staging_file": str(dst),
            "texture_vpaths": {k: v for k, v in tex_vpaths.items() if v},
        }

    tx_res = oasis_routes._run_staging_tx(_tx)
    compile_res = oasis_routes.compile_world()
    info = forge3d.inspect_glb_bytes(norm_bytes)
    return {
        "ok": True,
        "editor_id": editor_id,
        "mesh_vpath": mesh_rel,
        "staging_file": tx_res["staging_file"],
        "texture_vpaths": tx_res["texture_vpaths"],
        "vertex_count": vert_count,
        "dimensions_m": dims,
        "bounds_min": info["bounds_min"],
        "bounds_max": info["bounds_max"],
        "grounded_y": info["grounded_y"],
        "has_uvs": info["has_uvs"],
        "parts": parts,
        "compile": compile_res,
    }


def _exec_import_forged_glb(
    raw_eid: str,
    glb_path: str,
    *,
    ground_y: bool = True,
    item_class: str = "Furniture",
    primary_element: str = "AlSi",
    mass_mg: int = 5000000,
) -> dict[str, Any]:
    from oasis import forge3d
    from oasis.routes import oasis as oasis_routes

    src = _resolve_input_path(glb_path)
    if not src.is_file():
        raise FileNotFoundError(f"GLB file not found: {src}")
    raw_glb = src.read_bytes()
    extracted_maps = forge3d.extract_glb_textures(raw_glb)
    norm_bytes, vert_count, dims, parts = forge3d.prepare_oasis_glb_bytes(raw_glb, ground_y=ground_y)
    payload = oasis_routes._read_opak_payload()
    all_records = payload.get("records", [])
    existing = next((r for r in all_records if r.get("editor_id") == raw_eid and not r.get("deleted")), None)
    editor_id = raw_eid if existing else oasis_routes._normalize_new_editor_id(raw_eid)

    def _tx() -> dict[str, Any]:
        staging_dir = oasis_routes._ensure_staging_plugin()
        slug = forge3d._slug(editor_id)
        mesh_vpath = f"meshes/forged/{slug}_{forge3d.short_content_hash(norm_bytes)}.glb"
        mesh_abs = staging_dir / mesh_vpath
        mesh_abs.parent.mkdir(parents=True, exist_ok=True)
        mesh_abs.write_bytes(norm_bytes)
        vpaths = forge3d.write_texture_maps_to_staging(staging_dir, slug, extracted_maps)
        forge3d.apply_forged_assets_to_record(
            editor_id=editor_id,
            item_class=item_class,
            primary_element=primary_element,
            mass_mg=mass_mg,
            dimensions_m=dims,
            mesh_vpath=mesh_vpath,
            diffuse_vpath=vpaths["d"],
            normal_vpath=vpaths["n"],
            pbr_vpath=vpaths["pbr"],
            emissive_vpath=vpaths["e"],
            existing_records=all_records,
            ensure_staging_fn=oasis_routes._ensure_staging_plugin,
            next_local_id_fn=oasis_routes._next_staging_local_id,
            safe_stem_fn=oasis_routes._safe_file_stem,
        )
        return {
            "ok": True,
            "editor_id": editor_id,
            "mesh_vpath": mesh_vpath,
            "texture_vpaths": {k: v for k, v in vpaths.items() if v},
            "vertex_count": vert_count,
            "dimensions_m": dims,
            "parts": parts,
        }

    return oasis_routes._run_staging_tx(_tx)


def _exec_bake_pbr_maps(
    editor_id: str,
    glb_path: str | None = None,
    *,
    resolution: int = 1024,
    ao_distance: float = 0.45,
    repack_uvs: bool = False,
    ground_y: bool = True,
    item_class: str = "Furniture",
    primary_element: str = "AlSi",
    mass_mg: int = 5000000,
) -> dict[str, Any]:
    from oasis import forge3d
    from oasis.routes import oasis as oasis_routes

    payload = oasis_routes._read_opak_payload()
    all_records = payload.get("records", [])
    existing = next((r for r in all_records if r.get("editor_id") == editor_id and not r.get("deleted")), None)
    if not existing:
        raise ValueError(f"Record '{editor_id}' not found")

    if glb_path:
        src = _resolve_input_path(glb_path)
    else:
        mesh_rel = str((existing.get("data") or {}).get("mesh_path") or "").replace("\\", "/").lstrip("/")
        if not mesh_rel:
            raise ValueError(f"Record '{editor_id}' has no mesh_path; provide --glb (.glb or .blend)")
        src = oasis_routes._resolve_vfs_file(mesh_rel) or (oasis_routes.PLUGINS_DIR / "core.oesm" / mesh_rel)
    if not src.is_file():
        raise FileNotFoundError(f"Bake input file not found: {src}")

    slug = forge3d._slug(editor_id)
    with tempfile.TemporaryDirectory(prefix="oasis_bake_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        out_glb = tmp_root / f"{slug}_baked.glb"
        bake_info = forge3d.bake_pbr_maps_headless(
            input_path=src,
            out_dir=tmp_root,
            slug=slug,
            resolution=resolution,
            ao_distance=ao_distance,
            repack_uvs=repack_uvs,
            export_glb_path=out_glb,
        )
        maps = {
            "d": Path(bake_info["diffuse_path"]).read_bytes(),
            "n": Path(bake_info["normal_path"]).read_bytes(),
            "pbr": Path(bake_info["pbr_path"]).read_bytes(),
        }
        baked_glb_bytes, vert_count, dims, parts = forge3d.prepare_oasis_glb_bytes(
            out_glb.read_bytes(), ground_y=ground_y
        )

    def _tx() -> dict[str, Any]:
        staging_dir = oasis_routes._ensure_staging_plugin()
        mesh_vpath: str | None = None
        if bake_info.get("uvs_generated") or repack_uvs or glb_path:
            mh = forge3d.short_content_hash(baked_glb_bytes)
            mesh_vpath = f"meshes/forged/{slug}_{mh}.glb"
            mp = staging_dir / mesh_vpath
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_bytes(baked_glb_bytes)
        vpaths = forge3d.write_texture_maps_to_staging(staging_dir, slug, maps)
        forge3d.apply_forged_assets_to_record(
            editor_id=editor_id,
            item_class=str((existing.get("data") or {}).get("item_class") or item_class),
            primary_element=primary_element,
            mass_mg=mass_mg,
            dimensions_m=dims if mesh_vpath else None,
            mesh_vpath=mesh_vpath,
            diffuse_vpath=vpaths["d"],
            normal_vpath=vpaths["n"],
            pbr_vpath=vpaths["pbr"],
            existing_records=all_records,
            ensure_staging_fn=oasis_routes._ensure_staging_plugin,
            next_local_id_fn=oasis_routes._next_staging_local_id,
            safe_stem_fn=oasis_routes._safe_file_stem,
        )
        return {"mesh_vpath": mesh_vpath, "texture_vpaths": {k: v for k, v in vpaths.items() if v}}

    staged = oasis_routes._run_staging_tx(_tx)
    compile_res = oasis_routes.compile_world()
    return {
        "ok": True,
        "editor_id": editor_id,
        "backend": bake_info.get("backend"),
        "resolution": bake_info.get("resolution"),
        "uvs_generated": bake_info.get("uvs_generated"),
        "vertex_count": vert_count,
        "parts": parts,
        **staged,
        "compile": compile_res,
    }


def _exec_conform_clothing(
    clothing_path_raw: str,
    body_path_raw: str,
    out_path_raw: str | None = None,
    *,
    region: str = "auto",
    min_clearance: float | None = None,
    transfer_weights: bool = False,
    preserve_cloth_weights: bool = True,
) -> dict[str, Any]:
    from oasis import anim_io, clothing_morph
    from oasis.routes import oasis as oasis_routes

    cloth_src = _resolve_input_path(clothing_path_raw)
    if not cloth_src.is_file():
        raise FileNotFoundError(f"Clothing GLB not found: {cloth_src}")
    body_src = _resolve_input_path(body_path_raw)
    if not body_src.is_file():
        raise FileNotFoundError(f"Body GLB not found: {body_src}")
    out_path = _resolve_input_path(out_path_raw) if out_path_raw else cloth_src

    cloth_bone_indices: set[int] = set()
    if preserve_cloth_weights:
        try:
            skel = anim_io.load_skeleton_def(oasis_routes._resolve_vfs_file)
            cloth_bone_indices = {
                idx
                for idx, bone in enumerate(skel.get("bones") or [])
                if clothing_morph._is_preserved_bone_name(str(bone.get("name") or ""))
            }
        except Exception:
            cloth_bone_indices = set()

    out_bytes, report = clothing_morph.conform_clothing_glb_to_body_glb(
        cloth_src.read_bytes(),
        body_src.read_bytes(),
        region=region,
        min_clearance=min_clearance,
        transfer_weights=transfer_weights,
        preserve_cloth_weights=preserve_cloth_weights,
        cloth_bone_indices=cloth_bone_indices,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out_bytes)
    return {
        **report,
        "clothing": str(cloth_src),
        "body": str(body_src),
        "out": str(out_path),
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m oasis.cli", description="Oasis Engine & 3D Forge CLI")
    sub = p.add_subparsers(dest="subcommand", required=True)

    def _add_form_arg(sp: argparse.ArgumentParser, required: bool = False) -> None:
        sp.add_argument("--form", "--editor-id", "--form-id", dest="form", required=required, help="FormID or EditorID")

    sp_perc = sub.add_parser("perceive")
    sp_perc.add_argument("--actor", default="sebile_01")
    sp_perc.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")

    sp_act = sub.add_parser("act")
    sp_act.add_argument("--actor", default="sebile_01")
    sp_act.add_argument("--action", default="idle")
    sp_act.add_argument("--target-pos", default=None)
    sp_act.add_argument("--target-id", default=None)
    sp_act.add_argument("--intensity", type=float, default=None)
    sp_act.add_argument("--text", default=None)

    sp_insp = sub.add_parser("inspect")
    _add_form_arg(sp_insp, required=True)

    for name in ("inspect-glb", "inspect_glb"):
        sp = sub.add_parser(name)
        _add_form_arg(sp)
        sp.add_argument("--glb", default=None)

    for name in ("list-forms", "list_forms"):
        sp = sub.add_parser(name)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
        sp.add_argument("--type", dest="record_type", default="")
        sp.add_argument("--query", default="")

    for name in ("save-form", "save_form"):
        sp = sub.add_parser(name)
        _add_form_arg(sp, required=True)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
        sp.add_argument("--data", default=None, help="JSON object string")
        sp.add_argument("--data-file", default=None, help="Path to JSON file containing Form data object")
        sp.add_argument("--type", dest="record_type", default=None)
        sp.add_argument("--keywords", default=None, help="Comma-separated or JSON array of keywords")
        sp.add_argument("--disabled", choices=("true", "false"), default=None)
        sp.add_argument("--create", action="store_true")

    for name in ("revert-form", "revert_form"):
        sp = sub.add_parser(name)
        _add_form_arg(sp, required=True)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")

    for name in ("update-cell-ref", "update_cell_ref"):
        sp = sub.add_parser(name)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
        sp.add_argument("--ref", required=True)
        sp.add_argument("--base", default=None)
        sp.add_argument("--pos", default=None)
        sp.add_argument("--rot", default=None)
        sp.add_argument("--scale", type=float, default=None)
        sp.add_argument("--disabled", choices=("true", "false"), default=None)

    sub.add_parser("validate")
    sub.add_parser("compile")
    for name in ("export-schema", "export_schema", "schema"):
        sub.add_parser(name, help="Export machine-readable Oasis schema JSON from forge-pack")
    for name in ("init-plugin", "init_plugin", "new-plugin", "new_plugin"):
        sp = sub.add_parser(name, help="Scaffold a new Oasis plugin directory under data/oasis/plugins/")
        sp.add_argument("--id", required=True, help="Plugin namespace id (e.g. my_world)")
        sp.add_argument("--dir", default=None, help="Target plugin directory (defaults to data/oasis/plugins/<id>.oesp)")
        sp.add_argument("--kind", choices=("plugin", "master"), default="plugin")
        sp.add_argument("--masters", default="core", help="Comma-separated master plugin IDs")
        sp.add_argument("--author", default="Oasis Author")
        sp.add_argument("--description", default="Custom Oasis plugin.")
        sp.add_argument("--register", action="store_true", help="Register plugin in data/oasis/plugins/loadorder.yaml")
    for name in ("init-assets", "init_assets"):
        sub.add_parser(name)
    for name in ("modeling-status", "modeling_status"):
        sub.add_parser(name)

    sp_sim = sub.add_parser("simulate")
    sp_sim.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
    sp_sim.add_argument("--ticks", type=int, default=120)

    for name in ("headless-smoke", "headless_smoke"):
        sp = sub.add_parser(name)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
        sp.add_argument("--ticks", "--frames", dest="ticks", type=int, default=60)

    for name in ("run-blender-script", "run_blender_script"):
        sp = sub.add_parser(name)
        sp.add_argument("--script", default=None)
        sp.add_argument("--code", default=None)
        sp.add_argument("--glb", default=None)

    for name in ("override-mesh", "override_mesh"):
        sp = sub.add_parser(name)
        _add_form_arg(sp, required=True)
        sp.add_argument("--glb", required=True)
        sp.add_argument("--no-ground-y", action="store_true")
        sp.add_argument("--element", default="AlSi")
        sp.add_argument("--mass-mg", type=int, default=5000000)

    for name in ("import-forged-glb", "import_forged_glb"):
        sp = sub.add_parser(name)
        _add_form_arg(sp, required=True)
        sp.add_argument("--glb", required=True)
        sp.add_argument("--no-ground-y", action="store_true")
        sp.add_argument("--item-class", default="Furniture")
        sp.add_argument("--element", default="AlSi")
        sp.add_argument("--mass-mg", type=int, default=5000000)

    for name in ("import-cell-glb", "import_cell_glb"):
        sp = sub.add_parser(name)
        _add_form_arg(sp)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
        sp.add_argument("--glb", required=True)
        sp.add_argument("--display-name", default=None)
        sp.add_argument("--exterior", action="store_true")
        sp.add_argument("--element", default="AlSi")

    for name in ("bake-pbr-maps", "bake_pbr_maps"):
        sp = sub.add_parser(name)
        _add_form_arg(sp, required=True)
        sp.add_argument("--glb", default=None)
        sp.add_argument("--resolution", type=int, default=1024)
        sp.add_argument("--ao-distance", type=float, default=0.45)
        sp.add_argument("--repack-uvs", action="store_true")
        sp.add_argument("--no-ground-y", action="store_true")
        sp.add_argument("--item-class", default="Furniture")
        sp.add_argument("--element", default="AlSi")
        sp.add_argument("--mass-mg", type=int, default=5000000)

    for name in ("build-prop", "build_prop"):
        sp = sub.add_parser(name, help="One-shot Blender -> Cycles PBR bake -> Forge import/override -> headless smoke pipeline")
        _add_form_arg(sp, required=True)
        sp.add_argument("--script", default=None, help="Optional Blender Python script to run first")
        sp.add_argument("--glb", required=True, help="Output/input .glb path")
        sp.add_argument("--override", action="store_true", help="Override existing core:* Form mesh instead of creating forged Item")
        sp.add_argument("--bake", action="store_true", help="Run headless Cycles PBR map baking")
        sp.add_argument("--resolution", type=int, default=1024)
        sp.add_argument("--ao-distance", type=float, default=0.45)
        sp.add_argument("--repack-uvs", action="store_true")
        sp.add_argument("--no-ground-y", action="store_true")
        sp.add_argument("--item-class", default="Furniture")
        sp.add_argument("--element", default="AlSi")
        sp.add_argument("--mass-mg", type=int, default=5000000)
        sp.add_argument("--cell", default="sanctuary:cell_sanctuary_pool")
        sp.add_argument("--smoke-ticks", type=int, default=60)

    for name in ("conform-clothing", "conform_clothing"):
        sp = sub.add_parser(name, help="Transfer BodySlide-style morph targets (and optional skin weights) from body GLB to clothing GLB")
        sp.add_argument("--clothing", required=True, help="Input clothing .glb path")
        sp.add_argument("--body", required=True, help="Reference base body .glb path with morph targets")
        sp.add_argument("--out", default=None, help="Output .glb path (defaults to overwriting --clothing)")
        sp.add_argument("--region", default="auto", help="Anatomical region partition (auto, upper_body, lower_body, footwear, outfit, head, head_mount, hair, eyebrows, facial_hair, back, tail, pelvis)")
        sp.add_argument("--clearance", type=float, default=None, help="Minimum normal clearance in meters (default per region)")
        sp.add_argument("--transfer-weights", action="store_true", help="Transfer top-4 bone weights from body")
        sp.add_argument("--no-preserve-cloth", action="store_true", help="Do not preserve existing XPBD physics bone weights")

    for name in ("audit-assets", "audit_assets"):
        sp = sub.add_parser(name, help="Audit plugin layout, missing VFS asset refs, and Git history for moved/reverted assets")
        sp.add_argument("--query", default="", help="Optional filename/asset substring to locate on disk and in Git history")
        sp.add_argument("--git-limit", type=int, default=8, help="Max Git commits to inspect when --query is set")

    for name in ("render-inspection", "render_inspection"):
        sp = sub.add_parser(name, help="Render multi-view + wireframe inspection PNGs and run bmesh topology audit")
        _add_form_arg(sp)
        sp.add_argument("--glb", default=None, help="Standalone .glb file to inspect before Form import")
        sp.add_argument("--views", nargs="*", action="extend", default=None, help="Views to render (three_quarter,closeup,wireframe)")
        sp.add_argument("--pose", default=None, help="Optional animation clip/pose for Actor inspection")
        sp.add_argument("--out-dir", dest="out_dir", default=None, help="Output directory for PNGs and audit.json")
        sp.add_argument("--resolution", type=int, default=1024, help="Render resolution in pixels")
        sp.add_argument("--apparel", nargs="*", action="extend", default=None, help="Extra apparel Item FormIDs/EditorIDs for Actor")

    return p


def _resolve_cli_cell(cell_arg: str, oasis_routes: Any) -> str:
    payload = oasis_routes._read_opak_payload()
    cells = [
        r
        for r in payload.get("records", [])
        if r.get("record_type") == "Cell" and not r.get("deleted")
    ]
    if any(r.get("editor_id") == cell_arg for r in cells):
        return cell_arg
    if not cells:
        return cell_arg
    active_id = oasis_routes._plugin_id_of(oasis_routes.get_active_plugin_dir())
    preferred = next((r for r in cells if r.get("defining_plugin") == active_id), None) or cells[0]
    return str(preferred.get("editor_id") or cell_arg)


def execute_cli(argv: Sequence[str]) -> dict[str, Any]:
    from oasis import forge3d
    from oasis.routes import oasis as oasis_routes

    args = _build_parser().parse_args(list(argv))
    cmd = str(args.subcommand).replace("_", "-").lower()

    if cmd == "perceive":
        target_cell = _resolve_cli_cell(args.cell, oasis_routes)
        return perceive_actor(actor_id=args.actor, cell_id=target_cell)
    if cmd == "act":
        return act_actor(
            args.action,
            actor_id=args.actor,
            target_pos=_parse_float_list(args.target_pos),
            target_id=args.target_id,
            intensity=args.intensity,
            text=args.text,
        )
    if cmd == "inspect":
        return oasis_routes.inspect_form_detailed(args.form)
    if cmd == "inspect-glb":
        if args.glb:
            src = _resolve_input_path(args.glb)
        elif args.form:
            rec = oasis_routes.inspect_form_detailed(args.form)
            mesh_rel = str((rec.get("data") or {}).get("mesh_path") or "").lstrip("/\\")
            if not mesh_rel:
                raise ValueError(f"Form '{args.form}' has no data.mesh_path")
            src = oasis_routes._resolve_vfs_file(mesh_rel) or Path("")
        else:
            raise ValueError("--glb or --form required for inspect-glb")
        if not src or not src.is_file():
            raise FileNotFoundError("GLB file not found")
        return {"ok": True, "path": str(src), **forge3d.inspect_glb_bytes(src.read_bytes())}
    if cmd == "list-forms":
        cat = oasis_routes.build_ck_catalog(cell_id=args.cell)
        rtype_filter = str(args.record_type or "").strip().lower()
        q_filter = str(args.query or "").strip().lower()
        rows = []
        for rec in cat.get("records", []):
            rt = str(rec.get("record_type") or "")
            eid = str(rec.get("editor_id") or "")
            disp = str((rec.get("data") or {}).get("display_name") or "")
            if rtype_filter and rt.lower() != rtype_filter:
                continue
            if q_filter and q_filter not in eid.lower() and q_filter not in disp.lower() and q_filter not in rt.lower():
                continue
            rows.append({
                "editor_id": eid,
                "form_id": rec.get("form_id"),
                "record_type": rt,
                "winning_plugin": rec.get("winning_plugin"),
                "winning_file": rec.get("winning_file"),
            })
        return {"count": len(rows), "forms": rows}
    if cmd == "save-form":
        if args.data_file:
            data_obj = json.loads(_resolve_input_path(args.data_file).read_text(encoding="utf-8"))
        elif args.data is not None:
            data_obj = json.loads(args.data) if isinstance(args.data, str) else args.data
        else:
            raise ValueError("--data or --data-file required for save-form")
        mut_body: dict[str, Any] = {
            "action": "create" if args.create else "update",
            "cell_id": args.cell,
            "editor_id": args.form,
            "data": data_obj,
        }
        if args.record_type:
            mut_body["record_type"] = args.record_type
        if args.keywords is not None:
            kw_s = str(args.keywords).strip()
            mut_body["keywords"] = json.loads(kw_s) if kw_s.startswith("[") else [k.strip() for k in kw_s.split(",") if k.strip()]
        if args.disabled is not None:
            mut_body["disabled"] = args.disabled == "true"
        mut_res = oasis_routes._mutate_ck_object(mut_body)
        target_eid = mut_res.get("created_editor_id") or mut_res.get("updated_editor_id") or args.form
        return {
            "ok": True,
            "editor_id": target_eid,
            "record": oasis_routes.inspect_form_detailed(str(target_eid)),
        }
    if cmd == "revert-form":
        mut_res = oasis_routes._mutate_ck_object({
            "action": "revert",
            "cell_id": args.cell,
            "editor_id": args.form,
        })
        restored = next((r for r in mut_res.get("records", []) if r.get("editor_id") == args.form), None)
        return {
            "ok": True,
            "reverted_editor_id": args.form,
            "record": oasis_routes.inspect_form_detailed(args.form) if restored else None,
        }
    if cmd == "update-cell-ref":
        ref_body: dict[str, Any] = {"cell_id": args.cell, "ref_id": args.ref}
        if args.base:
            ref_body["base"] = args.base
        if args.pos is not None:
            ref_body["position"] = _parse_float_list(args.pos)
        if args.rot is not None:
            ref_body["rotation_deg"] = _parse_float_list(args.rot)
        if args.scale is not None:
            ref_body["scale"] = float(args.scale)
        if args.disabled is not None:
            ref_body["disabled"] = args.disabled == "true"
        cat = oasis_routes._save_staging_cell_ref(ref_body)
        cell_rec = next((r for r in cat.get("records", []) if r.get("editor_id") == args.cell), None) or {}
        placed = next(
            (pr for pr in (cell_rec.get("data") or {}).get("placed_refs", []) if pr.get("ref_id") == args.ref),
            None,
        )
        return {"ok": True, "cell_id": args.cell, "ref": placed}
    if cmd == "validate":
        return oasis_routes.validate_plugins()
    if cmd == "compile":
        return oasis_routes.compile_world()
    if cmd in ("export-schema", "schema"):
        return oasis_routes._run_cli_json("forge-pack", ["schema", "--json"], timeout=30.0)
    if cmd in ("init-plugin", "new-plugin"):
        ext = "oesm" if args.kind == "master" else "oesp"
        target_dir = Path(args.dir) if args.dir else (oasis_routes.USER_PLUGINS_DIR / f"{args.id}.{ext}")
        cli_args = [
            "init-plugin",
            str(target_dir),
            "--id",
            args.id,
            "--kind",
            args.kind,
            "--author",
            args.author,
            "--description",
            args.description,
        ]
        if args.masters:
            cli_args.extend(["--masters", args.masters])
        if args.register:
            cli_args.extend(["--loadorder", str(oasis_routes.USER_PLUGINS_DIR / "loadorder.yaml")])
        return oasis_routes._run_cli_json("forge-pack", cli_args, timeout=30.0)
    if cmd == "init-assets":
        return oasis_routes._run_cli_json("forge-pack", ["init-assets", str(oasis_routes.PLUGINS_DIR)], timeout=60.0)
    if cmd == "simulate":
        target_cell = _resolve_cli_cell(args.cell, oasis_routes)
        return oasis_routes.run_headless_simulation(cell_id=target_cell, ticks=max(1, int(args.ticks)))
    if cmd == "headless-smoke":
        target_cell = _resolve_cli_cell(args.cell, oasis_routes)
        return oasis_routes._run_cli_json(
            "oasis-game",
            [
                "--plugins",
                str(oasis_routes._effective_loadorder_path().parent),
                "--opak",
                str(oasis_routes.OPAK_PATH),
                "--cell",
                target_cell,
                "--headless-smoke",
                str(max(1, int(args.ticks))),
            ],
            timeout=60.0,
        )
    if cmd == "modeling-status":
        from oasis.modeling_bridge import probe_modeling_services

        return probe_modeling_services()
    if cmd == "run-blender-script":
        return _exec_run_blender_script(args.script, args.code, args.glb)
    if cmd == "override-mesh":
        return _exec_override_mesh(
            args.form,
            args.glb,
            ground_y=not args.no_ground_y,
            primary_element=args.element,
            mass_mg=args.mass_mg,
        )
    if cmd == "import-forged-glb":
        return _exec_import_forged_glb(
            args.form.strip(),
            args.glb,
            ground_y=not args.no_ground_y,
            item_class=args.item_class,
            primary_element=args.element,
            mass_mg=args.mass_mg,
        )
    if cmd == "import-cell-glb":
        src = _resolve_input_path(args.glb)
        if not src.is_file():
            raise FileNotFoundError(f"GLB file not found: {src}")
        payload = oasis_routes._read_opak_payload()
        all_records = payload.get("records", [])
        raw_eid = (args.form or args.cell or "cell_custom").strip()
        existing = next((r for r in all_records if r.get("editor_id") == raw_eid and not r.get("deleted")), None)
        cell_eid = raw_eid if existing else oasis_routes._normalize_new_editor_id(raw_eid)
        glb_raw = src.read_bytes()
        return oasis_routes._run_staging_tx(
            lambda: forge3d.import_cell_glb(
                cell_editor_id=cell_eid,
                display_name=(args.display_name or cell_eid.split(":", 1)[-1]),
                interior=not args.exterior,
                glb_bytes=glb_raw,
                existing_records=all_records,
                ensure_staging_fn=oasis_routes._ensure_staging_plugin,
                next_local_id_fn=oasis_routes._next_staging_local_id,
                safe_stem_fn=oasis_routes._safe_file_stem,
                primary_element=args.element,
            )
        )
    if cmd == "bake-pbr-maps":
        return _exec_bake_pbr_maps(
            args.form.strip(),
            args.glb,
            resolution=args.resolution,
            ao_distance=args.ao_distance,
            repack_uvs=args.repack_uvs,
            ground_y=not args.no_ground_y,
            item_class=args.item_class,
            primary_element=args.element,
            mass_mg=args.mass_mg,
        )
    if cmd == "build-prop":
        ground_y = not args.no_ground_y
        report: dict[str, Any] = {"ok": True, "editor_id": args.form.strip()}
        if args.script:
            report["blender"] = _exec_run_blender_script(args.script, None, args.glb)
        if args.override:
            report["import"] = _exec_override_mesh(
                args.form.strip(),
                args.glb,
                ground_y=ground_y,
                primary_element=args.element,
                mass_mg=args.mass_mg,
            )
        else:
            report["import"] = _exec_import_forged_glb(
                args.form.strip(),
                args.glb,
                ground_y=ground_y,
                item_class=args.item_class,
                primary_element=args.element,
                mass_mg=args.mass_mg,
            )
            report["compile"] = oasis_routes.compile_world()
        target_eid = str(report["import"].get("editor_id") or args.form.strip())
        report["editor_id"] = target_eid
        if args.bake:
            report["bake"] = _exec_bake_pbr_maps(
                target_eid,
                args.glb,
                resolution=args.resolution,
                ao_distance=args.ao_distance,
                repack_uvs=args.repack_uvs,
                ground_y=ground_y,
                item_class=args.item_class,
                primary_element=args.element,
                mass_mg=args.mass_mg,
            )
        if args.smoke_ticks > 0:
            target_cell = _resolve_cli_cell(args.cell, oasis_routes)
            report["smoke"] = oasis_routes._run_cli_json(
                "oasis-game",
                [
                    "--plugins",
                    str(oasis_routes._effective_loadorder_path().parent),
                    "--opak",
                    str(oasis_routes.OPAK_PATH),
                    "--cell",
                    target_cell,
                    "--headless-smoke",
                    str(int(args.smoke_ticks)),
                ],
                timeout=60.0,
            )
        return report
    if cmd == "conform-clothing":
        return _exec_conform_clothing(
            args.clothing,
            args.body,
            args.out,
            region=str(args.region),
            min_clearance=args.clearance,
            transfer_weights=bool(args.transfer_weights),
            preserve_cloth_weights=not bool(args.no_preserve_cloth),
        )
    if cmd == "audit-assets":
        import re
        import subprocess

        pkg_plugins = ROOT_DIR / "packages" / "oasis" / "plugins"
        data_plugins = ROOT_DIR / "data" / "oasis" / "plugins"
        forbidden_engine_plugins = ROOT_DIR / "packages" / "oasis" / "engine" / "plugins"
        roots = [pkg_plugins / "core.oesm", pkg_plugins / "sanctuary.oesp"]
        if data_plugins.is_dir():
            roots.extend(sorted(p for p in data_plugins.iterdir() if p.is_dir()))

        missing_refs: list[dict[str, str]] = []
        pat = re.compile(r"[\w./-]+\.(?:glb|png|wav|rhai|wgsl|yaml)")
        for root in roots:
            if not root.is_dir():
                continue
            for y in sorted(root.rglob("*.yaml")):
                txt = y.read_text(errors="ignore")
                for m in pat.findall(txt):
                    if "/" not in m:
                        continue
                    found = any((r / m).exists() for r in roots) or (y.parent / m).exists()
                    if not found:
                        missing_refs.append({
                            "record": str(y.relative_to(ROOT_DIR)),
                            "missing": m,
                        })

        q = str(getattr(args, "query", "") or "").strip()
        disk_matches: list[dict[str, object]] = []
        git_history = ""
        if q:
            q_low = q.lower()
            for root in roots:
                if not root.is_dir():
                    continue
                for f in sorted(root.rglob("*")):
                    if f.is_file() and q_low in f.name.lower():
                        disk_matches.append({
                            "path": str(f.relative_to(ROOT_DIR)),
                            "bytes": f.stat().st_size,
                        })
            proc = subprocess.run(
                ["git", "log", f"-n{max(1, min(int(args.git_limit), 20))}", "--stat", "--all", "--", f"*{q}*"],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                timeout=15,
            )
            git_history = (proc.stdout or proc.stderr or "").strip()[:3000]

        return {
            "ok": len(missing_refs) == 0 and not forbidden_engine_plugins.exists(),
            "forbidden_engine_plugins_exists": forbidden_engine_plugins.exists(),
            "active_roots": [str(r.relative_to(ROOT_DIR)) for r in roots if r.is_dir()],
            "missing_refs": missing_refs[:30],
            "missing_ref_count": len(missing_refs),
            "disk_matches": disk_matches,
            "git_history": git_history,
        }

    if cmd == "render-inspection":
        from oasis.inspection import VALID_VIEWS, render_form_inspection, render_glb_inspection

        if bool(args.form) == bool(args.glb):
            raise ValueError("Specify exactly one of --form or --glb for render-inspection")
        views = (
            tuple(v.strip() for raw in args.views for v in str(raw).split(",") if v.strip())
            if args.views is not None
            else VALID_VIEWS
        )
        apparel = tuple(a.strip() for raw in (args.apparel or ()) for a in str(raw).split(",") if a.strip())
        out_dir: Path | None = None
        if args.out_dir:
            cand_out = Path(str(args.out_dir).strip()).expanduser()
            out_dir = cand_out.resolve() if cand_out.is_absolute() else (ROOT_DIR / cand_out).resolve()
        if args.glb:
            return render_glb_inspection(
                glb_path=_resolve_input_path(args.glb),
                views=views,
                out_dir=out_dir,
                resolution=int(args.resolution),
            )
        return render_form_inspection(
            form_id=str(args.form).strip(),
            views=views,
            out_dir=out_dir,
            pose=args.pose,
            resolution=int(args.resolution),
            extra_apparel=apparel,
        )
    raise ValueError(f"Unknown oasis.cli subcommand '{cmd}'")


def main(argv: Sequence[str] | None = None) -> int:
    try:
        res = execute_cli(sys.argv[1:] if argv is None else argv)
        sys.stdout.write(json.dumps(res, separators=(",", ":")) + "\n")
        return 0
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    except Exception as exc:
        sys.stdout.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
