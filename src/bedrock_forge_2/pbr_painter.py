"""Deterministic procedural PBR texture painter for Bedrock 1.21.30+ entities.

Distilled from the dragon, dire_wolf, and warden procedural painters:
generates <stem>.png, <stem>_mers.png (R=Metalness, G=Emissivity, B=Roughness, A=Subsurface),
and <stem>.texture_set.json (format_version 1.21.30) from any .geo.json (box UV or per-face UV).
"""
from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

MATERIALS = (
    "obsidian_scales",
    "belly_scutes",
    "dire_fur",
    "ruff_mane",
    "abyssal_sculk",
    "weathered_bone",
    "wing_membrane",
    "emissive_eye",
    "soul_core",
)

# (dark_rgb, mid_rgb, light_rgb, metalness, emissive, roughness, subsurface)
_PALETTES: Dict[str, Tuple[Tuple[int, int, int], Tuple[int, int, int], Tuple[int, int, int], int, int, int, int]] = {
    "obsidian_scales": ((16, 16, 22), (42, 46, 58), (68, 74, 90), 20, 0, 175, 0),
    "belly_scutes": ((22, 24, 30), (68, 74, 88), (88, 94, 110), 22, 0, 170, 0),
    "dire_fur": ((24, 26, 32), (54, 58, 68), (74, 80, 92), 0, 0, 205, 0),
    "ruff_mane": ((78, 84, 96), (96, 102, 114), (124, 130, 144), 0, 0, 185, 0),
    "abyssal_sculk": ((14, 24, 30), (24, 46, 54), (42, 82, 92), 16, 0, 95, 0),
    "weathered_bone": ((165, 155, 138), (198, 188, 170), (228, 222, 206), 8, 0, 185, 0),
    "wing_membrane": ((24, 14, 30), (44, 24, 52), (62, 36, 74), 8, 0, 215, 0),
    "emissive_eye": ((215, 70, 255), (235, 115, 45), (255, 195, 65), 0, 255, 50, 0),
    "soul_core": ((28, 180, 200), (45, 225, 235), (120, 245, 255), 0, 255, 55, 0),
}


def infer_material(bone_name: str, preset: str = "auto") -> str:
    """Infer a procedural material from bone name keywords and optional preset."""
    b = bone_name.lower()
    if any(k in b for k in ("eye",)):
        return "emissive_eye"
    if any(k in b for k in ("core", "soul")):
        return "soul_core"
    if any(k in b for k in ("membrane",)):
        return "wing_membrane"
    if any(k in b for k in ("horn", "rib", "claw", "fang", "teeth", "tooth", "spine", "toe", "spike")):
        return "weathered_bone"
    if any(k in b for k in ("belly", "scute")):
        return "belly_scutes"
    if any(k in b for k in ("ruff", "mane", "ear", "tail")):
        return "ruff_mane" if preset in ("dire_wolf", "wolf", "auto") else "obsidian_scales"
    if preset in ("warden", "sculk"):
        return "abyssal_sculk"
    if preset in ("dire_wolf", "wolf"):
        return "dire_fur"
    return "obsidian_scales"


def _uv_rects(cube: Dict[str, Any], tex_w: int, tex_h: int) -> List[Tuple[int, int, int, int]]:
    """Return clamped (u0, v0, u1, v1) pixel rectangles for box-UV or per-face-UV cubes."""
    uv = cube.get("uv")
    rects: List[Tuple[int, int, int, int]] = []
    if isinstance(uv, list) and len(uv) >= 2:
        sx, sy, sz = (max(1, math.ceil(float(v))) for v in cube.get("size", [1, 1, 1]))
        u0 = max(0, int(uv[0]))
        v0 = max(0, int(uv[1]))
        u1 = min(tex_w, u0 + 2 * (sx + sz))
        v1 = min(tex_h, v0 + sy + sz)
        if u1 > u0 and v1 > v0:
            rects.append((u0, v0, u1, v1))
    elif isinstance(uv, dict):
        for face in uv.values():
            if not isinstance(face, dict):
                continue
            f_uv = face.get("uv")
            f_sz = face.get("uv_size")
            if isinstance(f_uv, list) and len(f_uv) >= 2 and isinstance(f_sz, list) and len(f_sz) >= 2:
                u0 = max(0, int(min(f_uv[0], f_uv[0] + f_sz[0])))
                v0 = max(0, int(min(f_uv[1], f_uv[1] + f_sz[1])))
                u1 = min(tex_w, int(max(f_uv[0], f_uv[0] + f_sz[0])))
                v1 = min(tex_h, int(max(f_uv[1], f_uv[1] + f_sz[1])))
                if u1 > u0 and v1 > v0:
                    rects.append((u0, v0, u1, v1))
    return rects


def _paint_rect(albedo: Image.Image, mers: Image.Image, rect: Tuple[int, int, int, int], mat: str) -> None:
    u0, v0, u1, v1 = rect
    dark, mid, light, met, em, rough, sub = _PALETTES[mat]
    for py in range(v0, v1):
        for px in range(u0, u1):
            g = ((px * 11 + py * 7) % 17) - 8
            if mat in ("obsidian_scales", "abyssal_sculk"):
                lx = (px - u0 + ((py - v0) // 4) * 2) % 6
                ly = (py - v0) % 4
                base = dark if (lx == 0 or ly == 0) else (light if (lx == 1 and ly == 1) else mid)
                r_val = min(255, rough + 45) if (lx == 0 or ly == 0) else max(0, rough - 35)
            elif mat == "belly_scutes":
                ly = (py - v0) % 3
                base = dark if ly == 0 else (light if ly == 1 else mid)
                r_val = min(255, rough + 40) if ly == 0 else rough
            elif mat in ("dire_fur", "ruff_mane"):
                streak = ((px - u0) * 3 + (py - v0)) % 4
                base = light if streak in (0, 1) else dark
                r_val = rough
            elif mat == "wing_membrane":
                base = dark if (py - v0) % 4 == 0 else (light if (px - u0) % 5 == 0 else mid)
                r_val = rough
            else:
                base = dark if (px + py) % 2 == 0 else light
                r_val = rough
            albedo.putpixel((px, py), (
                max(0, min(255, base[0] + g)),
                max(0, min(255, base[1] + g)),
                max(0, min(255, base[2] + g)),
                255,
            ))
            mers.putpixel((px, py), (met, em, r_val, sub if sub else 255))


def audit_surface(albedo: Image.Image) -> Dict[str, Any]:
    """Verify ART_DIRECTION_GRIMOIRE.md surface laws: >= 30 distinct colors and <= 10% single-color dominance."""
    pixels = list(albedo.getdata())
    total = len(pixels) or 1
    counts = Counter(pixels)
    distinct = len(counts)
    top_count = counts.most_common(1)[0][1] if counts else 0
    max_pct = (top_count / total) * 100.0
    return {
        "distinct_colors": distinct,
        "max_single_color_pct": round(max_pct, 2),
        "ok": distinct >= 30 and max_pct <= 10.0,
    }


def paint_entity_pbr(
    geo_path: Path,
    out_dir: Path,
    stem: str,
    bone_materials: Optional[Dict[str, str]] = None,
    preset: str = "auto",
) -> Dict[str, Any]:
    """Paint <stem>.png, <stem>_mers.png, and <stem>.texture_set.json from a Bedrock .geo.json."""
    doc = json.loads(Path(geo_path).read_text(encoding="utf-8"))
    geo = doc["minecraft:geometry"][0]
    desc = geo.get("description", {})
    tex_w = int(desc.get("texture_width", 64))
    tex_h = int(desc.get("texture_height", 64))

    albedo = Image.new("RGBA", (tex_w, tex_h), (20, 22, 28, 255))
    mers = Image.new("RGBA", (tex_w, tex_h), (10, 0, 185, 255))
    # Textured base so background pixels have >= 30 distinct colors and <= 10% dominance
    for py in range(tex_h):
        for px in range(tex_w):
            g = ((px * 13 + py * 17) % 31) - 15
            albedo.putpixel((px, py), (max(0, 26 + g), max(0, 28 + g), max(0, 36 + g), 255))

    bm = bone_materials or {}
    used_materials: Dict[str, str] = {}
    faces_painted = 0
    for bone in geo.get("bones", []):
        bname = bone.get("name", "")
        mat = bm.get(bname) or infer_material(bname, preset=preset)
        if mat not in _PALETTES:
            raise ValueError(f"unknown pbr_painter material {mat!r}; choose from {MATERIALS}")
        used_materials[bname] = mat
        for cube in bone.get("cubes", []):
            for rect in _uv_rects(cube, tex_w, tex_h):
                _paint_rect(albedo, mers, rect, mat)
                faces_painted += 1

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    albedo_path = out_dir / f"{stem}.png"
    mers_path = out_dir / f"{stem}_mers.png"
    tset_path = out_dir / f"{stem}.texture_set.json"

    albedo.save(albedo_path)
    mers.save(mers_path)
    tset_path.write_text(json.dumps({
        "format_version": "1.21.30",
        "minecraft:texture_set": {
            "color": stem,
            "metalness_emissive_roughness_subsurface": f"{stem}_mers",
        },
    }, indent=2) + "\n", encoding="utf-8")

    surface = audit_surface(albedo)
    return {
        "stem": stem,
        "texture": [tex_w, tex_h],
        "faces_painted": faces_painted,
        "materials": used_materials,
        "surface": surface,
        "files": [str(albedo_path), str(mers_path), str(tset_path)],
    }
