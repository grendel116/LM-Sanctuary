"""Context-aware Job Loader & 1-Click Export & Sync to Oasis Builder (HTTP + offline YAML fallback)."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import bpy
from mathutils import Euler, Vector

from . import anim_ops, bodyslide_ops, mini_yaml, outfit_ops, rig_ops, vfs_io


def read_saved_actor_state(scene: bpy.types.Scene) -> dict[str, Any]:
    st = scene.oasis_studio
    raw = getattr(st, "saved_actor_state_json", "") or ""
    if not raw.strip():
        return {}
    try:
        doc = json.loads(raw)
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def handle_tab_switch(
    context: bpy.types.Context,
    prev_tab: str,
    next_tab: str,
) -> None:
    """Auto-revert any un-exported edits when switching tabs and keep rig/meshes synced cleanly."""
    from . import suppress_updates

    st = context.scene.oasis_studio
    rig_ops.ensure_object_mode(context)
    arm = bpy.data.objects.get("OasisHumanoid")
    rig_ops.clear_armature_animation_and_pose(
        context,
        arm,
        pose_position=("POSE" if next_tab == "ANIMATION" else "REST"),
    )

    with suppress_updates():
        st.sculpt_lock_active = False
        st.tune_pelvis_height_cm = 0.0
        st.tune_pelvis_pitch_deg = 0.0
        st.tune_spine_chest_pitch_deg = 0.0
        st.tune_neck_head_pitch_deg = 0.0
        st.tune_arm_abduction_deg = 0.0

    saved = read_saved_actor_state(context.scene)
    if saved.get("body_meshes"):
        has_live_actor = (
            arm is not None
            and any(o.type == "MESH" and o.get("oasis_slot") and not o.get("oasis_reference_body") for o in bpy.data.objects)
        )
        if prev_tab in ("BODYSLIDE", "HEAD_PARTS") or not has_live_actor:
            actor_data = {
                "skeleton_path": saved.get("skeleton_path") or "meshes/actors/humanoid/skeleton.glb",
                "sex": saved.get("sex") or "male",
                "scale": saved.get("scale", 1.0),
                "body_morphs": dict(saved.get("body_morphs") or {}),
                "studio_body_sliders": dict(saved.get("studio_body_sliders") or {}),
                "studio_face_sliders": dict(saved.get("studio_face_sliders") or {}),
                "body_meshes": dict(saved.get("body_meshes") or {}),
            }
            bodyslide_ops.load_actor_into_scene(
                context,
                editor_id=str(saved.get("editor_id") or st.editor_id),
                actor_data=actor_data,
                starting_outfit_meshes=saved.get("starting_outfit_meshes") or [],
                preserve_saved_state=True,
            )
            arm = bpy.data.objects.get("OasisHumanoid")
        elif prev_tab == "OUTFIT" and next_tab != "OUTFIT":
            # Restore actor's saved core morphs & scale cleanly after Outfit fit-slider scrubbing
            saved_m = dict(saved.get("body_morphs") or {})
            with suppress_updates():
                st.female = float(saved_m.get("female", 1.0 if saved.get("sex") == "female" else 0.0))
                st.slim = float(saved_m.get("slim", 0.0))
                st.muscular = float(saved_m.get("muscular", 0.0))
                st.large = float(saved_m.get("large", 0.0))
                st.actor_scale = float(saved.get("scale", 1.0))
            bodyslide_ops.apply_core_runtime_sliders(context)

        if arm is not None:
            rig_ops.organize_rig_bone_collections(
                arm,
                context_mode=(
                    "animation"
                    if next_tab == "ANIMATION"
                    else "outfit"
                    if next_tab == "OUTFIT"
                    else "actor"
                ),
            )
            if next_tab == "ANIMATION":
                arm.data.pose_position = "POSE"
                for obj in list(bpy.data.objects):
                    if obj.type == "MESH" and not obj.get("oasis_reference_body") and not obj.get("oasis_attach_socket"):
                        if obj.get("oasis_slot") or obj.get("oasis_equipped_outfit") or obj.get("oasis_outfit_target"):
                            rig_ops.ensure_armature_binding(obj, arm, set_parent=True)
                rig_ops.deselect_all_objects(context)
                arm.select_set(True)
                rig_ops.safe_mode_set(context, "POSE", arm)
                rig_ops.set_armature_auto_ik(arm, bool(getattr(st, "anim_auto_ik", True)))
            else:
                rig_ops.set_armature_auto_ik(arm, False)
                arm.data.pose_position = "REST"
    elif prev_tab == "OUTFIT" and next_tab != "OUTFIT":
        with suppress_updates():
            st.female = 0.0
            st.slim = 0.0
            st.muscular = 0.0
            st.large = 0.0
        bodyslide_ops.apply_core_runtime_sliders(context)

    if next_tab == "OUTFIT":
        has_actor_body = any(
            o.type == "MESH" and o.get("oasis_slot") == "body" and not o.get("oasis_reference_body")
            for o in bpy.data.objects
        )
        if not has_actor_body and st.record_type == "Actor":
            outfit_ops.load_reference_mannequin(context)
        if arm is not None:
            rig_ops.organize_rig_bone_collections(arm, context_mode="outfit")

    st.status_msg = f"Tab: {next_tab}"


def frame_viewport_on_scene(
    context: bpy.types.Context | None = None,
    *,
    open_sidebar: bool = True,
) -> dict[str, Any]:
    """Frame all visible loaded meshes in a clean front-3/4 VIEW_3D angle and open Oasis Studio N-panel."""
    ctx = context or bpy.context
    mins = Vector((1e9, 1e9, 1e9))
    maxs = Vector((-1e9, -1e9, -1e9))
    has_mesh = False
    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj.hide_viewport or len(obj.data.vertices) == 0:
            continue
        mw = obj.matrix_world
        for corner in obj.bound_box:
            wp = mw @ Vector(corner)
            mins.x, mins.y, mins.z = min(mins.x, wp.x), min(mins.y, wp.y), min(mins.z, wp.z)
            maxs.x, maxs.y, maxs.z = max(maxs.x, wp.x), max(maxs.y, wp.y), max(maxs.z, wp.z)
            has_mesh = True

    if has_mesh:
        center = 0.5 * (mins + maxs)
        vertical_span = max(float(maxs.z - mins.z), 0.55 * float(maxs.x - mins.x), 0.6)
        view_loc = Vector((float(center.x), float(center.y), float(center.z)))
        view_dist = max(2.2, min(3.2, vertical_span * 1.52))
    else:
        view_loc = Vector((0.0, 0.0, 0.95))
        view_dist = 2.8

    # Front-3/4 camera angle facing character front (-Y in Blender) with slight elevation
    view_rot = Euler((math.radians(82.0), 0.0, math.radians(-22.0)), "XYZ").to_quaternion()

    wm = getattr(ctx, "window_manager", None) or getattr(bpy.context, "window_manager", None)
    framed_views = 0
    if wm is not None:
        for win in wm.windows:
            for area in win.screen.areas:
                if area.type != "VIEW_3D":
                    continue
                space = area.spaces.active
                if space is None:
                    continue
                if open_sidebar:
                    space.show_region_ui = True
                if getattr(space, "shading", None) is not None and space.shading.type == "WIREFRAME":
                    space.shading.type = "SOLID"
                if space.region_3d is not None:
                    space.region_3d.view_perspective = "PERSP"
                    space.region_3d.view_location = view_loc
                    space.region_3d.view_distance = view_dist
                    space.region_3d.view_rotation = view_rot
                    framed_views += 1
                if open_sidebar:
                    for reg in area.regions:
                        if reg.type == "UI":
                            try:
                                reg.active_panel_category = "Oasis Studio"
                            except Exception:
                                pass
                            break

    return {
        "has_mesh": has_mesh,
        "framed_views": framed_views,
        "view_location": [round(float(view_loc.x), 3), round(float(view_loc.y), 3), round(float(view_loc.z), 3)],
        "view_distance": round(float(view_dist), 3),
    }


def open_context_job(job_json_path: str | Path) -> dict[str, Any]:
    """Load an Oasis Builder context job JSON directly into the matching Oasis Studio tab."""
    job = json.loads(Path(job_json_path).read_text(encoding="utf-8"))
    context = bpy.context
    st = context.scene.oasis_studio

    st.repo_root = str(job.get("repo_root") or vfs_io.default_repo_root())
    st.loadorder_path = str(job.get("loadorder_path") or "")
    st.plugin_dirs_json = json.dumps(job.get("plugin_dirs") or [])
    st.server_url = str(job.get("server_url") or "http://127.0.0.1:5000").rstrip("/")
    st.editor_id = str(job.get("editor_id") or "")
    st.record_type = str(job.get("record_type") or "")

    tab = str(job.get("active_tab") or "BODYSLIDE").upper()
    if tab not in ("BODYSLIDE", "HEAD_PARTS", "OUTFIT", "ANIMATION"):
        tab = "BODYSLIDE"
    from . import suppress_updates
    with suppress_updates():
        st.active_tab = tab
        st.prev_tab = tab
        st.actor_editor_id = st.editor_id if st.record_type == "Actor" else ""
        st.outfit_editor_id = st.editor_id if st.record_type == "Item" else ""
        st.anim_editor_id = st.editor_id if st.record_type == "Animation" else ""
        if tab not in ("BODYSLIDE", "HEAD_PARTS"):
            st.saved_actor_state_json = ""

    rec_data = dict(job.get("record_data") or {})
    if tab in ("BODYSLIDE", "HEAD_PARTS"):
        res = bodyslide_ops.load_actor_into_scene(
            context,
            editor_id=st.editor_id,
            actor_data=rec_data,
            starting_outfit_meshes=job.get("starting_outfit_meshes") or [],
            preserve_saved_state=False,
        )
    elif tab == "OUTFIT":
        res = outfit_ops.load_outfit_into_scene(context, editor_id=st.editor_id, item_data=rec_data)
    else:
        res = anim_ops.load_animation_into_scene(context, editor_id=st.editor_id, anim_data=rec_data)

    view_info = frame_viewport_on_scene(context, open_sidebar=True)
    st.status_msg = f"Loaded {st.editor_id or tab} ({tab})"
    return {"ok": True, "tab": tab, "result": res, "viewport": view_info}


def resolve_tab_export_target(
    context: bpy.types.Context,
    tab: str,
    ctx: vfs_io.VfsContext,
    exp: dict[str, Any] | None = None,
) -> tuple[str, str, bool]:
    """Strictly resolve (editor_id, record_type, is_new_record) for the active tab, blocking cross-type corruption."""
    st = context.scene.oasis_studio
    records = vfs_io.load_vfs_records(ctx)
    tab_u = str(tab or "").upper()

    if tab_u in ("BODYSLIDE", "HEAD_PARTS"):
        saved = read_saved_actor_state(context.scene)
        eid = str(
            getattr(st, "actor_editor_id", "")
            or saved.get("editor_id")
            or (st.editor_id if st.record_type == "Actor" else "")
            or ""
        ).strip()
        if not eid:
            raise ValueError(
                f"{tab_u} export requires an Actor FormID (current scene opened as {st.record_type or 'None'} '{st.editor_id}')."
            )
        existing = records.get(eid)
        if existing is not None and existing.get("record_type") != "Actor":
            raise ValueError(
                f"E_OVERRIDE_TYPE_MISMATCH: Cannot export Actor data onto {existing.get('record_type')} '{eid}'"
            )
        return eid, "Actor", (existing is None)

    if tab_u == "OUTFIT":
        eid = str(
            getattr(st, "outfit_editor_id", "")
            or (st.editor_id if st.record_type == "Item" else "")
            or ""
        ).strip()
        if not eid:
            raise ValueError(
                f"Outfit Studio export requires a target Item FormID (current scene opened as {st.record_type or 'None'} '{st.editor_id}'). Open an Item or enter Target Item FormID."
            )
        existing = records.get(eid)
        if existing is not None and existing.get("record_type") != "Item":
            raise ValueError(
                f"E_OVERRIDE_TYPE_MISMATCH: Cannot export Item data onto {existing.get('record_type')} '{eid}'"
            )
        return eid, "Item", (existing is None)

    if tab_u == "ANIMATION":
        eid = str((exp or {}).get("target_editor_id") or getattr(st, "anim_editor_id", "") or "").strip()
        if not eid:
            clip_vp = str(st.anim_clip_vpath or "").replace("\\", "/").lstrip("/")
            matched = vfs_io.find_animation_record_for_clip(ctx, clip_vp, str(st.anim_clip_name or ""))
            if matched is not None:
                eid = str(matched["editor_id"])
        if not eid:
            raise ValueError("Animation export could not resolve a valid Animation FormID.")
        existing = records.get(eid)
        if existing is not None and existing.get("record_type") != "Animation":
            raise ValueError(
                f"E_OVERRIDE_TYPE_MISMATCH: Cannot export Animation data onto {existing.get('record_type')} '{eid}'"
            )
        is_new = bool((exp or {}).get("is_new_record", existing is None))
        return eid, "Animation", is_new

    raise ValueError(f"Unsupported Oasis Studio tab '{tab_u}'")


def _write_offline_yaml_override(
    ctx: vfs_io.VfsContext,
    *,
    editor_id: str,
    record_type: str,
    data_patch: dict[str, Any],
) -> Path:
    pid, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
    records = vfs_io.load_vfs_records(ctx)
    existing = records.get(editor_id)
    if existing is not None and existing.get("record_type") != record_type:
        raise ValueError(
            f"E_OVERRIDE_TYPE_MISMATCH: '{editor_id}' is {existing.get('record_type')}, expected {record_type}"
        )

    sub_map = {"Actor": "actors", "Item": "items", "Animation": "animations", "Object": "objects"}
    sub = sub_map.get(record_type, "misc")
    stem = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in editor_id) or "record"
    out_yaml = plugin_dir / "records" / sub / f"{stem}.yaml"
    out_yaml.parent.mkdir(parents=True, exist_ok=True)
    if out_yaml.is_file():
        doc = mini_yaml.load_file(out_yaml) or {}
        prev_rt = str(doc.get("record_type") or "").strip()
        if prev_rt and prev_rt != record_type:
            raise ValueError(
                f"E_OVERRIDE_TYPE_MISMATCH: Existing file '{out_yaml.name}' has type {prev_rt}, expected {record_type}"
            )
        cur_data = dict(doc.get("data") or {})
        cur_data.update(data_patch)
        if "override" not in doc:
            for sk in ("studio_body_sliders", "studio_face_sliders"):
                if sk in cur_data and not cur_data[sk]:
                    cur_data.pop(sk, None)
        doc["data"] = cur_data
    elif existing is None or str(existing.get("defining_plugin") or "") == pid:
        lid = existing.get("local_id") if existing is not None and existing.get("local_id") is not None else vfs_io.next_plugin_local_id(plugin_dir)
        merged = dict((existing or {}).get("data") or {})
        merged.update(data_patch)
        doc = {
            "record_type": record_type,
            "local_id": int(lid),
            "editor_id": editor_id,
            "data": merged,
        }
    else:
        doc = {
            "record_type": record_type,
            "override": editor_id,
            "data": data_patch,
        }
    out_yaml.write_text(mini_yaml.dumps(doc) + "\n", encoding="utf-8")
    return out_yaml


def _dispatch_sync_payload(
    context: bpy.types.Context,
    ctx: vfs_io.VfsContext,
    *,
    target_editor_id: str,
    rec_type: str,
    is_new_record: bool,
    exported_vpaths: list[str],
    data_patch: dict[str, Any],
    notify_server: bool = True,
    recompile_opak: bool = True,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    st = context.scene.oasis_studio
    payload = {
        "editor_id": target_editor_id,
        "record_type": rec_type,
        "create_if_missing": bool(is_new_record),
        "exported_vpaths": list(exported_vpaths or []),
        "data_patch": dict(data_patch or {}),
        "recompile_opak": bool(recompile_opak),
    }

    synced_http = False
    server_resp: dict[str, Any] | None = None
    if notify_server and st.server_url and target_editor_id:
        url = f"{st.server_url.rstrip('/')}/api/oasis/ck/forge3d/sync_from_blender"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                server_resp = json.loads(resp.read().decode("utf-8"))
                synced_http = bool(server_resp.get("ok"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Server rejected sync ({exc.code}): {err_body}") from exc
        except (urllib.error.URLError, TimeoutError, OSError):
            synced_http = False

    offline_yaml: str | None = None
    if not synced_http and target_editor_id:
        ypath = _write_offline_yaml_override(
            ctx,
            editor_id=target_editor_id,
            record_type=rec_type,
            data_patch=payload["data_patch"],
        )
        offline_yaml = str(ypath)

    mode_str = "Live Synced" if synced_http else "Exported Offline"
    st.status_msg = f"{mode_str}: {target_editor_id} ({len(payload['exported_vpaths'])} GLB)"
    out = {
        "ok": True,
        "target_editor_id": target_editor_id,
        "record_type": rec_type,
        "synced_http": synced_http,
        "offline_yaml": offline_yaml,
        "server_response": server_resp,
    }
    if extra:
        out.update(extra)
    return out


def export_head_attachment_and_sync(
    context: bpy.types.Context,
    *,
    target_slot: str = "hair",
    notify_server: bool = True,
    recompile_opak: bool = True,
) -> dict[str, Any]:
    """Bake & export the active/staged head attachment (e.g. hair) and notify running Oasis Builder."""
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    target_editor_id, rec_type, is_new_record = resolve_tab_export_target(context, "HEAD_PARTS", ctx)
    exp = bodyslide_ops.export_active_head_attachment(context, target_slot=target_slot, target_editor_id=target_editor_id)
    saved = read_saved_actor_state(context.scene)
    updated_meshes = dict(saved.get("body_meshes") or {})
    if exp.get("slot") and exp.get("vpath"):
        updated_meshes[str(exp["slot"])] = str(exp["vpath"])
        saved["body_meshes"] = updated_meshes
        context.scene.oasis_studio.saved_actor_state_json = json.dumps(saved)
    return _dispatch_sync_payload(
        context,
        ctx,
        target_editor_id=target_editor_id,
        rec_type=rec_type,
        is_new_record=is_new_record,
        exported_vpaths=exp.get("exported_vpaths") or [],
        data_patch={"body_meshes": updated_meshes} if updated_meshes else {},
        notify_server=notify_server,
        recompile_opak=recompile_opak,
        extra=exp,
    )


def export_and_sync(
    context: bpy.types.Context,
    *,
    notify_server: bool = True,
    recompile_opak: bool = True,
) -> dict[str, Any]:
    """Validate, export GLB(s) to target .oesp plugin, and sync YAML + assetRev to running Oasis Builder."""
    st = context.scene.oasis_studio
    tab = str(st.active_tab).upper()
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)

    if tab == "BODYSLIDE":
        target_editor_id, rec_type, is_new_record = resolve_tab_export_target(context, tab, ctx)
        exp = bodyslide_ops.export_actor_custom_meshes(context, scope="body", target_editor_id=target_editor_id)
    elif tab == "HEAD_PARTS":
        target_editor_id, rec_type, is_new_record = resolve_tab_export_target(context, tab, ctx)
        exp = bodyslide_ops.export_actor_custom_meshes(context, scope="head_parts", target_editor_id=target_editor_id)
    elif tab == "OUTFIT":
        target_editor_id, rec_type, is_new_record = resolve_tab_export_target(context, tab, ctx)
        exp = outfit_ops.export_outfit_asset(context, target_editor_id=target_editor_id)
    else:
        exp = anim_ops.export_animation_asset(context)
        target_editor_id, rec_type, is_new_record = resolve_tab_export_target(context, tab, ctx, exp=exp)

    return _dispatch_sync_payload(
        context,
        ctx,
        target_editor_id=target_editor_id,
        rec_type=rec_type,
        is_new_record=is_new_record,
        exported_vpaths=exp.get("exported_vpaths") or [],
        data_patch=exp.get("data_patch") or {},
        notify_server=notify_server,
        recompile_opak=recompile_opak,
        extra=exp,
    )
