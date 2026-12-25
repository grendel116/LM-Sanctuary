"""Regression tests for body-shell outfit sync, garment jiggle inheritance, and shader jiggle parity."""

from __future__ import annotations

import json
import math
import re
import struct
from pathlib import Path
import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
PLUGINS_DIR = ROOT_DIR / "packages" / "oasis" / "plugins"

def test_body_shell_outfits_disable_cloth_sim() -> None:
    """Skin-tight body_shell outfits must use GPU shader jiggle in lockstep with the body, not XPBD cloth_sim."""
    for ypath in sorted(PLUGINS_DIR.rglob("records/items/*.yaml")):
        doc = yaml.safe_load(ypath.read_text(encoding="utf-8")) or {}
        data = doc.get("data") or {}
        arch = str(data.get("mesh_archetype") or "")
        if arch.startswith("body_shell"):
            cloth = data.get("cloth_sim") or {}
            assert not bool(cloth.get("enabled")), (
                f"{ypath.relative_to(ROOT_DIR)}: body_shell outfit must set cloth_sim.enabled=false "
                "to prevent XPBD detachment and body/shell jiggle desync."
            )

def _extract_jiggle_mask_lines(src: str, start_at: int = 0) -> list[str]:
    start = src.index("fn eval_body_shader_jiggle", start_at)
    end = src.index("return (", start)
    lines = [ln.strip() for ln in src[start:end].splitlines()]
    return [
        ln
        for ln in lines
        if ln.startswith(("let dc =", "let chest_r =", "let chest_w =", "let dp =", "let pelv_r =", "let pelv_w =", "let neck_pin_hi =", "let limb_pin =", "let neck_pin ="))
    ]

def test_native_and_webgpu_shader_jiggle_masks_match() -> None:
    """All 4 WGSL eval_body_shader_jiggle masks (native/WebGPU x PBR/shadow) must match and pin neck dynamically."""
    native_pbr = (PLUGINS_DIR / "core.oesm" / "shaders" / "elemental_pbr.wgsl").read_text(encoding="utf-8")
    native_shadow = (PLUGINS_DIR / "core.oesm" / "shaders" / "shadow_depth.wgsl").read_text(encoding="utf-8")
    web_pbr = (ROOT_DIR / "packages" / "oasis" / "web" / "renderer" / "shaders" / "elementalPbrWgsl.js").read_text(encoding="utf-8")

    m_pbr = _extract_jiggle_mask_lines(native_pbr)
    m_shd = _extract_jiggle_mask_lines(native_shadow)
    second_web_idx = web_pbr.index("fn eval_body_shader_jiggle", web_pbr.index("fn eval_body_shader_jiggle") + 1)
    m_web_main = _extract_jiggle_mask_lines(web_pbr, 0)
    m_web_shd = _extract_jiggle_mask_lines(web_pbr, second_web_idx)
    assert len(m_pbr) == 9
    assert m_pbr == m_shd == m_web_main == m_web_shd, f"Shader jiggle masks drifted: {m_pbr} vs {m_shd} vs {m_web_main} vs {m_web_shd}"
    for wgsl in (native_pbr, native_shadow, web_pbr):
        assert "1.52, 1.44" not in wgsl, "Hardcoded male-only neck pin must not exist in WGSL jiggle shaders"
        assert "neck_pin_hi" in wgsl

def test_garment_jiggle_override_wired_in_renderer_and_webgpu() -> None:
    """Both native renderer.rs and WebGPU webgpuViewport.js must propagate garment jiggle_enabled=false to the body."""
    renderer_rs = (ROOT_DIR / "packages" / "oasis" / "engine" / "crates" / "oasis-game" / "src" / "renderer.rs").read_text(encoding="utf-8")
    webgpu_js = (ROOT_DIR / "packages" / "oasis" / "web" / "renderer" / "webgpuViewport.js").read_text(encoding="utf-8")

    assert "actor_body_jiggle_allowed" in renderer_rs
    assert "jiggle_enabled" in renderer_rs
    assert "ir.data?.jiggle_enabled === false" in webgpu_js


def _resolve_vfs(rel_path: str) -> Path | None:
    for plugin_dir in sorted(PLUGINS_DIR.iterdir()):
        cand = plugin_dir / rel_path
        if cand.is_file():
            return cand
    return None


def _read_glb_skin_and_morphs(path: Path) -> dict:
    raw = path.read_bytes()
    jlen = struct.unpack_from("<I", raw, 12)[0]
    g = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
    bin_off = 20 + jlen + 8
    prim = g["meshes"][0]["primitives"][0]

    def read_acc(acc_idx: int) -> list[tuple]:
        acc = g["accessors"][acc_idx]
        bv = g["bufferViews"][acc["bufferView"]]
        off = bin_off + bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        fc = {5126: "f", 5123: "H", 5121: "B", 5125: "I"}[acc["componentType"]]
        nc = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[acc["type"]]
        step = struct.calcsize("<" + fc * nc)
        stride = bv.get("byteStride", step)
        return [struct.unpack_from("<" + fc * nc, raw, off + i * stride) for i in range(acc["count"])]

    attrs = prim["attributes"]
    tnames = [str(x) for x in g["meshes"][0].get("extras", {}).get("targetNames", [])]
    targets = {
        tnames[i]: read_acc(td["POSITION"])
        for i, td in enumerate(prim.get("targets") or [])
        if i < len(tnames) and "POSITION" in td
    }
    jnames = [g["nodes"][ji].get("name", "") for ji in g["skins"][0]["joints"]]
    return {
        "pos": read_acc(attrs["POSITION"]),
        "norm": read_acc(attrs["NORMAL"]),
        "uv": read_acc(attrs["TEXCOORD_0"]),
        "joints": read_acc(attrs["JOINTS_0"]),
        "weights": read_acc(attrs["WEIGHTS_0"]),
        "targets": targets,
        "joint_names": jnames,
    }


def _assert_shell_matches_body(body_path: Path, shell_path: Path) -> None:
    b = _read_glb_skin_and_morphs(body_path)
    s = _read_glb_skin_and_morphs(shell_path)
    assert b["joint_names"] == s["joint_names"], f"{shell_path.name} joint list drifted from {body_path.name}"
    n = len(b["pos"])
    assert len(s["pos"]) >= n, f"{shell_path.name} has fewer vertices than {body_path.name}"
    for i in range(n):
        assert b["joints"][i] == s["joints"][i], f"{shell_path.name} JOINTS_0 mismatch at v{i}"
        w_diff = max(abs(b["weights"][i][k] - s["weights"][i][k]) for k in range(4))
        assert w_diff <= 1e-4, f"{shell_path.name} WEIGHTS_0 drift ({w_diff:.4f}) at v{i}"
        uv_diff = max(abs(b["uv"][i][k] - s["uv"][i][k]) for k in range(2))
        assert uv_diff <= 1e-4, f"{shell_path.name} UV drift at v{i}"
        disp = [s["pos"][i][k] - b["pos"][i][k] for k in range(3)]
        sd = sum(disp[k] * b["norm"][i][k] for k in range(3))
        if not s["joint_names"][s["joints"][i][0]].startswith("Head"):
            assert sd >= 0.0005, f"{shell_path.name} inward penetration/low clearance ({sd*1000:.2f}mm) at v{i}"
    for tname, b_deltas in b["targets"].items():
        assert tname in s["targets"], f"{shell_path.name} missing morph target '{tname}'"
        s_deltas = s["targets"][tname]
        for i in range(n):
            md = max(abs(b_deltas[i][k] - s_deltas[i][k]) for k in range(3))
            assert md <= 1e-4, f"{shell_path.name} morph '{tname}' drift ({md*1000:.3f}mm) at v{i}"


def test_body_shells_stay_in_lockstep_with_underlying_bodies() -> None:
    """Generic body_shell garments and base body_shell must match underlying body skin weights, morphs, and outward offset."""
    items_by_id: dict[str, dict] = {}
    for ypath in sorted(PLUGINS_DIR.rglob("records/items/*.yaml")):
        doc = yaml.safe_load(ypath.read_text(encoding="utf-8")) or {}
        if doc.get("editor_id"):
            items_by_id[str(doc["editor_id"])] = doc.get("data") or {}

    checked = 0
    base_body = _resolve_vfs("meshes/actors/humanoid/body_base.glb")
    base_shell = _resolve_vfs("meshes/actors/humanoid/body_shell.glb")
    if base_body and base_shell:
        _assert_shell_matches_body(base_body, base_shell)
        checked += 1

    for ypath in sorted(PLUGINS_DIR.rglob("records/actors/*.yaml")):
        doc = yaml.safe_load(ypath.read_text(encoding="utf-8")) or {}
        data = doc.get("data") or {}
        body_vp = (data.get("body_meshes") or {}).get("body")
        body_path = _resolve_vfs(str(body_vp)) if body_vp else None
        if not body_path:
            continue
        for iid in data.get("starting_outfit") or []:
            item_data = items_by_id.get(str(iid)) or {}
            if not str(item_data.get("mesh_archetype") or "").startswith("body_shell"):
                continue
            shell_vp = item_data.get("worn_mesh_path") or item_data.get("mesh_path")
            shell_path = _resolve_vfs(str(shell_vp)) if shell_vp else None
            if shell_path:
                _assert_shell_matches_body(body_path, shell_path)
                checked += 1
    assert checked >= 1
