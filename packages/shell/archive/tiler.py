"""XYZ slippy map tile slicer and Oasis Cell orthomap baker using Pillow."""

from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from shell.paths import OASIS_DIR


def slugify_map_id(raw: str) -> str:
    """Convert an id like sanctuary:cell_sanctuary_pool into a safe directory slug."""
    out = []
    for ch in str(raw or "").strip().lower():
        if ch.isalnum() or ch in ("-", "_"):
            out.append(ch)
        else:
            out.append("_")
    slug = "".join(out).strip("_")
    return slug or "map"


def slice_image_to_xyz_tiles(
    image_bytes: bytes,
    out_dir: Path | str,
    tile_size: int = 256,
) -> dict[str, Any]:
    """Slice image bytes into a /{z}/{x}/{y}.png XYZ pyramid (0..max_zoom)."""
    if not image_bytes:
        raise ValueError("image_bytes must not be empty")
    tsize = max(32, int(tile_size))
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)

    with Image.open(io.BytesIO(image_bytes)) as src_img:
        img = src_img.convert("RGBA")

    width, height = img.size
    max_dim = max(width, height, tsize)
    max_zoom = min(8, max(0, math.ceil(math.log2(max_dim / tsize))))

    for z in range(max_zoom + 1):
        grid = 1 << z
        canvas_px = grid * tsize
        scale = min(canvas_px / width, canvas_px / height)
        scaled_w = max(1, int(round(width * scale)))
        scaled_h = max(1, int(round(height * scale)))
        resized = img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)

        canvas = Image.new("RGBA", (canvas_px, canvas_px), (0, 0, 0, 0))
        offset_x = (canvas_px - scaled_w) // 2
        offset_y = (canvas_px - scaled_h) // 2
        canvas.paste(resized, (offset_x, offset_y))

        for x in range(grid):
            col_dir = dest / str(z) / str(x)
            col_dir.mkdir(parents=True, exist_ok=True)
            for y in range(grid):
                left = x * tsize
                top = y * tsize
                tile = canvas.crop((left, top, left + tsize, top + tsize))
                tile.save(col_dir / f"{y}.png", format="PNG")

    return {
        "width": width,
        "height": height,
        "tile_size": tsize,
        "max_zoom": max_zoom,
        "out_dir": str(dest),
    }


def _cell_world_rect(data: dict[str, Any]) -> tuple[float, float, float, float, list[float]]:
    origin = data.get("world_origin_m") or [0.0, 0.0, 0.0]
    ox, _, oz = float(origin[0]), float(origin[1]), float(origin[2])
    bounds = data.get("bounds_m") or [14.0, 6.0, 14.0]
    bw, bz = max(2.0, float(bounds[0])), max(2.0, float(bounds[2]))
    return (ox - bw / 2.0, oz - bz / 2.0, ox + bw / 2.0, oz + bz / 2.0, [ox, 0.0, oz])


def bake_cell_orthomap(
    cell_id: str,
    out_dir: Path | str | None = None,
    *,
    tile_size: int = 256,
    image_size: int = 1024,
) -> dict[str, Any]:
    """Render an Oasis Cell (and linked_cells) to a top-down PNG and XYZ tile pyramid."""
    from shell.modules import shell_kernel

    if not shell_kernel.list_manifests():
        shell_kernel.discover()
    build_ck_catalog = shell_kernel.get_capability("oasis.build_ck_catalog")
    if not callable(build_ck_catalog):
        raise RuntimeError("Oasis module is required to bake Cell orthomaps.")

    catalog = build_ck_catalog(cell_id=cell_id)
    records = catalog.get("records") or []
    cell_map: dict[str, dict[str, Any]] = {
        str(r.get("editor_id")): r
        for r in records
        if r.get("record_type") == "Cell" and not r.get("deleted")
    }
    root_cell = cell_map.get(cell_id)
    if root_cell is None:
        raise ValueError(f"Oasis Cell not found: {cell_id}")

    cells_to_draw: list[dict[str, Any]] = [root_cell]
    seen_cells = {cell_id}
    root_data = root_cell.get("data") or {}
    for linked in root_data.get("linked_cells") or ():
        lid = linked.get("cell_id") or linked.get("editor_id") if isinstance(linked, dict) else str(linked)
        if lid and lid not in seen_cells and lid in cell_map:
            seen_cells.add(lid)
            cells_to_draw.append(cell_map[lid])

    min_x = float("inf")
    min_z = float("inf")
    max_x = float("-inf")
    max_z = float("-inf")
    rects: list[tuple[float, float, float, float, list[float], dict[str, Any]]] = []
    for cell in cells_to_draw:
        cdata = cell.get("data") or {}
        cx0, cz0, cx1, cz1, origin = _cell_world_rect(cdata)
        min_x = min(min_x, cx0)
        min_z = min(min_z, cz0)
        max_x = max(max_x, cx1)
        max_z = max(max_z, cz1)
        rects.append((cx0, cz0, cx1, cz1, origin, cdata))

    span_x = max(1.0, max_x - min_x)
    span_z = max(1.0, max_z - min_z)
    pad = max(span_x, span_z) * 0.08
    world_min_x = min_x - pad
    world_max_x = max_x + pad
    world_min_z = min_z - pad
    world_max_z = max_z + pad
    world_span = max(world_max_x - world_min_x, world_max_z - world_min_z, 1.0)

    px = max(256, int(image_size))
    img = Image.new("RGBA", (px, px), (14, 16, 22, 255))
    draw = ImageDraw.Draw(img)

    def to_px(wx: float, wz: float) -> tuple[float, float]:
        nx = (wx - world_min_x) / world_span
        nz = (wz - world_min_z) / world_span
        return nx * px, nz * px

    scale_px = px / world_span

    # Draw cell floors + 1m grid + water pools + placed refs
    for cx0, cz0, cx1, cz1, origin, cdata in rects:
        p0 = to_px(cx0, cz0)
        p1 = to_px(cx1, cz1)
        draw.rectangle([p0, p1], fill=(32, 36, 46, 255), outline=(92, 100, 128, 255), width=2)

        gx = math.ceil(cx0)
        while gx < cx1:
            x_px, _ = to_px(gx, cz0)
            draw.line([(x_px, p0[1]), (x_px, p1[1])], fill=(44, 50, 64, 255), width=1)
            gx += 1.0
        gz = math.ceil(cz0)
        while gz < cz1:
            _, z_px = to_px(cx0, gz)
            draw.line([(p0[0], z_px), (p1[0], z_px)], fill=(44, 50, 64, 255), width=1)
            gz += 1.0

        pool = cdata.get("water_pool")
        if isinstance(pool, dict):
            pc = pool.get("center") or [0.0, 0.0, 0.0]
            ps = pool.get("size") or [4.0, 1.0, 4.0]
            wcx = origin[0] + float(pc[0])
            wcz = origin[2] + float(pc[2])
            wp0 = to_px(wcx - float(ps[0]) / 2.0, wcz - float(ps[2]) / 2.0)
            wp1 = to_px(wcx + float(ps[0]) / 2.0, wcz + float(ps[2]) / 2.0)
            draw.rectangle([wp0, wp1], fill=(34, 118, 178, 210), outline=(96, 198, 245, 255), width=2)

        for ref in cdata.get("placed_refs") or ():
            if not isinstance(ref, dict) or ref.get("disabled"):
                continue
            ref_id = str(ref.get("ref_id") or "")
            base = str(ref.get("base") or "").lower()
            if "floor" in base or "ceiling" in base or ref.get("is_roof"):
                continue
            pos = ref.get("position") or [0.0, 0.0, 0.0]
            rx = origin[0] + float(pos[0])
            rz = origin[2] + float(pos[2])
            rpx, rpz = to_px(rx, rz)
            radius = max(4.0, min(18.0, 0.35 * float(ref.get("scale") or 1.0) * scale_px))

            if "pillar" in base or "wall" in base or "column" in base:
                color = (148, 154, 174, 255)
                draw.rectangle([rpx - radius, rpz - radius, rpx + radius, rpz + radius], fill=color, outline=(210, 216, 232, 255))
            elif "light" in base or "lantern" in base or "torch" in base:
                color = (245, 196, 86, 230)
                draw.ellipse([rpx - radius, rpz - radius, rpx + radius, rpz + radius], fill=color, outline=(255, 235, 160, 255))
            elif "actor" in base or "npc" in base:
                color = (156, 114, 255, 255)
                draw.ellipse([rpx - radius, rpz - radius, rpx + radius, rpz + radius], fill=color, outline=(230, 218, 255, 255))
            else:
                color = (118, 134, 158, 230)
                draw.rectangle([rpx - radius * 0.8, rpz - radius * 0.8, rpx + radius * 0.8, rpz + radius * 0.8], fill=color, outline=(190, 200, 220, 255))
            if ref_id:
                draw.text((rpx + radius + 3, rpz - 6), ref_id[:20], fill=(210, 216, 230, 220))

    slug = slugify_map_id(cell_id)
    dest = Path(out_dir) if out_dir is not None else (OASIS_DIR / "plugins" / "staging.oesl" / "maps" / slug)
    dest.mkdir(parents=True, exist_ok=True)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    image_path = dest / "orthomap.png"
    image_path.write_bytes(png_bytes)

    pyramid = slice_image_to_xyz_tiles(png_bytes, dest, tile_size=tile_size)
    return {
        "slug": slug,
        "cell_id": cell_id,
        "image_path": str(image_path),
        "tiles_dir": str(dest),
        "bounds_world_m": [world_min_x, world_min_z, world_max_x, world_max_z],
        "width": pyramid["width"],
        "height": pyramid["height"],
        "max_zoom": pyramid["max_zoom"],
        "tile_size": pyramid["tile_size"],
    }


__all__ = ["bake_cell_orthomap", "slice_image_to_xyz_tiles", "slugify_map_id"]
