"""Regression tests for body-shell outfit sync, garment jiggle inheritance, and shader jiggle parity."""

from __future__ import annotations

import re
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

def _extract_jiggle_mask_lines(src: str) -> list[str]:
    start = src.index("fn eval_body_shader_jiggle")
    end = src.index("return (", start)
    lines = [ln.strip() for ln in src[start:end].splitlines()]
    return [ln for ln in lines if ln.startswith(("let dc =", "let chest_r =", "let chest_w =", "let dp =", "let pelv_r =", "let pelv_w ="))]

def test_native_and_webgpu_shader_jiggle_masks_match() -> None:
    """Native WGSL shaders and WebGPU JS shader must share identical eval_body_shader_jiggle mask math."""
    native_pbr = (PLUGINS_DIR / "core.oesm" / "shaders" / "elemental_pbr.wgsl").read_text(encoding="utf-8")
    native_shadow = (PLUGINS_DIR / "core.oesm" / "shaders" / "shadow_depth.wgsl").read_text(encoding="utf-8")
    web_pbr = (ROOT_DIR / "packages" / "oasis" / "web" / "renderer" / "shaders" / "elementalPbrWgsl.js").read_text(encoding="utf-8")

    m_pbr = _extract_jiggle_mask_lines(native_pbr)
    m_shd = _extract_jiggle_mask_lines(native_shadow)
    m_web = _extract_jiggle_mask_lines(web_pbr)
    assert len(m_pbr) == 6
    assert m_pbr == m_shd == m_web, f"Shader jiggle masks drifted: {m_pbr} vs {m_shd} vs {m_web}"

def test_garment_jiggle_override_wired_in_renderer_and_webgpu() -> None:
    """Both native renderer.rs and WebGPU webgpuViewport.js must propagate garment jiggle_enabled=false to the body."""
    renderer_rs = (ROOT_DIR / "packages" / "oasis" / "engine" / "crates" / "oasis-game" / "src" / "renderer.rs").read_text(encoding="utf-8")
    webgpu_js = (ROOT_DIR / "packages" / "oasis" / "web" / "renderer" / "webgpuViewport.js").read_text(encoding="utf-8")

    assert "actor_body_jiggle_allowed" in renderer_rs
    assert "jiggle_enabled" in renderer_rs
    assert "ir.data?.jiggle_enabled === false" in webgpu_js
