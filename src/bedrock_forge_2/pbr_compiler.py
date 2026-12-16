"""Phase 3 Deterministic PBR Compiler & Surface-Law Gates.

Synthesizes Marketplace-grade PBR material sets from a rig's .geo.json UV islands:
- <stem>.texture_set.json (format_version: "1.16.100", wiring color + _mer + _normal)
- <stem>.png (albedo with PBR_ALBEDO_LUMINANCE_CLAMP enforced to [18, 242])
- <stem>_mer.png (Metalness, Emissive, Roughness)
- <stem>_normal.png (Sobel-filtered tangent-space normal map)

Enforces two Vibrant Visuals surface laws:
- PBR_DUAL_NORMAL_HEIGHT_CONFLICT: never emit both "normal" and "heightmap" in a .texture_set.json.
- PBR_ALBEDO_LUMINANCE_CLAMP: clamp opaque albedo RGB luminance to [18, 242] (0.07..0.95 linear range).
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence, Tuple

from PIL import Image

from . import paint, pbr_painter

TEXTURE_SET_FORMAT_1_16_100 = "1.16.100"
ALBEDO_LUMINANCE_MIN = 18
ALBEDO_LUMINANCE_MAX = 242

PBR_DUAL_NORMAL_HEIGHT_CONFLICT = "PBR_DUAL_NORMAL_HEIGHT_CONFLICT"
PBR_ALBEDO_LUMINANCE_CLAMP = "PBR_ALBEDO_LUMINANCE_CLAMP"


def luminance_rgb(r: int, g: int, b: int) -> float:
    """Rec.709 relative luminance on [0, 255]."""
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def check_texture_set_dual_relief(doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return a violation dict if minecraft:texture_set declares both 'normal' and 'heightmap'."""
    ts = (doc or {}).get("minecraft:texture_set")
    if not isinstance(ts, dict):
        return None
    if ts.get("normal") and ts.get("heightmap"):
        return {
            "code": PBR_DUAL_NORMAL_HEIGHT_CONFLICT,
            "message": "minecraft:texture_set declares both 'normal' and 'heightmap' (Vibrant Visuals rejects dual relief)",
            "measured": {"normal": ts.get("normal"), "heightmap": ts.get("heightmap")},
            "expected_bound": "at most one relief layer ('normal' XOR 'heightmap')",
        }
    return None


def assert_no_dual_relief(doc: Dict[str, Any]) -> None:
    """Raise ValueError with PBR_DUAL_NORMAL_HEIGHT_CONFLICT if both 'normal' and 'heightmap' are set."""
    err = check_texture_set_dual_relief(doc)
    if err is not None:
        raise ValueError(f"{err['code']}: {err['message']}")


def clamp_albedo_luminance(
    img: Image.Image,
    min_lum: int = ALBEDO_LUMINANCE_MIN,
    max_lum: int = ALBEDO_LUMINANCE_MAX,
) -> Tuple[Image.Image, int]:
    """Clamp opaque (alpha >= 128) albedo pixels into [min_lum, max_lum] luminance, preserving hue."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    px = rgba.load()
    clamped = 0
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a < 128:
                continue
            lum = luminance_rgb(r, g, b)
            if lum < min_lum:
                clamped += 1
                if lum <= 1e-6:
                    px[x, y] = (min_lum, min_lum, min_lum, a)
                else:
                    scale = (min_lum + 0.25) / lum
                    nr = min(255, math.ceil(r * scale))
                    ng = min(255, math.ceil(g * scale))
                    nb = min(255, math.ceil(b * scale))
                    while luminance_rgb(nr, ng, nb) < min_lum and (nr < 255 or ng < 255 or nb < 255):
                        nr = min(255, nr + 1)
                        ng = min(255, ng + 1)
                        nb = min(255, nb + 1)
                    px[x, y] = (nr, ng, nb, a)
            elif lum > max_lum:
                clamped += 1
                scale = (max_lum - 0.25) / lum
                nr = max(0, int(r * scale))
                ng = max(0, int(g * scale))
                nb = max(0, int(b * scale))
                while luminance_rgb(nr, ng, nb) > max_lum and (nr > 0 or ng > 0 or nb > 0):
                    nr = max(0, nr - 1)
                    ng = max(0, ng - 1)
                    nb = max(0, nb - 1)
                px[x, y] = (nr, ng, nb, a)
    return rgba, clamped


def check_albedo_luminance(
    img: Image.Image,
    min_lum: int = ALBEDO_LUMINANCE_MIN,
    max_lum: int = ALBEDO_LUMINANCE_MAX,
) -> Optional[Dict[str, Any]]:
    """Return a violation dict if any opaque pixel's luminance is outside [min_lum, max_lum]."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    px = rgba.load()
    min_seen: Optional[float] = None
    max_seen: Optional[float] = None
    out_count = 0
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a < 128:
                continue
            lum = luminance_rgb(r, g, b)
            if min_seen is None or lum < min_seen:
                min_seen = lum
            if max_seen is None or lum > max_seen:
                max_seen = lum
            if lum < min_lum - 0.5 or lum > max_lum + 0.5:
                out_count += 1
    if out_count > 0:
        return {
            "code": PBR_ALBEDO_LUMINANCE_CLAMP,
            "message": (
                f"Albedo luminance out of [{min_lum}, {max_lum}] bounds: "
                f"{out_count} pixel(s) outside range (min={min_seen:.1f}, max={max_seen:.1f})"
            ),
            "measured": {
                "out_of_range_pixels": out_count,
                "min_luminance": round(min_seen or 0.0, 2),
                "max_luminance": round(max_seen or 0.0, 2),
            },
            "expected_bound": [min_lum, max_lum],
        }
    return None


def texture_set_1_16_100(stem: str, include_normal: bool = True) -> Dict[str, Any]:
    """Build a Bedrock 1.16.100 texture_set using _mer + optional _normal (never heightmap+normal)."""
    if not isinstance(stem, str) or not stem or "/" in stem or ".." in stem:
        raise ValueError("texture stem must be a plain file stem")
    body: Dict[str, Any] = {
        "color": stem,
        "metalness_emissive_roughness": f"{stem}_mer",
    }
    if include_normal:
        body["normal"] = f"{stem}_normal"
    doc = {"format_version": TEXTURE_SET_FORMAT_1_16_100, "minecraft:texture_set": body}
    assert_no_dual_relief(doc)
    return doc


def _build_heightmap(albedo: Image.Image) -> Image.Image:
    """Derive a grayscale relief heightmap from albedo luminance per pixel (128 = mid)."""
    rgba = albedo.convert("RGBA")
    w, h = rgba.size
    height = Image.new("L", (w, h), 128)
    src, dst = rgba.load(), height.load()
    for y in range(h):
        for x in range(w):
            r, g, b, a = src[x, y]
            if a < 128:
                continue
            lum = luminance_rgb(r, g, b)
            dst[x, y] = max(0, min(255, round(lum)))
    return height


def compile_pbr(
    model: Dict[str, Any],
    stem: str,
    materials: Optional[Dict[str, str]] = None,
    colors: Optional[Dict[str, Sequence[int]]] = None,
    seed: int = 1,
    details: bool = True,
    normal_strength: float = 2.0,
    normal_convention: str = "directx",
) -> Tuple[Image.Image, Image.Image, Image.Image, Dict[str, Any], Dict[str, Any]]:
    """Compile Marketplace-grade 1.16.100 PBR maps (<stem>.png, <stem>_mer.png, <stem>_normal.png, <stem>.texture_set.json)."""
    albedo_raw, mers_rgba, rep = paint.paint_geo(model, materials, colors, seed, details)
    albedo, clamped_pixels = clamp_albedo_luminance(albedo_raw)
    lum_err = check_albedo_luminance(albedo)
    if lum_err is not None:
        raise ValueError(f"{lum_err['code']}: {lum_err['message']}")

    # 3-channel MER (Metalness, Emissive, Roughness) with alpha preserved for binary transparency
    mer = mers_rgba.convert("RGBA")
    height = _build_heightmap(albedo)
    normal = pbr_painter.sobel_normal(height, strength=normal_strength, convention=normal_convention)
    tset = texture_set_1_16_100(stem, include_normal=True)
    assert_no_dual_relief(tset)

    rep_out = {
        **rep,
        "backend": "pbr_compiler",
        "format_version": TEXTURE_SET_FORMAT_1_16_100,
        "luminance_clamp_bounds": [ALBEDO_LUMINANCE_MIN, ALBEDO_LUMINANCE_MAX],
        "luminance_clamped_pixels": clamped_pixels,
        "dual_relief_conflict": False,
    }
    return albedo, mer, normal, tset, rep_out
