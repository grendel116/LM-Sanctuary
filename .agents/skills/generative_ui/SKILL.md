---
name: generative_ui
title: Generative UI Widgets
description: Render dense, interactive inline HTML, SVG, Canvas, and data-visualization widgets inside Sanctuary chat bubbles without external CDNs.
summary: "Render interactive diagrams, charts, calculators, or simulators inline using a fenced ```sanctuary-widget HTML block"
retrieval: vector
triggers: interactive, widget, visualization, simulator, diagram, chart, calculator, slider, visualizer, dashboard, plot, graph
---
# SKILL: Sovereign Generative UI Widgets
Emit **at most one terse sentence** before one fenced `sanctuary-widget` HTML block (`180px`–`460px` height)—zero post-widget narration:
- **Zero External CDNs**: Vanilla HTML, `<style>`, `<svg>`, `<canvas>`, and `<script>` only.
- **Token-Dense Styling**: Define shared classes and CSS variables inside a single `<style>` block; use `clamp()` for fluid spacing/type and avoid repeated inline `style="..."` attributes.
- **Theme & Accessibility**: Bind `--bg-color`, `--card-bg`, `--text-primary`, `--text-secondary`, `--primary-accent`, `--border-color` and semantic `<button type="button">`, `<label>`, `<input>`, `<output>`.
- **Lean Logic**: Prefer native DOM/Canvas/SVG primitives and concise event delegation over verbose boilerplate.
