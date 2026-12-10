"""Set-of-Mark 2x2 sheet: FRONT / SIDE / TOP / 3/4 ISO views with axis triad and bbox text.

Conventions: +X EAST, +Y UP, +Z SOUTH; a model's FRONT faces -Z. Supports rotated cubes and bones.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont

from .geometry import Corners, aabb_of_corners, cube_world_corners, geometry_of

# view -> (screen_x, screen_y, depth) from world (x, y, z); depth larger = farther from the camera
VIEWS: Dict[str, Callable[[float, float, float], Tuple[float, float, float]]] = {
    "FRONT (camera at -Z)": lambda x, y, z: (-x, -y, z),
    "SIDE (camera at +X)": lambda x, y, z: (-z, -y, -x),
    "TOP (camera at +Y)": lambda x, y, z: (x, -z, -y),
    "ISO (3/4 view)": lambda x, y, z: (0.7071 * (x - z), -0.8165 * y + 0.4082 * (x + z), 0.5774 * (x + y + z)),
}

FACES: Tuple[Tuple[int, int, int, int], ...] = (
    (0, 1, 3, 2),  # -X
    (4, 6, 7, 5),  # +X
    (0, 4, 5, 1),  # -Y
    (2, 3, 7, 6),  # +Y
    (0, 2, 6, 4),  # -Z
    (1, 5, 7, 3),  # +Z
)


def _color(name: str) -> Tuple[int, int, int]:
    h = hashlib.sha1(name.encode()).digest()
    return (80 + h[0] % 150, 80 + h[1] % 150, 80 + h[2] % 150)


def render_sheet(model: Dict[str, Any], out_path: Path, cell: int = 320) -> Dict[str, Any]:
    geo = geometry_of(model)
    cubes: List[Tuple[str, Corners]] = [(n, pts) for n, _, pts in cube_world_corners(geo) if pts]
    if not cubes:
        raise ValueError("nothing to render: model has no cubes")
    allb = [aabb_of_corners(pts) for _, pts in cubes]
    ext = {"w": max(b[3] for b in allb) - min(b[0] for b in allb),
           "h": max(b[4] for b in allb) - min(b[1] for b in allb),
           "d": max(b[5] for b in allb) - min(b[2] for b in allb)}
    font = ImageFont.load_default()
    sheet = Image.new("RGB", (cell * 2, cell * 2), (216, 218, 220))
    d = ImageDraw.Draw(sheet)
    pad, top = 28, 22
    for idx, (title, proj) in enumerate(VIEWS.items()):
        ox, oy = (idx % 2) * cell, (idx // 2) * cell
        pts = [proj(*c)[:2] for _, cs in cubes for c in cs]
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        scale = min((cell - 2 * pad) / max(x1 - x0, 1e-6), (cell - 2 * pad - top) / max(y1 - y0, 1e-6))

        def px(sx: float, sy: float) -> Tuple[float, float]:
            return ox + pad + (sx - x0) * scale, oy + pad + top + (sy - y0) * scale

        faces: List[Tuple[float, str, List[Tuple[float, float]]]] = []
        for name, cs in cubes:
            pcs = [proj(*c) for c in cs]
            for f in FACES:
                depth = sum(pcs[i][2] for i in f) / 4.0
                poly = [px(pcs[i][0], pcs[i][1]) for i in f]
                faces.append((depth, name, poly))
        for _, name, poly in sorted(faces, key=lambda item: -item[0]):
            d.polygon(poly, fill=_color(name), outline=(20, 20, 20))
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
