"""Deterministic procedural PBR texture painter for Bedrock 1.21.30+ models.

Distilled from the dragon, dire_wolf, and warden procedural painters:
generates <stem>.png, <stem>_mers.png (R=Metalness, G=Emissivity, B=Roughness, A=Subsurface),
<stem>_heightmap.png (1-channel relief, white = high), <stem>_normal.png (Sobel-filtered tangent-space normal)
and <stem>.texture_set.json (format_version 1.21.30) from any .geo.json (box UV or per-face UV).

Relief depth is per material (RELIEF, overridable): stone, bark, rivets and lantern cages get crisp bevels,
glass and glowing cores stay flat. Bedrock rejects a texture set that names both `normal` and `heightmap`
(CONTENT_ERROR, and the whole set -- MERS included -- is ignored), so the texture set wires exactly one of them:
`relief="normal"` (default) or `relief="heightmap"`; `relief="none"` writes neither.
"""
from __future__ import annotations

import colorsys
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
    "stone",
    "wood_bark",
    "metal_rivets",
    "lantern_cage",
    "glass",
    "glowing_core",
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
    "stone": ((62, 64, 68), (112, 114, 118), (150, 152, 156), 0, 0, 220, 0),
    "wood_bark": ((46, 30, 18), (92, 62, 38), (132, 94, 58), 0, 0, 230, 0),
    "metal_rivets": ((48, 52, 60), (100, 108, 120), (176, 184, 196), 220, 0, 100, 0),
    "lantern_cage": ((26, 28, 34), (74, 80, 92), (150, 158, 170), 210, 0, 110, 0),
    "glass": ((168, 196, 204), (196, 222, 228), (226, 242, 246), 0, 0, 20, 0),
    "glowing_core": ((255, 150, 60), (255, 200, 110), (255, 240, 200), 0, 255, 40, 0),
}

# Relief depth per material: 0 = perfectly flat (no bevel), 1 = deepest crevices.
RELIEF: Dict[str, float] = {
    "obsidian_scales": 0.6, "belly_scutes": 0.5, "dire_fur": 0.4, "ruff_mane": 0.4, "abyssal_sculk": 0.5,
    "weathered_bone": 0.5, "wing_membrane": 0.2, "emissive_eye": 0.0, "soul_core": 0.0,
    "stone": 0.9, "wood_bark": 1.0, "metal_rivets": 0.75, "lantern_cage": 0.85, "glass": 0.0, "glowing_core": 0.0,
}
RELIEF_LAYERS = ("normal", "heightmap", "none")
NORMAL_CONVENTIONS = ("directx", "opengl")


def _hash(x: int, y: int, seed: int = 0) -> int:
    """Deterministic, non-periodic 0..255 coordinate hash (no (x + y) % k patterns)."""
    n = (x * 374761393 + y * 668265263 + seed * 2147483647) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return (n ^ (n >> 16)) & 0xFF


def _lum(c: Tuple[int, ...]) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def relief_height(colour: Tuple[int, ...], material: str, depth: Optional[float] = None) -> int:
    """Height 0..255 (128 = flat) for a painted pixel: darker than the material mid-tone sinks, lighter rises."""
    d = RELIEF.get(material, 0.0) if depth is None else depth
    mid = _PALETTES[material][1] if material in _PALETTES else (128, 128, 128)
    return max(0, min(255, round(128 + d * 2.2 * (_lum(colour) - _lum(mid)))))


def sobel_normal(height: Image.Image, strength: float = 2.0, convention: str = "directx", wrap: bool = False) -> Image.Image:
    """Tangent-space normal map from a heightmap with a 3x3 Sobel filter. Flat = (128, 128, 255).

    convention "directx" (green = -Y, Bedrock's expectation) or "opengl" (green = +Y). wrap=True samples
    across the edges (seamless tiling textures); False clamps (atlases).
    """
    if convention not in NORMAL_CONVENTIONS:
        raise ValueError(f"convention must be one of {NORMAL_CONVENTIONS}")
    h = height.convert("L")
    w, hh = h.size
    px = h.load()

    def at(x: int, y: int) -> float:
        if wrap:
            return px[x % w, y % hh] / 255.0
        return px[min(w - 1, max(0, x)), min(hh - 1, max(0, y))] / 255.0

    out = Image.new("RGB", (w, hh))
    o = out.load()
    for y in range(hh):
        for x in range(w):
            dx = (at(x + 1, y - 1) + 2 * at(x + 1, y) + at(x + 1, y + 1)) - (at(x - 1, y - 1) + 2 * at(x - 1, y) + at(x - 1, y + 1))
            dy = (at(x - 1, y + 1) + 2 * at(x, y + 1) + at(x + 1, y + 1)) - (at(x - 1, y - 1) + 2 * at(x, y - 1) + at(x + 1, y - 1))
            nx, ny, nz = -dx * strength, (dy if convention == "opengl" else -dy) * strength, 1.0
            inv = 1.0 / math.sqrt(nx * nx + ny * ny + nz * nz)
            o[x, y] = tuple(max(0, min(255, round((c * inv * 0.5 + 0.5) * 255))) for c in (nx, ny, nz))
    return out


def texture_set_doc(stem: str, relief: str = "normal") -> Dict[str, Any]:
    """Texture set wiring colour + MERS and at most ONE relief layer (normal XOR heightmap)."""
    if relief not in RELIEF_LAYERS:
        raise ValueError(f"relief must be one of {RELIEF_LAYERS}")
    ts: Dict[str, Any] = {"color": stem, "metalness_emissive_roughness_subsurface": f"{stem}_mers"}
    if relief == "normal":
        ts["normal"] = f"{stem}_normal"
    elif relief == "heightmap":
        ts["heightmap"] = f"{stem}_heightmap"
    return {"format_version": "1.21.30", "minecraft:texture_set": ts}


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


def _paint_rect(albedo: Image.Image, mers: Image.Image, rect: Tuple[int, int, int, int], mat: str,
                height: Optional[Image.Image] = None, depth: Optional[float] = None) -> None:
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
            elif mat == "stone":
                n = _hash(px, py, 3)
                base = dark if n < 40 else (light if n > 215 else mid)
                r_val = min(255, rough + 25) if n < 40 else rough
            elif mat == "wood_bark":
                col = _hash(px, 0, 7)                      # vertical grain: per-column ridge / furrow
                n = _hash(px, py, 8)
                base = dark if (col < 70 or n < 30) else (light if col > 200 and n > 120 else mid)
                r_val = rough
            elif mat == "metal_rivets":
                edge = px in (u0, u1 - 1) or py in (v0, v1 - 1)
                rivet = edge and _hash(px, py, 11) > 170 and (px - u0 > 0 or py - v0 > 0)
                base = light if rivet else (dark if edge else mid)
                r_val = max(0, rough - 40) if rivet else rough
            elif mat == "lantern_cage":
                bar = px in (u0, u1 - 1, (u0 + u1) // 2) or py in (v0, v1 - 1)
                base = (light if px == u0 or py == v0 else mid) if bar else dark
                r_val = rough if bar else min(255, rough + 80)
            elif mat in ("glass", "glowing_core"):
                cx, cy = (u0 + u1 - 1) / 2, (v0 + v1 - 1) / 2
                dist = max(abs(px - cx) / max(1, (u1 - u0) / 2), abs(py - cy) / max(1, (v1 - v0) / 2))
                base = light if dist < 0.4 else (mid if dist < 0.8 else dark)
                g = 0
                r_val = rough
            else:
                base = dark if (px + py) % 2 == 0 else light
                r_val = rough
            colour = (max(0, min(255, base[0] + g)), max(0, min(255, base[1] + g)), max(0, min(255, base[2] + g)), 255)
            albedo.putpixel((px, py), colour)
            mers.putpixel((px, py), (met, em, r_val, sub if sub else 255))
            if height is not None:
                height.putpixel((px, py), relief_height(colour, mat, depth))


# ---- Matte MERS from an existing albedo (no wet / glossy look) --------------------------------------------------
MATTE_ROUGH_FLOOR = 168   # lowest roughness (B) any opaque pixel may have: nothing reads as wet or mirror-polished
MATTE_METAL_CAP = 112     # highest metalness (R): worn satin metal, never chrome


def _metal_weight(rgb: Tuple[int, int, int]) -> float:
    """0..1 likelihood that an albedo pixel is bare metal (brass, copper, steel), from hue / saturation / lightness."""
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    hue = h * 360.0
    if 28 <= hue <= 62 and s >= 0.30 and 0.30 <= l <= 0.80:
        return 1.0                                   # brass / gold
    if 5 <= hue < 28 and s >= 0.35 and 0.28 <= l <= 0.70:
        return 0.9                                   # copper
    if s <= 0.20 and 0.28 <= l <= 0.85:
        return 0.7                                   # steel / iron plate
    return 0.0


def matte_mers_from_albedo(albedo: Image.Image, base_mers: Optional[Image.Image] = None) -> Image.Image:
    """Deterministic matte MERS (R metalness, G emissive, B roughness, A subsurface) derived from a block's own albedo.

    Metalness follows the pixel's metal likelihood and is capped at MATTE_METAL_CAP (worn satin metal). Roughness starts
    at 204 (non-metal) / 178 (metal), rises up to +34 in crevices (darker than the 3x3 wrapped neighbourhood), drops at most
    12 on bevel highlights, gets +-6 of non-periodic noise and never goes below MATTE_ROUGH_FLOOR. Emissive (G) and subsurface (A)
    come from `base_mers` when it has the same size (else 0 / 255), and translucent albedo pixels (alpha < 250: glass,
    cut-outs) keep their `base_mers` pixel untouched. The output depends only on the albedo and on base G / A, so applying
    the function to its own output changes nothing (idempotent).
    """
    rgba = albedo.convert("RGBA")
    w, h = rgba.size
    base = base_mers.convert("RGBA") if base_mers is not None and base_mers.size == (w, h) else None
    px = rgba.load()
    lum = [[_lum(px[x, y]) / 255.0 for x in range(w)] for y in range(h)]
    out = Image.new("RGBA", (w, h), (0, 0, 0, 255))
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            bp = base.getpixel((x, y)) if base is not None else (0, 0, 200, 255)
            if a < 250:
                out.putpixel((x, y), bp)
                continue
            mean = sum(lum[(y + dy) % h][(x + dx) % w] for dy in (-1, 0, 1) for dx in (-1, 0, 1)) / 9.0
            crevice = max(0.0, min(1.0, (mean - lum[y][x]) / 0.25))
            bevel = max(0.0, min(1.0, (lum[y][x] - mean) / 0.25))
            mw = _metal_weight((r, g, b))
            rough = 204 - 26 * mw + 34 * crevice - 12 * bevel + (_hash(x, y, 41) - 128) / 21.0
            metal = mw * (56 + 56 * lum[y][x])
            out.putpixel((x, y), (
                max(0, min(MATTE_METAL_CAP, round(metal))), bp[1],
                max(MATTE_ROUGH_FLOOR, min(248, round(rough))), bp[3],
            ))
    return out


def audit_matte(mers: Image.Image, albedo: Optional[Image.Image] = None) -> Dict[str, Any]:
    """Matte law: opaque pixels have roughness >= MATTE_ROUGH_FLOOR and metalness <= MATTE_METAL_CAP."""
    m = mers.convert("RGBA")
    al = albedo.convert("RGBA") if albedo is not None and albedo.size == m.size else None
    glossy = shiny = total = 0
    for y in range(m.size[1]):
        for x in range(m.size[0]):
            if al is not None and al.getpixel((x, y))[3] < 250:
                continue
            r, _g, b, _a = m.getpixel((x, y))
            total += 1
            glossy += b < MATTE_ROUGH_FLOOR
            shiny += r > MATTE_METAL_CAP
    return {"pixels": total, "glossy_pixels": glossy, "over_metal_pixels": shiny, "ok": glossy == 0 and shiny == 0}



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
    relief: str = "normal",
    relief_depth: Optional[Dict[str, float]] = None,
    normal_strength: float = 2.0,
    normal_convention: str = "directx",
) -> Dict[str, Any]:
    """Paint <stem>.png, <stem>_mers.png, <stem>_heightmap.png, <stem>_normal.png and <stem>.texture_set.json.

    relief: which relief layer the texture set wires ("normal" default, "heightmap", or "none" to write neither
    map). Both maps are written whenever relief != "none"; only one is ever referenced (Bedrock rule).
    relief_depth: per-material overrides of RELIEF (0 = flat).
    """
    if relief not in RELIEF_LAYERS:
        raise ValueError(f"relief must be one of {RELIEF_LAYERS}")
    doc = json.loads(Path(geo_path).read_text(encoding="utf-8"))
    geo = doc["minecraft:geometry"][0]
    desc = geo.get("description", {})
    tex_w = int(desc.get("texture_width", 64))
    tex_h = int(desc.get("texture_height", 64))

    albedo = Image.new("RGBA", (tex_w, tex_h), (20, 22, 28, 255))
    mers = Image.new("RGBA", (tex_w, tex_h), (10, 0, 185, 255))
    height = Image.new("L", (tex_w, tex_h), 128)
    depths = {**RELIEF, **(relief_depth or {})}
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
                _paint_rect(albedo, mers, rect, mat, height, depths.get(mat, 0.0))
                faces_painted += 1

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    albedo_path = out_dir / f"{stem}.png"
    mers_path = out_dir / f"{stem}_mers.png"
    tset_path = out_dir / f"{stem}.texture_set.json"

    albedo.save(albedo_path)
    mers.save(mers_path)
    files = [str(albedo_path), str(mers_path)]
    if relief != "none":
        height_path, normal_path = out_dir / f"{stem}_heightmap.png", out_dir / f"{stem}_normal.png"
        height.save(height_path)
        sobel_normal(height, normal_strength, normal_convention).save(normal_path)
        files += [str(height_path), str(normal_path)]
    tset_path.write_text(json.dumps(texture_set_doc(stem, relief), indent=2) + "\n", encoding="utf-8")
    files.append(str(tset_path))

    surface = audit_surface(albedo)
    return {
        "stem": stem,
        "texture": [tex_w, tex_h],
        "faces_painted": faces_painted,
        "materials": used_materials,
        "surface": surface,
        "relief": relief,
        "files": files,
    }
