"""Set-of-Mark 2x2 sheet: FRONT / RIGHT / BACK / TOP orthographic views with axis triad and bbox text.

Conventions: +X EAST, +Y UP, +Z SOUTH; a model's FRONT faces -Z. Cube rotations are ignored.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont

from .geometry import Box, box, cubes_of, geometry_of

# view -> (screen_x, screen_y, depth) from world (x, y, z); depth larger = farther from the camera
VIEWS: Dict[str, Callable[[float, float, float], Tuple[float, float, float]]] = {
    "FRONT (camera at -Z)": lambda x, y, z: (-x, -y, z),
    "RIGHT (camera at +X)": lambda x, y, z: (-z, -y, -x),
    "BACK (camera at +Z)": lambda x, y, z: (x, -y, -z),
    "TOP (camera at +Y)": lambda x, y, z: (x, -z, -y),
}


def _color(name: str) -> Tuple[int, int, int]:
    h = hashlib.sha1(name.encode()).digest()
    return (80 + h[0] % 150, 80 + h[1] % 150, 80 + h[2] % 150)


def _corners(b: Box) -> List[Tuple[float, float, float]]:
    return [(x, y, z) for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]


def render_sheet(model: Dict[str, Any], out_path: Path, cell: int = 320) -> Dict[str, Any]:
    geo = geometry_of(model)
    cubes = [(n, box(c)) for n, c in cubes_of(geo)]
    if not cubes:
        raise ValueError("nothing to render: model has no cubes")
    allb = [b for _, b in cubes]
    ext = {"w": max(b[3] for b in allb) - min(b[0] for b in allb),
           "h": max(b[4] for b in allb) - min(b[1] for b in allb),
           "d": max(b[5] for b in allb) - min(b[2] for b in allb)}
    font = ImageFont.load_default()
    sheet = Image.new("RGB", (cell * 2, cell * 2), (216, 218, 220))
    d = ImageDraw.Draw(sheet)
    pad, top = 28, 22
    for idx, (title, proj) in enumerate(VIEWS.items()):
        ox, oy = (idx % 2) * cell, (idx // 2) * cell
        pts = [proj(*c)[:2] for b in allb for c in _corners(b)]
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        scale = min((cell - 2 * pad) / max(x1 - x0, 1e-6), (cell - 2 * pad - top) / max(y1 - y0, 1e-6))

        def px(sx: float, sy: float) -> Tuple[float, float]:
            return ox + pad + (sx - x0) * scale, oy + pad + top + (sy - y0) * scale
        ordered = sorted(cubes, key=lambda nb: -max(proj(*c)[2] for c in _corners(nb[1])))
        for name, b in ordered:
            sp = [proj(*c)[:2] for c in _corners(b)]
            a = px(min(p[0] for p in sp), min(p[1] for p in sp))
            z = px(max(p[0] for p in sp), max(p[1] for p in sp))
            d.rectangle([a, z], fill=_color(name), outline=(20, 20, 20))
        d.rectangle([ox, oy, ox + cell - 1, oy + cell - 1], outline=(0, 0, 0))
        d.text((ox + 6, oy + 4), f"[{idx + 1}] {title}", fill=(0, 0, 0), font=font)
        d.text((ox + 6, oy + cell - 14), f"W{ext['w']:g} H{ext['h']:g} D{ext['d']:g}  +X EAST +Y UP +Z SOUTH",
               fill=(0, 0, 0), font=font)
        for t in range(0, int(x1 - x0) + 1, max(1, int((x1 - x0) // 8) or 1)):  # metric ticks along the bottom edge
            tx = px(x0 + t, y1)[0]
            d.line([(tx, oy + cell - 24), (tx, oy + cell - 18)], fill=(0, 0, 0))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return {"sheet": out_path.name, "views": list(VIEWS), "bbox": ext, "cubes": len(cubes)}
