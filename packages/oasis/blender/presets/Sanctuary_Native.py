import os
import bpy

DIRNAME, FILENAME = os.path.split(__file__)
IDNAME = os.path.splitext(FILENAME)[0]

_WALK_REMOVE = {
    ('TELEPORT', 'SPACE'),
    ('FAST_ENABLE', 'LEFT_SHIFT'),
    ('FAST_DISABLE', 'LEFT_SHIFT'),
    ('FAST_ENABLE', 'RIGHT_SHIFT'),
    ('FAST_DISABLE', 'RIGHT_SHIFT'),
    ('SLOW_ENABLE', 'LEFT_ALT'),
    ('SLOW_DISABLE', 'LEFT_ALT'),
    ('SLOW_ENABLE', 'RIGHT_ALT'),
    ('SLOW_DISABLE', 'RIGHT_ALT'),
    ('DOWN', 'Q'),
    ('DOWN_STOP', 'Q'),
    ('LOCAL_DOWN', 'F'),
    ('LOCAL_DOWN_STOP', 'F'),
}

_WALK_ADD = [
    ("FAST_ENABLE", {"type": 'SPACE', "value": 'PRESS', "any": True}, None),
    ("FAST_DISABLE", {"type": 'SPACE', "value": 'RELEASE', "any": True}, None),
    ("DOWN", {"type": 'LEFT_SHIFT', "value": 'PRESS', "any": True}, None),
    ("DOWN_STOP", {"type": 'LEFT_SHIFT', "value": 'RELEASE', "any": True}, None),
    ("SLOW_ENABLE", {"type": 'LEFT_CTRL', "value": 'PRESS', "any": True}, None),
    ("SLOW_DISABLE", {"type": 'LEFT_CTRL', "value": 'RELEASE', "any": True}, None),
    ("TELEPORT", {"type": 'F', "value": 'PRESS', "any": True}, None),
    ("GRAVITY_TOGGLE", {"type": 'C', "value": 'PRESS'}, None),
]

_V3D_ADD = [
    ("view3d.move", {"type": 'MIDDLEMOUSE', "value": 'PRESS', "shift": True}, None),
    ("view3d.rotate", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "alt": True}, None),
    ("view3d.move", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "alt": True, "shift": True}, None),
    ("view3d.zoom", {"type": 'RIGHTMOUSE', "value": 'CLICK_DRAG', "alt": True}, None),
    ("view3d.navigate", {"type": 'F', "value": 'PRESS', "shift": True}, None),
    ("view3d.view_camera", {"type": 'C', "value": 'PRESS', "alt": True}, None),
    ("view3d.select_lasso", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "ctrl": True}, {"properties": [("mode", 'SET')]}),
    ("view3d.select_lasso", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "ctrl": True, "shift": True}, {"properties": [("mode", 'ADD')]}),
    ("view3d.select_box", {"type": 'B', "value": 'PRESS', "shift": True}, {"properties": [("mode", 'ADD')]}),
]

_OBJ_ADD = [
    ("view3d.view_selected", {"type": 'F', "value": 'PRESS', "alt": True}, None),
]

_POSE_ADD = [
    ("sanctuary.offset_bone_keys", {"type": 'I', "value": 'PRESS', "shift": True}, None),
]

_MESH_ADD = [
    ("mesh.select_linked_pick", {"type": 'LEFTMOUSE', "value": 'CLICK', "ctrl": True}, {"properties": [("deselect", False)]}),
    ("mesh.select_linked_pick", {"type": 'LEFTMOUSE', "value": 'CLICK', "ctrl": True, "shift": True}, {"properties": [("deselect", True)]}),
]

_SCULPT_ADD = [
    ("sanctuary.sculpt_grab_stroke", {"type": 'LEFTMOUSE', "value": 'PRESS', "shift": True}, None),
    ("wm.call_panel", {"type": 'RIGHTMOUSE', "value": 'PRESS', "shift": True}, {"properties": [("name", 'VIEW3D_PT_sculpt_context_menu')]}),
    ("paint.mask_lasso_gesture", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "ctrl": True, "alt": True}, {"properties": [("value", 0.0)]}),
    ("paint.mask_lasso_gesture", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "ctrl": True, "alt": True, "shift": True}, {"properties": [("value", 1.0)]}),
]

_NAV_OPS = {"view3d.rotate", "view3d.move", "view3d.zoom", "view3d.dolly"}

_SELECT_ALL_KEYMAPS = {
    "Object Mode",
    "Mesh",
    "Pose",
    "Armature",
    "Curve",
    "Curves",
    "Sculpt Curves",
    "UV Editor",
    "Dopesheet",
    "Graph Editor",
    "NLA Editor",
    "Outliner",
    "Markers",
    "Node Editor",
    "Sequencer",
    "Clip Editor",
    "Mask Editing",
    "Lattice",
    "Metaball",
    "Particle",
    "Point Cloud",
    "Grease Pencil Selection",
    "Grease Pencil Draw Mode",
}


def _find_blender_default():
    for base in bpy.utils.preset_paths("keyconfig"):
        candidate = os.path.join(base, "keymap_data", "blender_default.py")
        if os.path.isfile(candidate):
            return bpy.utils.execfile(candidate)
    raise FileNotFoundError("Could not locate keymap_data/blender_default.py in keyconfig preset paths")


def _no_mods(kmi_args):
    return not any(kmi_args.get(m) for m in ("shift", "ctrl", "alt", "oskey"))


def _remap_select_all(items):
    for op_id, kmi_args, _props in items:
        if not op_id.endswith(".select_all") and kmi_args.get("ctrl") and not kmi_args.get("shift") and not kmi_args.get("alt"):
            if kmi_args.get("type") in ("A", "D"):
                kmi_args["shift"] = True
    for op_id, kmi_args, _props in items:
        if not op_id.endswith(".select_all") or kmi_args.get("value") != 'PRESS':
            continue
        if kmi_args.get("type") == 'A' and _no_mods(kmi_args):
            kmi_args["ctrl"] = True
        elif kmi_args.get("type") == 'A' and kmi_args.get("alt") and not kmi_args.get("ctrl") and not kmi_args.get("shift"):
            kmi_args.pop("alt", None)
            kmi_args["type"] = 'D'
            kmi_args["ctrl"] = True


def _patch_keymaps(keyconfig_data):
    for km_name, _space, km_data in keyconfig_data:
        items = km_data["items"]
        if km_name in _SELECT_ALL_KEYMAPS:
            _remap_select_all(items)

        if km_name == "View3D Walk Modal":
            items[:] = [
                item for item in items
                if (item[0], item[1].get("type")) not in _WALK_REMOVE
            ]
            items.extend(_WALK_ADD)
        elif km_name == "3D View":
            filtered = []
            for op_id, kmi_args, props in items:
                if op_id == "view3d.select_lasso" and kmi_args.get("type") == 'RIGHTMOUSE':
                    continue
                if op_id == "view3d.move" and kmi_args.get("type") == 'MIDDLEMOUSE' and kmi_args.get("shift"):
                    kmi_args.pop("shift", None)
                elif op_id in _NAV_OPS and kmi_args.get("type") == 'MIDDLEMOUSE':
                    kmi_args["type"] = 'RIGHTMOUSE'
                if op_id == "view3d.clear_render_border" and kmi_args.get("type") == 'B' and kmi_args.get("ctrl") and kmi_args.get("alt"):
                    kmi_args["shift"] = True
                elif op_id == "view3d.zoom_border" and kmi_args.get("type") == 'B' and kmi_args.get("shift") and not kmi_args.get("ctrl"):
                    kmi_args.pop("shift", None)
                    kmi_args["ctrl"] = True
                    kmi_args["alt"] = True
                filtered.append((op_id, kmi_args, props))
            items[:] = filtered
            items.extend(_V3D_ADD)
        elif km_name == "Object Mode":
            items.extend(_OBJ_ADD)
        elif km_name == "Pose":
            for op_id, kmi_args, _props in items:
                if op_id == "pose.ik_add" and kmi_args.get("type") == 'I' and kmi_args.get("shift"):
                    kmi_args["ctrl"] = True
            items.extend(_POSE_ADD)
        elif km_name == "Mesh":
            filtered = []
            for op_id, kmi_args, props in items:
                if op_id == "mesh.select_linked_pick":
                    continue
                if op_id == "mesh.edge_face_add" and kmi_args.get("type") == 'F' and _no_mods(kmi_args):
                    kmi_args["alt"] = True
                elif op_id == "transform.edge_crease" and kmi_args.get("type") == 'E' and kmi_args.get("shift"):
                    kmi_args["ctrl"] = True
                elif op_id == "view3d.edit_mesh_extrude_move_normal" and kmi_args.get("type") == 'E' and _no_mods(kmi_args):
                    kmi_args["shift"] = True
                elif op_id == "mesh.loopcut_slide" and kmi_args.get("type") == 'R' and kmi_args.get("ctrl"):
                    kmi_args.pop("ctrl", None)
                    kmi_args["type"] = 'L'
                elif op_id == "mesh.shortest_path_pick" and kmi_args.get("type") == 'LEFTMOUSE' and kmi_args.get("ctrl"):
                    kmi_args["type"] = 'L'
                    kmi_args["value"] = 'PRESS'
                    if not kmi_args.get("shift"):
                        kmi_args.pop("ctrl", None)
                        kmi_args["shift"] = True
                filtered.append((op_id, kmi_args, props))
            items[:] = filtered
            items.extend(_MESH_ADD)
        elif km_name == "Armature":
            for op_id, kmi_args, _props in items:
                if op_id == "armature.extrude_forked" and kmi_args.get("type") == 'E' and kmi_args.get("shift"):
                    kmi_args["ctrl"] = True
                elif op_id == "armature.extrude_move" and kmi_args.get("type") == 'E' and _no_mods(kmi_args):
                    kmi_args["shift"] = True
        elif km_name == "Sculpt":
            filtered = []
            for op_id, kmi_args, props in items:
                if op_id == "sculpt.set_pivot_position" and kmi_args.get("type") == 'RIGHTMOUSE':
                    continue
                if op_id == "paint.mask_lasso_gesture" and kmi_args.get("type") == 'RIGHTMOUSE':
                    continue
                if op_id == "wm.call_panel" and kmi_args.get("type") == 'RIGHTMOUSE':
                    continue
                if op_id == "sculpt.brush_stroke" and kmi_args.get("type") == 'LEFTMOUSE':
                    if kmi_args.get("shift") and not kmi_args.get("ctrl") and not kmi_args.get("alt"):
                        continue
                    if kmi_args.get("ctrl") and not kmi_args.get("shift") and not kmi_args.get("alt"):
                        props = {"properties": [("brush_toggle", 'SMOOTH')]}
                filtered.append((op_id, kmi_args, props))
            items[:] = filtered
            items.extend(_SCULPT_ADD)


def build_keyconfig_data(prefs):
    blender_default = _find_blender_default()
    params = blender_default.Params(
        select_mouse='LEFT',
        use_mouse_emulate_3_button=(
            prefs.inputs.use_mouse_emulate_3_button and
            prefs.inputs.mouse_emulate_3_button_modifier == 'ALT'
        ),
        use_v3d_tab_menu=False,
    )
    # Shift+Right-click opens context menus; Right-click orbits camera; Middle-click pans; [F] drops 3D cursor
    params.context_menu_event = {"type": 'RIGHTMOUSE', "value": 'PRESS', "shift": True}
    params.cursor_set_event = {"type": 'F', "value": 'PRESS'}
    params.cursor_tweak_event = {"type": 'F', "value": 'CLICK_DRAG'}

    keyconfig_data = blender_default.generate_keymaps(params)
    _patch_keymaps(keyconfig_data)
    return keyconfig_data


def load():
    from sys import platform
    from bl_keymap_utils.io import keyconfig_init_from_data

    prefs = bpy.context.preferences
    prefs.edit.undo_steps = max(prefs.edit.undo_steps, 256)
    prefs.filepaths.use_auto_save_temporary_files = True
    prefs.filepaths.auto_save_time = 2

    wm = bpy.context.window_manager
    existing = wm.keyconfigs.get(IDNAME)
    if existing is not None:
        wm.keyconfigs.remove(existing)
    kc = wm.keyconfigs.new(IDNAME)
    keyconfig_data = build_keyconfig_data(prefs)

    if platform == "darwin":
        from bl_keymap_utils.platform_helpers import keyconfig_data_oskey_from_ctrl_for_macos
        keyconfig_data = keyconfig_data_oskey_from_ctrl_for_macos(keyconfig_data)

    keyconfig_init_from_data(kc, keyconfig_data)
    wm.keyconfigs.active = kc
    try:
        prefs.keymap.active_keyconfig = IDNAME
    except Exception:
        pass


if __name__ == "__main__":
    load()
