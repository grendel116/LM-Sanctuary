"""Generate Sanctuary.xml Blender 5.3 interface theme from LM-Sanctuary's Obsidian & Moonlit-Purple palette."""

from __future__ import annotations

from pathlib import Path
import _rna_xml as rna_xml  # type: ignore[import-not-found]
import bpy  # type: ignore[import-not-found]


def _hex(value: str) -> tuple[float, float, float, float]:
    h = value.lstrip("#")
    if len(h) == 6:
        h += "ff"
    return (
        int(h[0:2], 16) / 255.0,
        int(h[2:4], 16) / 255.0,
        int(h[4:6], 16) / 255.0,
        int(h[6:8], 16) / 255.0,
    )


def _set_color(obj, attr: str, hex_rgba: str) -> None:
    prop = obj.bl_rna.properties.get(attr)
    if prop is None or prop.type != "FLOAT":
        return
    rgba = _hex(hex_rgba)
    if prop.array_length == 4:
        setattr(obj, attr, rgba)
    elif prop.array_length == 3:
        setattr(obj, attr, rgba[:3])


def _apply_wcol(wcol, **kwargs: str | float | bool) -> None:
    for k, v in kwargs.items():
        if isinstance(v, str) and v.startswith("#"):
            _set_color(wcol, k, v)
        elif hasattr(wcol, k):
            setattr(wcol, k, v)


def apply_sanctuary_theme() -> None:
    try:
        bpy.ops.preferences.reset_default_theme()
    except Exception:
        pass

    theme = bpy.context.preferences.themes[0]
    ui = theme.user_interface

    # Core UI chrome & panel tokens
    _apply_wcol(
        ui,
        widget_emboss="#00000040",
        link="#cbb2e8ff",
        editor_border="#0d0d10",
        editor_outline="#262433ff",
        editor_outline_active="#9370db88",
        widget_text_cursor="#cbb2e8",
        panel_roundness=0.45,
        panel_header="#1c1b24f2",
        panel_title="#f3effa",
        panel_text="#e4dff0",
        panel_back="#18171ff2",
        panel_sub_back="#12111866",
        panel_outline="#ffffff14",
        panel_active="#9370dbff",
        axis_x="#f25c78",
        axis_y="#6dd68c",
        axis_z="#63a4ff",
        axis_w="#cbb2e8",
        gizmo_primary="#e2b86b",
        gizmo_secondary="#cbb2e8",
        icon_autokey="#f87171ff",
        icon_border_intensity=0.35,
    )

    # Widget color sets
    common_wcol = dict(
        outline="#323040ff",
        outline_sel="#9370db99",
        inner="#21202aff",
        inner_sel="#7c59c7ff",
        item="#cbb2e8ff",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.45,
    )
    for name in ("wcol_regular", "wcol_tool", "wcol_radio", "wcol_toggle", "wcol_option"):
        _apply_wcol(getattr(ui, name), **common_wcol)

    _apply_wcol(
        ui.wcol_toolbar_item,
        outline="#2a2838ff",
        outline_sel="#9370dbcc",
        inner="#1a1922ff",
        inner_sel="#7c59c7ff",
        item="#f3effaff",
        text="#e4dff0",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_text,
        outline="#323040ff",
        outline_sel="#9370dbcc",
        inner="#1a1921ff",
        inner_sel="#231e33ff",
        item="#9370db55",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.45,
    )
    for name in ("wcol_num", "wcol_numslider", "wcol_pulldown"):
        _apply_wcol(
            getattr(ui, name),
            outline="#323040ff",
            outline_sel="#9370db99",
            inner="#21202aff",
            inner_sel="#7c59c7ff",
            item="#9370dbff",
            text="#f3effa",
            text_sel="#ffffff",
            roundness=0.45,
        )
    _apply_wcol(
        ui.wcol_box,
        outline="#ffffff14",
        outline_sel="#9370db88",
        inner="#16151cd9",
        inner_sel="#2b2440ff",
        item="#cbb2e8ff",
        text="#e4dff0",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_menu,
        outline="#323040ff",
        outline_sel="#9370db99",
        inner="#1d1c26ff",
        inner_sel="#7c59c7ff",
        item="#f3effaff",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_menu_back,
        outline="#9370db44",
        outline_sel="#9370db99",
        inner="#16151ef7",
        inner_sel="#242034ff",
        item="#cbb2e8ff",
        text="#8a95a5",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_pie_menu,
        outline="#9370db66",
        outline_sel="#cbb2e8ff",
        inner="#16151ef5",
        inner_sel="#7c59c7ff",
        item="#9370db88",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_tooltip,
        outline="#9370db55",
        outline_sel="#9370db99",
        inner="#121118f7",
        inner_sel="#1d1b28ff",
        item="#cbb2e8ff",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_menu_item,
        outline="#00000000",
        outline_sel="#9370db88",
        inner="#00000000",
        inner_sel="#7c59c7ff",
        item="#cbb2e8ff",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.40,
    )
    _apply_wcol(
        ui.wcol_list_item,
        outline="#00000000",
        outline_sel="#9370db88",
        inner="#00000000",
        inner_sel="#4a3775ff",
        item="#cbb2e8ff",
        text="#e4dff0",
        text_sel="#ffffff",
        roundness=0.40,
    )
    _apply_wcol(
        ui.wcol_tab,
        outline="#262433ff",
        outline_sel="#9370db99",
        inner="#14131aff",
        inner_sel="#232030ff",
        item="#9370dbff",
        text="#8a95a5",
        text_sel="#f3effa",
        roundness=0.40,
    )
    _apply_wcol(
        ui.wcol_progress,
        outline="#323040ff",
        outline_sel="#9370db99",
        inner="#1a1921ff",
        inner_sel="#9370dbff",
        item="#9370dbff",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.45,
    )
    _apply_wcol(
        ui.wcol_scroll,
        outline="#2a2838ff",
        outline_sel="#9370db88",
        inner="#12121699",
        inner_sel="#9370db66",
        item="#423d59ff",
        text="#f3effa",
        text_sel="#ffffff",
        roundness=0.50,
    )

    # Regions
    reg = theme.regions
    _set_color(reg.sidebars, "back", "#16151ce6")
    _set_color(reg.sidebars, "tab_back", "#111016f2")
    _set_color(reg.asset_shelf, "back", "#16151ce6")
    _set_color(reg.asset_shelf, "header_back", "#1c1b24f2")
    _set_color(reg.scrubbing, "back", "#101014eb")
    _set_color(reg.scrubbing, "text", "#b8b0cc")
    _set_color(reg.scrubbing, "time_marker", "#9370db66")
    _set_color(reg.scrubbing, "time_marker_selected", "#f5d487cc")
    _set_color(reg.channels, "back", "#14131a")
    _set_color(reg.channels, "text", "#c7c0da")
    _set_color(reg.channels, "text_selected", "#ffffff")

    # Shared animation timeline/dopesheet/graph colors
    anim = theme.common.anim
    _set_color(anim, "playhead", "#9370dbff")
    _set_color(anim, "preview_range", "#9370db24")
    _set_color(anim, "channels", "#181720cc")
    _set_color(anim, "channels_sub", "#14131acc")
    _set_color(anim, "channel_group", "#1e1b29cc")
    _set_color(anim, "channel_group_active", "#35294fcc")
    _set_color(anim, "channel", "#16151eb3")
    _set_color(anim, "channel_selected", "#4b3875cc")
    _set_color(anim, "keyframe", "#9e96b8")
    _set_color(anim, "keyframe_selected", "#f5d487")
    _set_color(anim, "keyframe_extreme", "#cbb2e8")
    _set_color(anim, "keyframe_extreme_selected", "#f5d487")
    _set_color(anim, "keyframe_breakdown", "#7fd4e6")
    _set_color(anim, "keyframe_breakdown_selected", "#ffffff")
    _set_color(anim, "long_key", "#9370db44")
    _set_color(anim, "long_key_selected", "#e2b86b66")

    # 3D Viewport
    v3d = theme.view_3d
    v3d.space.gradients.background_type = "LINEAR"
    _set_color(v3d.space.gradients, "high_gradient", "#1a1824")
    _set_color(v3d.space.gradients, "gradient", "#101014")
    _set_color(v3d.space, "header", "#16161af2")
    _set_color(v3d.space, "text", "#f3effa")
    _set_color(v3d.space, "text_hi", "#cbb2e8")
    _set_color(v3d, "grid", "#2d2a3b66")
    _set_color(v3d, "grid_major", "#3f3a5488")
    _set_color(v3d, "wire", "#1c1b24")
    _set_color(v3d, "wire_edit", "#14131a")
    _set_color(v3d, "object_selected", "#9370db")
    _set_color(v3d, "object_active", "#e2b86b")
    _set_color(v3d, "bone_solid", "#cfc8e2")
    _set_color(v3d, "bone_pose", "#9370db")
    _set_color(v3d, "bone_pose_active", "#f5d487")
    _set_color(v3d, "vertex", "#8a82a6")
    _set_color(v3d, "vertex_select", "#f5d487")
    _set_color(v3d, "edge_select", "#cbb2e8")
    _set_color(v3d, "edge_mode_select", "#f5d487")
    _set_color(v3d, "face", "#ffffff0d")
    _set_color(v3d, "face_select", "#9370db4d")
    _set_color(v3d, "face_mode_select", "#9370db59")

    # Outliner
    outliner = theme.outliner
    _set_color(outliner, "selected_highlight", "#2c2342")
    _set_color(outliner, "active", "#46356b")
    _set_color(outliner, "selected_object", "#cbb2e8")
    _set_color(outliner, "active_object", "#f5d487")
    _set_color(outliner, "edited_object", "#9370db66")
    _set_color(outliner, "row_alternate", "#ffffff06")

    # All editor spaces
    editor_names = (
        "properties",
        "outliner",
        "dopesheet_editor",
        "graph_editor",
        "nla_editor",
        "node_editor",
        "image_editor",
        "sequence_editor",
        "text_editor",
        "info",
        "preferences",
        "console",
        "clip_editor",
        "file_browser",
        "spreadsheet",
    )
    for ed_name in editor_names:
        sp = getattr(theme, ed_name).space
        _set_color(sp, "back", "#121214")
        _set_color(sp, "header", "#16161af2")
        _set_color(sp, "text", "#f3effa")
        _set_color(sp, "text_hi", "#cbb2e8")
        _set_color(sp, "list", "#14131a")
        _set_color(sp, "list_title", "#f3effa")
        _set_color(sp, "list_text", "#e4dff0")
        _set_color(sp, "list_text_hi", "#ffffff")

    for chrome_name in ("topbar", "statusbar"):
        sp = getattr(theme, chrome_name).space
        _set_color(sp, "back", "#0d0d10")
        _set_color(sp, "header", "#0d0d10ff")
        _set_color(sp, "text", "#f3effa")
        _set_color(sp, "text_hi", "#cbb2e8")


def main() -> None:
    apply_sanctuary_theme()
    out_path = Path(__file__).resolve().parent / "presets" / "Sanctuary.xml"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    preset_menu_cls = getattr(bpy.types, "USERPREF_MT_interface_theme_presets")
    rna_xml.xml_file_write(bpy.context, str(out_path), preset_menu_cls.preset_xml_map)
    print(f"Wrote {out_path} ({out_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
