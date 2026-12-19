#!/usr/bin/env python3
"""High-Craft Pixel-Art Refinement & 4-Map PBR Upgrade Pass (Airship Items + Mining Mech).

STRICT READ-ONLY on source add-on (`C:\\Users\\Nkara\\air-ship-mincraft-addon`).
Writes ALL upgraded PNGs, 4-map PBR companions (`_mers`, `_normal`, `_heightmap`),
`.texture_set.json` (single relief layer: `normal` only), scoped `item_texture.json`,
`manifest.json`, and `before_after_sheet.png` inside
`C:\\Users\\Nkara\\bedrock-forge-2\\.forge2\\airship_art_upgrade\\`.

Requires Pillow (`PIL`). Deterministic — no RNG without fixed hash seeds.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import pbr_audit_alpha as pa  # noqa: E402

DEFAULT_SOURCE_RP = Path(r"C:\Users\Nkara\air-ship-mincraft-addon\pack_RP")
DEFAULT_OUT_DIR = _REPO_ROOT / ".forge2" / "airship_art_upgrade"

# Matte-safe PBR constants aligned with pbr_audit_alpha
MATTE_ROUGH_FLOOR = pa.MATTE_ROUGH_FLOOR  # 168
MATTE_METAL_CAP = pa.MATTE_METAL_CAP      # 112

RGBA = Tuple[int, int, int, int]
RGB = Tuple[int, int, int]

BLOCK_ICON_STEMS: Tuple[str, ...] = (
    "cannon_front",
    "drawbridge_controller_front",
    "hangar_door_controller_front",
    "small_hangar_door_controller_front",
    "horizontal_hangar_door_12x12_top",
    "horizontal_hangar_door_4x4_top",
    "horizontal_hatch_folded",
    "horizontal_hatch_frame",
    "horizontal_hatch_panel",
)

# ---------------------------------------------------------------------------
# Color helpers
# ---------------------------------------------------------------------------

def _clamp8(v: float) -> int:
    return max(0, min(255, int(round(v))))


def _hex(s: str, a: int = 255) -> RGBA:
    s = s.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), a)


def _luma(c: Sequence[int]) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _mix(c1: RGBA, c2: RGBA, t: float) -> RGBA:
    t = max(0.0, min(1.0, t))
    return (
        _clamp8(c1[0] + (c2[0] - c1[0]) * t),
        _clamp8(c1[1] + (c2[1] - c1[1]) * t),
        _clamp8(c1[2] + (c2[2] - c1[2]) * t),
        _clamp8(c1[3] + (c2[3] - c1[3]) * t),
    )


def _scale_rgb(c: RGBA, factor: float) -> RGBA:
    return (_clamp8(c[0] * factor), _clamp8(c[1] * factor), _clamp8(c[2] * factor), c[3])


def _shift_rgb(c: RGBA, dr: int, dg: int, db: int) -> RGBA:
    return (_clamp8(c[0] + dr), _clamp8(c[1] + dg), _clamp8(c[2] + db), c[3])


def _hash_noise(x: int, y: int, seed: int = 1337) -> float:
    """Deterministic value in [-1.0, 1.0]."""
    n = (x * 374761393 + y * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    n = n ^ (n >> 16)
    return (n / 2147483647.5) - 1.0


def _rgb_dist(a: Sequence[int], b: Sequence[int]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


# ---------------------------------------------------------------------------
# Hand-authored 32x32 Hero Sprite: Bog Iron Bloom (Priority #1)
# ---------------------------------------------------------------------------

_BOG_IRON_PALETTE: Dict[str, RGBA] = {
    ".": (0, 0, 0, 0),
    "O": _hex("#1b1512"),  # crisp dark espresso-charcoal outline
    "p": _hex("#201815"),  # deepest slag pore cavity
    "c": _hex("#2f2420"),  # dark charcoal pore wall
    "t": _hex("#4b3324"),  # peat / bog crevice soil
    "m": _hex("#6c6236"),  # muted bog ochre / lichen-peat speck
    "r": _hex("#7c3519"),  # deep oxidized bog rust
    "R": _hex("#aa4d22"),  # warm rust midtone
    "u": _hex("#cf7030"),  # bright rust-ochre ridge
    "U": _hex("#e5964b"),  # sunlit rust highlight
    "k": _hex("#3f444d"),  # dark wrought-iron core
    "i": _hex("#5d6370"),  # slate bog-iron nodule midtone
    "I": _hex("#828a99"),  # bright raw iron facet
    "s": _hex("#a9b2c2"),  # forged iron bevel highlight
    "S": _hex("#d5dde8"),  # crisp metallic specular glint
    "w": _hex("#f2f6fb"),  # tiny peak glint
}

# 32 rows x 32 cols — organic spongy bog iron slag bloom with 5 fused nodules,
# recessed charcoal pores, warm oxidized rust ridges, and crisp forged glints.
_BOG_IRON_GRID: Tuple[str, ...] = (
    "................................",
    "................................",
    "..............OOOOO.............",
    "............OOUuuRROO...........",
    "...........OUsSIuRrRRO..........",
    "..........OUIiIkIRpcROO.........",
    "..........OuIikikRpccROOO.......",
    ".......OOOOUiIkpkrRRuUUuOO......",
    "......OUuROORkppkRuUIsSuROO.....",
    ".....OUsSIuOORccrRuIsSIkrRRO....",
    "....OUiIikIRROOtROrIikikppcRO...",
    "....OuIkpccrRRtROrRkkpccrRROO...",
    "...OORkpcpctuUOOuURrcccRuuROOO..",
    "...ORcrccrtUUsSIuUrROOtRuUIsRO..",
    "..OORuUUuRROuIikIRrROORuIsSIrRO.",
    "..ORUIsSuRuROkppkRrRUUOUIikikRO.",
    ".OORsSIkIruUOcRccruUIsSOkppcrRO.",
    ".ORuIikpkROUIsSIuRUiIkrROcccRRO.",
    ".ORrkkpcROOuIikIRROkppcrROtRROO.",
    ".ORcrccrROOkkpccrROrcccRuuUrrRO.",
    "..ORRRtRROtRcccrRuUOROtRuIsIrRO.",
    "..OOuUuuRtRuUUuuRUIsSuROrIikRRO.",
    "...OUIsSIuuUIsSIuUIikIROOkpcrRO.",
    "...ORiIikIrUIikIkRrkpcrROrccRRO.",
    "....ORkppkrRkkpccROrccrROtRROO..",
    "....ORcccrROrcccRROtRRROORRRO...",
    ".....OORrRmROtRRmROORROOOROO....",
    "......OORRRRRORRRROOROOOOO......",
    ".......OOOtRROOtRROOOO..........",
    ".........OOOOO..OOOO............",
    "................................",
    "................................",
)

# Material-encoded height + (M, E, R, S) per palette token for Bog Iron Bloom
_BOG_IRON_MAT: Dict[str, Tuple[int, RGBA]] = {
    ".": (0, (0, 0, 0, 0)),
    "O": (48, (8, 0, 234, 15)),
    "p": (14, (0, 0, 244, 15)),
    "c": (52, (4, 0, 238, 15)),
    "t": (72, (0, 0, 236, 15)),
    "m": (66, (0, 0, 232, 15)),
    "r": (118, (18, 0, 218, 15)),
    "R": (148, (26, 0, 210, 15)),
    "u": (176, (34, 0, 200, 15)),
    "U": (200, (40, 0, 194, 15)),
    "k": (132, (62, 0, 190, 15)),
    "i": (166, (82, 0, 182, 15)),
    "I": (196, (94, 0, 176, 15)),
    "s": (222, (106, 0, 170, 15)),
    "S": (240, (112, 0, 168, 15)),
    "w": (250, (112, 0, 168, 15)),
}


def build_bog_iron_bloom() -> Tuple[Image.Image, Image.Image, Image.Image]:
    """Return (albedo_32, mers_32, height_32) for the hand-authored Bog Iron Bloom."""
    assert len(_BOG_IRON_GRID) == 32 and all(len(row) == 32 for row in _BOG_IRON_GRID)
    albedo = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    mers = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    height = Image.new("L", (32, 32), 0)
    ap, mp, hp = albedo.load(), mers.load(), height.load()

    for y, row in enumerate(_BOG_IRON_GRID):
        for x, ch in enumerate(row):
            col = _BOG_IRON_PALETTE[ch]
            hv, mv = _BOG_IRON_MAT[ch]
            if ch != ".":
                # Subtle micro-grain so large rust/iron zones stay rich & organic
                if ch in ("R", "r", "i", "k"):
                    n = _hash_noise(x, y, 421)
                    if n > 0.55:
                        col = _shift_rgb(col, 9, 5, 3)
                        hv = min(255, hv + 6)
                    elif n < -0.60:
                        col = _shift_rgb(col, -8, -6, -4)
                        hv = max(0, hv - 6)
                # Tiny warm-white peak sparkle on two highest iron glints
                if (x, y) in ((13, 4), (20, 9)):
                    col = _BOG_IRON_PALETTE["w"]
                    hv, mv = _BOG_IRON_MAT["w"]
                # Subtle peat/ochre fleck inside two sheltered lower crevices
                if (x, y) in ((12, 20), (22, 18)):
                    col = _BOG_IRON_PALETTE["m"]
                    hv, mv = _BOG_IRON_MAT["m"]
            ap[x, y] = col
            mp[x, y] = mv
            hp[x, y] = hv
    return albedo, mers, height


# ---------------------------------------------------------------------------
# EPX (Scale2x) pixel-art-preserving upscaler (zero blur)
# ---------------------------------------------------------------------------

def _px_eq(a: RGBA, b: RGBA) -> bool:
    if a[3] < 16 and b[3] < 16:
        return True
    if a[3] != b[3]:
        return False
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]) <= 18


def scale2x_epx(src: Image.Image) -> Image.Image:
    """Clean EPX/Scale2x 2x upscaler preserving crisp pixel-art edges."""
    src = src.convert("RGBA")
    w, h = src.size
    sp = src.load()
    dst = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    dp = dst.load()

    def get(x: int, y: int) -> RGBA:
        x = max(0, min(w - 1, x))
        y = max(0, min(h - 1, y))
        return sp[x, y]

    for y in range(h):
        for x in range(w):
            p = sp[x, y]
            a = get(x, y - 1)
            b = get(x + 1, y)
            c = get(x - 1, y)
            d = get(x, y + 1)
            p1 = p2 = p3 = p4 = p
            if not _px_eq(a, d) and not _px_eq(c, b):
                p1 = c if _px_eq(c, a) else p
                p2 = b if _px_eq(a, b) else p
                p3 = c if _px_eq(c, d) else p
                p4 = b if _px_eq(d, b) else p
            dp[x * 2, y * 2] = p1
            dp[x * 2 + 1, y * 2] = p2
            dp[x * 2, y * 2 + 1] = p3
            dp[x * 2 + 1, y * 2 + 1] = p4
    return dst


# ---------------------------------------------------------------------------
# Normal & Heightmap generation (single-relief 4-map PBR)
# ---------------------------------------------------------------------------

def height_to_normal(height: Image.Image, strength: float = 2.6, mask: Optional[Image.Image] = None) -> Image.Image:
    """Generate crisp tangent-space OpenGL/Bedrock normal PNG from grayscale heightmap."""
    w, h = height.size
    hp = height.load()
    mp = mask.load() if mask is not None else None
    out = Image.new("RGBA", (w, h), (128, 128, 255, 255))
    op = out.load()

    def h_at(x: int, y: int) -> float:
        x = max(0, min(w - 1, x))
        y = max(0, min(h - 1, y))
        return hp[x, y] / 255.0

    for y in range(h):
        for x in range(w):
            if mp is not None and mp[x, y][3] == 0:
                op[x, y] = (128, 128, 255, 255)
                continue
            tl = h_at(x - 1, y - 1)
            tc = h_at(x, y - 1)
            tr = h_at(x + 1, y - 1)
            ml = h_at(x - 1, y)
            mr = h_at(x + 1, y)
            bl = h_at(x - 1, y + 1)
            bc = h_at(x, y + 1)
            br = h_at(x + 1, y + 1)
            dx = (tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl)
            dy = (bl + 2.0 * bc + br) - (tl + 2.0 * tc + tr)
            nx = -dx * strength
            ny = -dy * strength
            nz = 1.0
            inv = 1.0 / math.sqrt(nx * nx + ny * ny + nz * nz)
            op[x, y] = (
                _clamp8((nx * inv * 0.5 + 0.5) * 255.0),
                _clamp8((ny * inv * 0.5 + 0.5) * 255.0),
                _clamp8((nz * inv * 0.5 + 0.5) * 255.0),
                255,
            )
    return out


# ---------------------------------------------------------------------------
# Material classification & matte-safe MERS synthesis
# ---------------------------------------------------------------------------

def _classify_material(c: RGBA) -> str:
    r, g, b, a = c
    if a == 0:
        return "empty"
    lum = _luma(c)
    mx = max(r, g, b)
    mn = min(r, g, b)
    sat = (mx - mn) / mx if mx > 0 else 0.0

    # Emissive-like vivid cyan/teal/gold/green indicator lights
    if b > 190 and g > 170 and r < 140:
        return "glow_cyan"
    if g > 190 and r < 110 and b > 90 and b < 175:
        return "emerald"
    if r > 210 and g > 195 and b > 175:
        return "parchment_or_canvas"
    # Brass / gold
    if r > 135 and g > 95 and b < g * 0.72 and r >= g * 0.92:
        return "brass"
    # Copper / warm rust
    if r > 115 and g < r * 0.78 and b < g * 0.78 and sat > 0.30:
        return "copper"
    # Wood / leather / rope
    if r > 65 and g >= r * 0.50 and b < g * 0.78 and sat > 0.18:
        return "wood"
    # Dark steel / iron
    if lum < 92 and sat < 0.25:
        return "dark_steel"
    if sat < 0.22:
        return "steel"
    # Purple crystal (recall beacon)
    if b > 130 and r > 80 and g < r * 0.75:
        return "crystal"
    return "matte"


def _synthesize_mers_and_height(
    albedo: Image.Image,
    *,
    stem: str,
    src_mers: Optional[Image.Image] = None,
    preserve_emissive_stem: bool = False,
) -> Tuple[Image.Image, Image.Image]:
    """Generate matte-safe RGBA `_mers.png` and grayscale `_heightmap.png`."""
    w, h = albedo.size
    ap = albedo.load()
    sm = src_mers.convert("RGBA").resize((w, h), Image.NEAREST).load() if src_mers is not None else None

    mers = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    height = Image.new("L", (w, h), 0)
    mp, hp = mers.load(), height.load()

    for y in range(h):
        for x in range(w):
            c = ap[x, y]
            if c[3] == 0:
                mp[x, y] = (0, 0, 0, 0)
                hp[x, y] = 0
                continue
            mat = _classify_material(c)
            lum = _luma(c)
            emissive = 0
            subsurface = 15

            if mat == "brass":
                metal = 96 + int((lum / 255.0) * 16)
                rough = 178 - int((lum / 255.0) * 10)
            elif mat == "copper":
                metal = 82 + int((lum / 255.0) * 18)
                rough = 186 - int((lum / 255.0) * 12)
            elif mat == "steel":
                metal = 78 + int((lum / 255.0) * 24)
                rough = 182 - int((lum / 255.0) * 12)
            elif mat == "dark_steel":
                metal = 52 + int((lum / 255.0) * 28)
                rough = 204 - int((lum / 255.0) * 18)
            elif mat == "wood":
                metal = 0
                rough = 220 - int((lum / 255.0) * 18)
            elif mat == "parchment_or_canvas":
                metal = 0
                rough = 232 - int((lum / 255.0) * 14)
            elif mat == "emerald":
                metal = 18
                rough = 170
                emissive = 65 if stem in ("welding_mask", "small_hangar_door_controller_front", "airship_helm") else 0
            elif mat == "crystal":
                metal = 14
                rough = 172
                emissive = 95 if stem == "recall_beacon" else 0
            elif mat == "glow_cyan":
                metal = 12
                rough = 168
                if stem in ("holo_ball", "recall_beacon", "horizontal_hangar_door_4x4_top"):
                    emissive = 210 if stem == "holo_ball" else 140
            else:
                metal = 8
                rough = 214 - int((lum / 255.0) * 16)

            if preserve_emissive_stem and sm is not None:
                sr, sg, sb, sa = sm[x, y]
                if sg > emissive:
                    emissive = min(244, sg)
                if sa > 15:
                    subsurface = min(244, sa)

            # Enforce strict matte law so pbr_audit_alpha passes with 0 FAIL & 0 WARN
            metal = max(0, min(MATTE_METAL_CAP, metal))
            rough = max(MATTE_ROUGH_FLOOR, min(244, rough))
            emissive = max(0, min(244, emissive))

            mp[x, y] = (metal, emissive, rough, subsurface)
            # Relief height tracks luminance gently (dark seams recessed, bright rims raised)
            hp[x, y] = _clamp8(36 + (lum / 255.0) * 204)

    return mers, height


# ---------------------------------------------------------------------------
# 32x32 Item & Block-Icon Refinement Pass
# ---------------------------------------------------------------------------

def _is_floating_item(img: Image.Image) -> bool:
    w, h = img.size
    px = img.load()
    trans = sum(1 for y in range(h) for x in range(w) if px[x, y][3] < 16)
    return trans > (w * h) * 0.08


def _refine_sprite_32(src_16: Image.Image, stem: str, *, is_block_icon: bool = False) -> Image.Image:
    """EPX 2x -> crisp outline/bevel/rim-light/material-grain refinement at 32x32."""
    up = scale2x_epx(src_16)
    w, h = up.size
    assert (w, h) == (32, 32)
    px = up.load()
    floating = (not is_block_icon) and _is_floating_item(up)

    # Snapshot original alpha & RGB before directional lighting passes
    orig = [[px[x, y] for x in range(w)] for y in range(h)]
    seed_val = int(hashlib.sha256(stem.encode("utf-8")).hexdigest()[:8], 16)

    # Pass 1: Material-aware contrast tightening & subtle micro-grain (no blurry averaging!)
    for y in range(h):
        for x in range(w):
            c = orig[y][x]
            if c[3] < 16:
                px[x, y] = (0, 0, 0, 0)
                continue
            mat = _classify_material(c)
            n = _hash_noise(x, y, seed_val)
            # Subtle alternating grain on wood/rope/cloth, crisp metallic sheen on brass/steel
            if mat == "wood" and stem in ("rope_coil", "airship_helm", "skiff_kit", "frigate_kit", "guide_book"):
                shift = 7 if ((x + y) % 4 == 0 and n > 0.25) else (-7 if ((x + y) % 4 == 2 and n < -0.25) else 0)
                c = _shift_rgb(c, shift, int(shift * 0.8), int(shift * 0.5))
            elif mat == "brass":
                # Subtle brushed diagonal highlight band
                band = math.sin((x * 0.45 + y * 0.35))
                if band > 0.72:
                    c = _shift_rgb(c, 16, 13, 6)
                elif band < -0.78:
                    c = _shift_rgb(c, -12, -10, -5)
            elif mat == "steel" or mat == "dark_steel":
                if n > 0.62:
                    c = _shift_rgb(c, 8, 9, 11)
                elif n < -0.68:
                    c = _shift_rgb(c, -7, -7, -8)
            elif mat == "copper":
                if n > 0.58:
                    c = _shift_rgb(c, 12, 6, 3)
                elif n < -0.64:
                    c = _shift_rgb(c, -10, -6, -4)
            elif mat == "parchment_or_canvas" and stem in ("corvette_kit", "frigate_kit", "skiff_kit"):
                # Crisp woven sail stitching line
                if y % 6 == 0 and x % 2 == 0:
                    c = _scale_rgb(c, 0.90)
            px[x, y] = c

    # Snapshot after grain pass for neighbor bevel checks
    mid = [[px[x, y] for x in range(w)] for y in range(h)]

    def solid(x: int, y: int) -> bool:
        if x < 0 or y < 0 or x >= w or y >= h:
            return False
        return mid[y][x][3] >= 16

    # Pass 2: Directional top-left rim light & bottom-right core shadow (pixel-sharp!)
    for y in range(h):
        for x in range(w):
            c = mid[y][x]
            if c[3] < 16:
                continue
            lum = _luma(c)
            if floating:
                is_edge_nw = (not solid(x - 1, y)) or (not solid(x, y - 1))
                is_edge_se = (not solid(x + 1, y)) or (not solid(x, y + 1))
                # Inner 1px ring just inside a dark outline gets top-left rim gleam
                inner_nw = solid(x - 1, y) and solid(x, y - 1) and (
                    (not solid(x - 2, y)) or (not solid(x, y - 2))
                )
                if is_edge_nw and lum > 68:
                    c = _mix(c, (255, 246, 224, c[3]), 0.16)
                elif is_edge_se and lum > 58:
                    c = _scale_rgb(c, 0.84)
                elif inner_nw and lum > 75 and _luma(mid[y - 1][x]) < 65:
                    c = _mix(c, (255, 248, 232, c[3]), 0.22)
                # Darken outer border pixels slightly for crisp readability against sky/inventory
                if (is_edge_nw or is_edge_se) and lum <= 68 and stem != "holo_ball":
                    c = _mix(c, (22, 18, 20, c[3]), 0.45)
            else:
                # Square block icons: crisp 1px outer bevel frame + inner depth seam
                if x == 0 or y == 0:
                    c = _mix(c, (255, 248, 228, 255), 0.14) if lum > 42 else c
                elif x == w - 1 or y == h - 1:
                    c = _scale_rgb(c, 0.78)
                elif x == 1 or y == 1:
                    c = _scale_rgb(c, 0.88) if lum < 120 else _mix(c, (255, 250, 236, 255), 0.10)
            px[x, y] = c

    # Pass 3: Subtle crisp contrast around strong internal edges (unsharp-like 1px pixel bevel)
    snap = [[px[x, y] for x in range(w)] for y in range(h)]
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            c = snap[y][x]
            if c[3] < 16 or _luma(c) < 34:
                continue
            nw_l = _luma(snap[y - 1][x]) * 0.5 + _luma(snap[y][x - 1]) * 0.5
            se_l = _luma(snap[y + 1][x]) * 0.5 + _luma(snap[y][x + 1]) * 0.5
            cl = _luma(c)
            if se_l - cl > 48 and cl < 160:
                px[x, y] = _scale_rgb(c, 0.90)
            elif cl - nw_l > 52 and cl > 95 and cl < 235:
                px[x, y] = _mix(c, (255, 250, 236, c[3]), 0.12)

    # Pass 4: Targeted crisp 1px detail boosts for hero items & icons
    _apply_hero_micro_details(up, stem)

    # Pass 5: Crisp dark 1px outer silhouette outline for floating items lacking one
    if floating and stem not in ("holo_ball", "welding_gun"):
        _enforce_subtle_silhouette(up, stem)

    return up


def _apply_hero_micro_details(img: Image.Image, stem: str) -> None:
    px = img.load()
    if stem == "airship_finder":
        # Crisp crimson/ivory compass needle glint & top brass ring specular
        for (x, y, col) in (
            (15, 11, _hex("#f25f4c")), (16, 11, _hex("#f25f4c")),
            (15, 12, _hex("#c93728")), (16, 12, _hex("#d94333")),
            (15, 13, _hex("#a6291e")), (16, 13, _hex("#f25f4c")),
            (15, 15, _hex("#f6e7c1")), (16, 15, _hex("#e8cc84")),
            (15, 16, _hex("#d1b268")), (16, 16, _hex("#8c6b2d")),
            (11, 7, _hex("#fff2c2")), (12, 6, _hex("#fff2c2")),
        ):
            px[x, y] = col
    elif stem == "ship_telegraph":
        # Crisp dial glass glint & brass knob gleam
        for (x, y, col) in (
            (11, 7, _hex("#fff8dc")), (12, 6, _hex("#fff8dc")),
            (13, 6, _hex("#f2e6bc")), (15, 12, _hex("#2d2219")),
            (16, 11, _hex("#2d2219")), (17, 10, _hex("#2d2219")),
            (15, 13, _hex("#c49a3a")), (16, 13, _hex("#f2cf70")),
        ):
            if px[x, y][3] >= 16:
                px[x, y] = col
    elif stem == "airship_helm":
        # Bright emerald inlay center & brass hub gleams
        for (x, y, col) in (
            (15, 13, _hex("#8ef5c4")), (16, 13, _hex("#4fd198")),
            (15, 14, _hex("#3cb882")), (16, 14, _hex("#1f7a54")),
            (13, 11, _hex("#f7da7c")), (18, 11, _hex("#b8882e")),
        ):
            if px[x, y][3] >= 16:
                px[x, y] = col
    elif stem == "welding_mask":
        # Crisp diagonal reflection streak across emerald visor lens
        for (x, y, col) in (
            (11, 12, _hex("#b8ffdc")), (12, 11, _hex("#b8ffdc")),
            (13, 11, _hex("#72e3a8")), (12, 12, _hex("#5fd194")),
            (18, 12, _hex("#2c8759")), (19, 13, _hex("#1f6341")),
        ):
            if px[x, y][3] >= 16:
                px[x, y] = col
        # Crisp slate upper-left helmet rim gleam for dark-slot readability
        for y in range(6, 18):
            for x in range(5, 16):
                if px[x, y][3] >= 16 and (px[x - 1, y][3] < 16 or px[x, y - 1][3] < 16):
                    px[x, y] = _hex("#7c8494")
        # Tiny corner steel rivets on mask forehead
        for (x, y) in ((10, 8), (21, 8), (9, 18), (22, 18)):
            if px[x, y][3] >= 16:
                px[x, y] = _hex("#c8cfd9")
    elif stem == "welding_gun":
        # Hot ember tip highlight + warm copper collar gleam at nozzle
        for (x, y, col) in (
            (25, 5, _hex("#ffe89c")), (26, 4, _hex("#fff5cf")),
            (24, 6, _hex("#f28b30")), (25, 6, _hex("#c75220")),
            (22, 8, _hex("#e08b55")), (23, 7, _hex("#c46d39")),
        ):
            if px[x, y][3] >= 16:
                px[x, y] = col
    elif stem == "mining_mech_kit":
        # Crisp brass clasp & corner steel rivets
        for (x, y) in ((6, 12), (25, 12), (6, 25), (25, 25)):
            if px[x, y][3] >= 16:
                px[x, y] = _hex("#f0cf70")
        for (x, y) in ((15, 17), (16, 17), (15, 18), (16, 18)):
            px[x, y] = _hex("#f7db86") if (x, y) == (15, 17) else _hex("#c79632")
    elif stem == "guide_book":
        # Crisp gilded corner caps & page highlight
        for (x, y) in ((8, 5), (9, 5), (8, 6), (22, 5), (23, 5), (23, 6), (22, 26), (23, 26)):
            if px[x, y][3] >= 16:
                px[x, y] = _hex("#f2cf70")
        for x in range(10, 22):
            if px[x, 26][3] >= 16:
                px[x, 26] = _hex("#efe2c2") if x % 2 == 0 else _hex("#d9c59a")
    elif stem == "holo_ball":
        # Smooth crisp specular arc on upper-left holographic globe
        for (x, y, col) in (
            (10, 9, _hex("#e8fcff")), (11, 8, _hex("#e8fcff")), (12, 8, _hex("#b8f3ff")),
            (9, 10, _hex("#c7f6ff")), (10, 10, _hex("#9be9ff")),
        ):
            if px[x, y][3] >= 16:
                px[x, y] = col
    elif stem == "recall_beacon":
        # Bright cyan beacon gem glint & amethyst facet highlight
        for (x, y, col) in (
            (15, 9, _hex("#e3fbff")), (16, 9, _hex("#7de7ff")),
            (14, 17, _hex("#d5a6ff")), (15, 17, _hex("#b06ef2")),
        ):
            if px[x, y][3] >= 16:
                px[x, y] = col
    elif stem == "cannon_front":
        # Crisp corner brass bolts on cannon bezel
        for (x, y) in ((4, 4), (27, 4), (4, 27), (27, 27)):
            px[x, y] = _hex("#f5d77f")
            if x + 1 < 31 and y + 1 < 31:
                px[x + 1 if x < 16 else x - 1, y] = _hex("#9e7323")
    elif stem == "horizontal_hatch_frame":
        # Razor-sharp diagonal hazard stripes along top & bottom rails
        for y in (0, 1, 2, 3, 28, 29, 30, 31):
            for x in range(32):
                stripe = ((x + y) // 4) % 2 == 0
                if y in (0, 31):
                    px[x, y] = _hex("#c49314") if stripe else _hex("#18191e")
                else:
                    px[x, y] = _hex("#f2bd1d") if stripe else _hex("#23252c")
    elif stem == "horizontal_hatch_panel":
        # Clean diagonal tread ribs + bright corner brass bolts
        for y in range(4, 28):
            for x in range(4, 28):
                phase = (x + y) % 6
                if phase == 0:
                    px[x, y] = _hex("#6c7380")
                elif phase == 1:
                    px[x, y] = _hex("#525763")
                elif phase == 3:
                    px[x, y] = _hex("#363a42")
        for (x, y) in ((3, 3), (28, 3), (3, 28), (28, 28)):
            px[x, y] = _hex("#f0c85e")
        for (x, y) in ((2, 2), (29, 2), (2, 29), (29, 29)):
            px[x, y] = _hex("#4a4f5c")
    elif stem in ("hangar_door_controller_front", "small_hangar_door_controller_front", "drawbridge_controller_front"):
        # Clean 4-corner panel rivets
        for (x, y) in ((3, 3), (28, 3), (3, 28), (28, 28)):
            px[x, y] = _hex("#b8bfc9")


def _enforce_subtle_silhouette(img: Image.Image, stem: str) -> None:
    """Darken bright stray outermost pixels adjacent to transparency for crisp icon contrast."""
    w, h = img.size
    px = img.load()
    snap = [[px[x, y] for x in range(w)] for y in range(h)]
    outline_col = _hex("#261c16") if stem in ("airship_helm", "rope_coil", "welding_apron", "guide_book", "skiff_kit", "frigate_kit", "pocket_door", "ship_telegraph", "airship_finder") else _hex("#1b1d24")
    for y in range(h):
        for x in range(w):
            c = snap[y][x]
            if c[3] < 16:
                continue
            touches_air = False
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nx, ny = x + dx, y + dy
                if nx < 0 or ny < 0 or nx >= w or ny >= h or snap[ny][nx][3] < 16:
                    touches_air = True
                    break
            if touches_air and _luma(c) > 95:
                px[x, y] = _mix(c, outline_col, 0.38)


# ---------------------------------------------------------------------------
# Mining Mech 256x256 Per-Face UV Refinement (100% identical UV layout!)
# ---------------------------------------------------------------------------

def _classify_mech_rect(
    pixels: List[RGBA],
    bones: Sequence[str],
) -> str:
    if not pixels:
        return "empty"
    n = len(pixels)
    mr = sum(c[0] for c in pixels) / n
    mg = sum(c[1] for c in pixels) / n
    mb = sum(c[2] for c in pixels) / n

    yellow = 0
    black = 0
    copper = 0
    verdigris = 0
    brass = 0
    steel = 0
    glass = 0
    for r, g, b, _a in pixels:
        lum = _luma((r, g, b))
        if r > 175 and g > 130 and b < 95:
            yellow += 1
        elif lum < 44:
            black += 1
        elif g > r + 10 and b > r and lum > 70 and lum < 175:
            verdigris += 1
        elif r > 125 and g < r * 0.72 and b < g * 0.80:
            copper += 1
        elif r > 120 and g > 85 and b < g * 0.74:
            brass += 1
        elif b > 170 and g > 165 and r > 150:
            glass += 1
        else:
            steel += 1

    # Hazard stripes strictly require BOTH high-contrast yellow AND deep black bands.
    if yellow / n > 0.16 and black / n > 0.22:
        return "hazard"
    # Tinted amber armored canopy visor glass (`canopy` bone bright orange-gold panels).
    if "canopy" in bones and mr > 205 and mg > 140 and mb < 105:
        return "canopy_amber"
    if glass / n > 0.30 or ("canopy" in bones and glass / n > 0.16):
        return "cockpit"
    if (copper + verdigris) / n > 0.35 or (mr > 145 and mg < mr * 0.72 and mb < mg * 0.78):
        return "copper"
    if (brass + yellow) / n > 0.42 or (mr > 150 and mg > 110 and mb < 105):
        return "brass"
    if "drill_bit" in bones and steel / n > 0.40:
        return "drill"
    if ("claw_top" in bones or "claw_bottom" in bones or "claw_fore" in bones) and steel / n > 0.40:
        return "claw"
    return "steel"


def refine_mining_mech(
    src_png: Path,
    geo_path: Path,
    src_mers_path: Optional[Path] = None,
) -> Tuple[Image.Image, Image.Image, Image.Image, Dict[str, int]]:
    """Refine every UV face inside `mining_mech.png` at 256x256 with ZERO UV shift."""
    src = Image.open(src_png).convert("RGBA")
    w, h = src.size
    assert (w, h) == (256, 256), f"Expected 256x256 mining_mech.png, got {w}x{h}"

    geo = json.loads(geo_path.read_text(encoding="utf-8"))["minecraft:geometry"][0]
    rect_bones: Dict[Tuple[int, int, int, int], List[str]] = {}
    for bone in geo.get("bones", []):
        bname = bone["name"]
        for cube in bone.get("cubes", []):
            uv = cube.get("uv")
            if not isinstance(uv, dict):
                continue
            for _face, fdata in uv.items():
                u, v = fdata["uv"]
                us, vs = fdata["uv_size"]
                x0 = max(0, min(w, int(math.floor(min(u, u + us)))))
                y0 = max(0, min(h, int(math.floor(min(v, v + vs)))))
                x1 = max(0, min(w, int(math.ceil(max(u, u + us)))))
                y1 = max(0, min(h, int(math.ceil(max(v, v + vs)))))
                if x1 <= x0 or y1 <= y0:
                    continue
                rect_bones.setdefault((x0, y0, x1, y1), []).append(bname)

    out = src.copy()
    op = out.load()
    sp = src.load()

    mers = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    height = Image.new("L", (w, h), 0)
    mp, hp = mers.load(), height.load()

    # Track counts by material class
    class_counts: Dict[str, int] = {}

    # Seed default matte-safe MERS for every opaque pixel first (covers any seam padding)
    for y in range(h):
        for x in range(w):
            c = sp[x, y]
            if c[3] == 0:
                continue
            mp[x, y] = (64, 0, 198, 15)
            hp[x, y] = _clamp8(48 + (_luma(c) / 255.0) * 180)

    # Sort larger rects first so smaller sub-rects refine cleanly on top if any overlap
    sorted_rects = sorted(rect_bones.items(), key=lambda kv: -((kv[0][2] - kv[0][0]) * (kv[0][3] - kv[0][1])))

    for (x0, y0, x1, y1), bones in sorted_rects:
        rw, rh = x1 - x0, y1 - y0
        sample = [sp[x, y] for y in range(y0, y1) for x in range(x0, x1) if sp[x, y][3] > 0]
        if not sample:
            continue
        kind = _classify_mech_rect(sample, bones)
        class_counts[kind] = class_counts.get(kind, 0) + 1
        rseed = (x0 * 73856093) ^ (y0 * 19349663)

        for y in range(y0, y1):
            ly = y - y0
            for x in range(x0, x1):
                lx = x - x0
                if sp[x, y][3] == 0:
                    continue
                on_border = lx == 0 or ly == 0 or lx == rw - 1 or ly == rh - 1
                is_nw = lx == 0 or ly == 0
                n = _hash_noise(x, y, rseed)

                if kind == "hazard":
                    period = 6 if min(rw, rh) >= 12 else 4
                    phase = (lx + ly) % period
                    is_yellow = phase < (period // 2)
                    if is_yellow:
                        col = _hex("#f2bd1d")
                        if phase == 0:
                            col = _hex("#ffd447")
                        elif phase == (period // 2) - 1:
                            col = _hex("#c99412")
                        # Subtle scuff grime near edges
                        if on_border:
                            col = _mix(col, _hex("#3b3019"), 0.35)
                        elif n > 0.72:
                            col = _shift_rgb(col, -16, -14, -8)
                        mp[x, y] = (14, 0, 210 if not on_border else 224, 15)
                        hp[x, y] = 178 if not on_border else 150
                    else:
                        col = _hex("#23252c")
                        if n > 0.70:
                            col = _hex("#31353e")
                        mp[x, y] = (18, 0, 226, 15)
                        hp[x, y] = 160 if not on_border else 138
                    op[x, y] = col

                elif kind == "copper":
                    horiz = rw >= rh
                    coord = ly if horiz else lx
                    span = max(1, rh if horiz else rw)
                    seam_coord = lx if horiz else ly
                    # Cylindrical shading ridge across pipe cross-section
                    t = (coord / max(1, span - 1)) if span > 1 else 0.5
                    ridge = 1.0 - abs(t - 0.34) * 2.0
                    if ridge > 0.62:
                        col = _hex("#d68755")
                        hv = 206
                    elif ridge > 0.20:
                        col = _hex("#b56638")
                        hv = 180
                    elif ridge > -0.25:
                        col = _hex("#8c4a26")
                        hv = 152
                    else:
                        col = _hex("#613019")
                        hv = 122
                    metal = 92
                    rough = 182
                    # Soldered copper seam rings every 8 px (with subtle verdigris ONLY in seams)
                    if (seam_coord % 8 == 0 and seam_coord not in (0, (rw if horiz else rh) - 1)) or on_border:
                        if n > 0.45 and seam_coord % 8 == 0:
                            col = _hex("#508e7e")  # restrained verdigris oxidation
                            metal = 24
                            rough = 224
                        else:
                            col = _mix(col, _hex("#3d1f12"), 0.48)
                            metal = 68
                            rough = 202
                        hv = max(84, hv - 38)
                    op[x, y] = col
                    mp[x, y] = (metal, 0, rough, 15)
                    hp[x, y] = hv

                elif kind == "brass":
                    # Clean brushed metallic grain + crisp bevel frame + corner rivets
                    brushed = math.sin(ly * 0.85) * 0.5 + n * 0.25
                    if brushed > 0.38:
                        col = _hex("#dbb046")
                        hv = 192
                    elif brushed > -0.35:
                        col = _hex("#b88a2c")
                        hv = 176
                    else:
                        col = _hex("#946a1f")
                        hv = 160
                    metal = 104
                    rough = 176
                    if on_border:
                        col = _hex("#f2d277") if is_nw else _hex("#6b4b16")
                        hv = 206 if is_nw else 124
                        rough = 170 if is_nw else 198
                    elif rw >= 8 and rh >= 8 and lx in (2, rw - 3) and ly in (2, rh - 3):
                        col = _hex("#f7e097")
                        hv = 228
                        metal = 112
                        rough = 168
                    elif rw >= 16 and rh >= 16 and (lx == rw // 2 or ly == rh // 2):
                        col = _mix(col, _hex("#593e12"), 0.55)
                        hv = 128
                        rough = 208
                    op[x, y] = col
                    mp[x, y] = (metal, 0, rough, 15)
                    hp[x, y] = hv

                elif kind == "drill":
                    # Razor-sharp helical spiral drill flutes with rock-dust edge wear
                    phase = (lx + ly * 2) % 6
                    if phase == 0:
                        col = _hex("#c5cfdc")
                        hv = 230
                        metal = 112
                        rough = 168
                    elif phase == 1:
                        col = _hex("#939ead")
                        hv = 202
                        metal = 102
                        rough = 176
                    elif phase == 2:
                        col = _hex("#697382")
                        hv = 168
                        metal = 88
                        rough = 188
                    elif phase == 3:
                        col = _hex("#474f5c")
                        hv = 132
                        metal = 68
                        rough = 202
                    else:
                        col = _hex("#2d323b")
                        hv = 94
                        metal = 48
                        rough = 216
                    if on_border and is_nw:
                        col = _mix(col, _hex("#dde4ee"), 0.30)
                    elif n > 0.78 and phase in (3, 4):
                        # Light limestone rock-dust trapped in flute trough
                        col = _hex("#8c887d")
                        metal = 12
                        rough = 232
                    op[x, y] = col
                    mp[x, y] = (metal, 0, rough, 15)
                    hp[x, y] = hv

                elif kind == "canopy_amber":
                    # Warm tinted amber armored canopy visor with crisp diagonal specular sheen
                    if on_border:
                        col = _hex("#8c5514") if not is_nw else _hex("#d99a34")
                        mp[x, y] = (88, 0, 184, 15)
                        hp[x, y] = 198
                    else:
                        diag = lx + ly
                        if diag in (6, 7, 14, 15):
                            col = _hex("#ffe89e")
                            em = 36
                        elif diag in (5, 8, 13, 16):
                            col = _hex("#f7c44a")
                            em = 24
                        else:
                            col = _hex("#e09826")
                            em = 14
                        mp[x, y] = (20, em, 168, 15)
                        hp[x, y] = 152
                    op[x, y] = col

                elif kind == "cockpit":
                    # Clean steel cockpit grating bars over crisp pale-sky armored glass
                    bar_v = (rw >= 6 and lx % 4 == 0)
                    bar_h = (rh >= 8 and ly % 6 == 0)
                    if on_border or bar_v or bar_h:
                        col = _hex("#444a55") if is_nw and on_border else _hex("#262a31")
                        op[x, y] = col
                        mp[x, y] = (72, 0, 198, 15)
                        hp[x, y] = 208
                    else:
                        diag = (lx + ly) % 7
                        if diag in (0, 1):
                            col = _hex("#e8f6fb")
                        elif diag == 2:
                            col = _hex("#cbe7f2")
                        else:
                            col = _hex("#97c7db")
                        op[x, y] = col
                        mp[x, y] = (18, 0, 168, 15)
                        hp[x, y] = 148

                elif kind == "claw":
                    # Heavy dark forged steel with scuffed bright jaw wear edges
                    col = _hex("#3e434d")
                    hv = 166
                    metal = 88
                    rough = 192
                    if on_border:
                        if is_nw:
                            col = _hex("#8f98a6")  # bright worn jaw edge
                            metal = 108
                            rough = 172
                            hv = 204
                        else:
                            col = _hex("#1c1f24")
                            metal = 52
                            rough = 214
                            hv = 118
                    elif rw >= 10 and rh >= 10 and lx in (2, rw - 3) and ly in (2, rh - 3):
                        col = _hex("#c99d3b")  # heavy brass bolt
                        metal = 104
                        rough = 176
                        hv = 220
                    elif n > 0.66:
                        col = _hex("#575e6b")
                        hv = 180
                    elif n < -0.68:
                        col = _hex("#2b2f36")
                        hv = 146
                    op[x, y] = col
                    mp[x, y] = (metal, 0, rough, 15)
                    hp[x, y] = hv

                else:  # steel armor plates
                    base_dark = _luma(sp[x, y]) < 62
                    if base_dark:
                        col = _hex("#2a2e35")
                        if n > 0.64:
                            col = _hex("#383d47")
                        elif n < -0.68:
                            col = _hex("#1f2228")
                        metal, rough, hv = 62, 206, 154
                    else:
                        col = _hex("#474d59")
                        if n > 0.62:
                            col = _hex("#5c6370")
                        elif n < -0.66:
                            col = _hex("#363b45")
                        metal, rough, hv = 82, 192, 168

                    if on_border:
                        col = _hex("#6c7482") if is_nw else _hex("#17191e")
                        hv = 194 if is_nw else 112
                        rough = 182 if is_nw else 218
                    elif rw >= 14 and rh >= 14 and (lx == rw // 2 or ly == rh // 2):
                        # Crisp recessed armor plate seam
                        col = _hex("#1c1f24")
                        hv = 114
                        rough = 220
                        metal = 42
                    elif rw >= 14 and rh >= 14 and ((lx == rw // 2 + 1) or (ly == rh // 2 + 1)):
                        col = _shift_rgb(col, 14, 15, 17)
                        hv = 184
                    elif rw >= 8 and rh >= 8 and lx in (2, rw - 3) and ly in (2, rh - 3):
                        # Warm brass rivet pins on armor plate corners
                        col = _hex("#e5bd55")
                        metal = 108
                        rough = 172
                        hv = 226
                    op[x, y] = col
                    mp[x, y] = (metal, 0, rough, 15)
                    hp[x, y] = hv

    return out, mers, height, class_counts


# ---------------------------------------------------------------------------
# Save 4-map PBR bundle + single-relief .texture_set.json
# ---------------------------------------------------------------------------

def _write_pbr_bundle(
    dest_dir: Path,
    stem: str,
    albedo: Image.Image,
    mers: Image.Image,
    height: Image.Image,
    *,
    normal_strength: float = 2.6,
) -> Dict[str, str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    color_p = dest_dir / f"{stem}.png"
    mers_p = dest_dir / f"{stem}_mers.png"
    normal_p = dest_dir / f"{stem}_normal.png"
    height_p = dest_dir / f"{stem}_heightmap.png"
    ts_p = dest_dir / f"{stem}.texture_set.json"

    normal = height_to_normal(height, strength=normal_strength, mask=albedo)
    albedo.save(color_p, "PNG", optimize=True)
    mers.save(mers_p, "PNG", optimize=True)
    normal.save(normal_p, "PNG", optimize=True)
    height.save(height_p, "PNG", optimize=True)

    # Enforce 4-map PBR rule: wire ONLY ONE relief layer (`normal`) in texture_set.json
    ts_doc = {
        "format_version": "1.21.30",
        "minecraft:texture_set": {
            "color": stem,
            "metalness_emissive_roughness_subsurface": f"{stem}_mers",
            "normal": f"{stem}_normal",
        },
    }
    ts_p.write_text(json.dumps(ts_doc, indent=2) + "\n", encoding="utf-8")
    return {
        "color": hashlib.sha256(color_p.read_bytes()).hexdigest(),
        "mers": hashlib.sha256(mers_p.read_bytes()).hexdigest(),
        "normal": hashlib.sha256(normal_p.read_bytes()).hexdigest(),
        "heightmap": hashlib.sha256(height_p.read_bytes()).hexdigest(),
    }


# ---------------------------------------------------------------------------
# Before / After Contact Sheet (pure nearest-neighbor upscaling)
# ---------------------------------------------------------------------------

def _mers_preview(mers_im: Image.Image, albedo_im: Image.Image) -> Image.Image:
    """Render MERS (R=Metal, G=Emissive, B=Roughness) opaque where albedo is visible."""
    mw, mh = mers_im.size
    mp = mers_im.convert("RGBA").load()
    ap = albedo_im.convert("RGBA").load()
    out = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
    op = out.load()
    for y in range(mh):
        for x in range(mw):
            if ap[x, y][3] == 0:
                continue
            r, g, b, _a = mp[x, y]
            op[x, y] = (r, g, b, 255)
    return out


def _draw_checker(sheet: Image.Image, x: int, y: int, size: int, cell: int = 8) -> None:
    d = ImageDraw.Draw(sheet)
    for cy in range(0, size, cell):
        for cx in range(0, size, cell):
            col = (54, 58, 68, 255) if ((cx // cell) + (cy // cell)) % 2 == 0 else (44, 48, 56, 255)
            d.rectangle([x + cx, y + cy, min(x + size - 1, x + cx + cell - 1), min(y + size - 1, y + cy + cell - 1)], fill=col)


def _build_contact_sheet(
    out_path: Path,
    item_pairs: Sequence[Tuple[str, Image.Image, Image.Image, Image.Image]],
    block_pairs: Sequence[Tuple[str, Image.Image, Image.Image, Image.Image]],
    mech_before: Image.Image,
    mech_after: Image.Image,
    mech_mers: Image.Image,
) -> None:
    font = ImageFont.load_default()
    width = 1280
    pad = 20

    # Layout heights
    hero_h = 260
    cols = 4
    card_w = (width - pad * (cols + 1)) // cols  # 295
    card_h = 112
    item_rows = (len(item_pairs) + cols - 1) // cols
    block_rows = (len(block_pairs) + cols - 1) // cols
    items_sec_h = 38 + item_rows * (card_h + 10)
    blocks_sec_h = 38 + block_rows * (card_h + 10)
    mech_sec_h = 46 + 524 + 224
    total_h = 74 + hero_h + items_sec_h + blocks_sec_h + mech_sec_h + pad

    sheet = Image.new("RGBA", (width, total_h), (20, 22, 28, 255))
    draw = ImageDraw.Draw(sheet)

    # Header bar
    draw.rectangle([0, 0, width, 58], fill=(30, 33, 42, 255))
    draw.text((pad, 14), "AIRSHIP ADD-ON  |  32x32 ITEM REFINEMENT & 256x256 MINING MECH UV UPGRADE  (BEFORE -> AFTER, NEAREST-NEIGHBOR)", fill=(244, 214, 132, 255), font=font)
    draw.text((pad, 34), "Read-only source: C:\\Users\\Nkara\\air-ship-mincraft-addon   |   Staged output: .forge2\\airship_art_upgrade\\   |   4-Map Matte PBR (R>=168, M<=112)", fill=(176, 184, 200, 255), font=font)

    y = 72
    # Section 1: Hero Bog Iron Bloom
    bog = next((p for p in item_pairs if p[0] == "bog_iron_bloom"), None)
    if bog is not None:
        _, b_pre, b_post, b_mers = bog
        draw.rectangle([pad, y, width - pad, y + hero_h - 14], fill=(30, 34, 44, 255), outline=(188, 128, 56, 255), width=2)
        draw.text((pad + 16, y + 12), "PRIORITY #1 HERO: BOG IRON BLOOM  (16x16 -> 32x32 Hand-Authored Slag Nodules, Charcoal Pores, Oxidized Rust & Forged Glints)", fill=(248, 198, 120, 255), font=font)
        sz = 192
        bx = pad + 32
        by = y + 38
        for label, im_src, dx in (
            ("BEFORE (16x16, 12x zoom)", b_pre, 0),
            ("AFTER (32x32, 6x zoom)", b_post, sz + 44),
            ("MATTE MERS RGB (R=M G=E B=R)", _mers_preview(b_mers, b_post), (sz + 44) * 2),
        ):
            _draw_checker(sheet, bx + dx, by, sz, cell=12)
            sheet.alpha_composite(im_src.resize((sz, sz), Image.NEAREST), (bx + dx, by))
            draw.rectangle([bx + dx, by, bx + dx + sz - 1, by + sz - 1], outline=(96, 102, 118, 255))
            draw.text((bx + dx, by - 14), label, fill=(210, 216, 228, 255), font=font)
        # Notes panel
        nx = bx + (sz + 44) * 3 + 12
        notes = (
            "Material Palette:",
            "- Crisp 1px #1b1512 outline",
            "- Deep pores #201815 / #2f2420",
            "- Bog rust #7c3519 -> #e5964b",
            "- Iron core #3f444d -> #d5dde8",
            "- Forged peak glints #f2f6fb",
            "- Peat flecks #6c6236 in crevices",
            "",
            "Matte PBR Bounds:",
            "- Roughness B: 168..244",
            "- Metalness R: 0..112",
            "- Relief: bog_iron_bloom_normal",
            "- Height: bog_iron_bloom_heightmap",
        )
        for i, line in enumerate(notes):
            draw.text((nx, by + 6 + i * 14), line, fill=(216, 222, 232, 255), font=font)
    y += hero_h

    def _draw_card_grid(title: str, pairs: Sequence[Tuple[str, Image.Image, Image.Image, Image.Image]], start_y: int) -> int:
        draw.text((pad, start_y + 4), title, fill=(244, 214, 132, 255), font=font)
        draw.line([pad, start_y + 22, width - pad, start_y + 22], fill=(70, 76, 92, 255))
        cy0 = start_y + 32
        for idx, (stem, pre, post, mers_im) in enumerate(pairs):
            col = idx % cols
            row = idx // cols
            cx = pad + col * (card_w + pad)
            cy = cy0 + row * (card_h + 10)
            draw.rectangle([cx, cy, cx + card_w - 1, cy + card_h - 1], fill=(32, 36, 46, 255), outline=(72, 78, 94, 255))
            draw.text((cx + 8, cy + 6), stem, fill=(232, 236, 244, 255), font=font)
            sz = 64
            ix = cx + 10
            iy = cy + 26
            _draw_checker(sheet, ix, iy, sz, cell=8)
            sheet.alpha_composite(pre.resize((sz, sz), Image.NEAREST), (ix, iy))
            draw.text((ix + sz + 8, iy + 26), "->", fill=(244, 214, 132, 255), font=font)
            ax = ix + sz + 26
            _draw_checker(sheet, ax, iy, sz, cell=8)
            sheet.alpha_composite(post.resize((sz, sz), Image.NEAREST), (ax, iy))
            # Mini 48x48 MERS swatch on right
            mx = ax + sz + 18
            my = iy + 8
            _draw_checker(sheet, mx, my, 48, cell=8)
            sheet.alpha_composite(_mers_preview(mers_im, post).resize((48, 48), Image.NEAREST), (mx, my))
            draw.text((ix, cy + 94), "16x16", fill=(154, 162, 178, 255), font=font)
            draw.text((ax, cy + 94), "32x32", fill=(142, 218, 168, 255), font=font)
            draw.text((mx, cy + 94), "MERS", fill=(154, 162, 178, 255), font=font)
        rows = (len(pairs) + cols - 1) // cols
        return cy0 + rows * (card_h + 10)

    y = _draw_card_grid(f"CUSTOM AIRSHIP ITEMS ({len(item_pairs)} icons: 16x16 -> 32x32)", item_pairs, y)
    y = _draw_card_grid(f"BLOCK-BASED ITEM / DOOR / CANNON / HATCH ICONS ({len(block_pairs)} icons: 16x16 -> 32x32)", block_pairs, y)

    # Section 4: Mining Mech 256x256 UV Sheet + Zoomed Crops
    draw.text((pad, y + 6), "MINING MECH UV SHEET (256x256 -> 256x256, 820 Exact UV Rects Preserved - 2x Nearest Preview + 4x Material Crops)", fill=(244, 214, 132, 255), font=font)
    draw.line([pad, y + 24, width - pad, y + 24], fill=(70, 76, 92, 255))
    my = y + 36
    msz = 512
    for label, im_m, mx in (("BEFORE (256x256, 2x)", mech_before, pad), ("AFTER (256x256, 2x)", mech_after, pad + msz + 32)):
        _draw_checker(sheet, mx, my, msz, cell=16)
        sheet.alpha_composite(im_m.resize((msz, msz), Image.NEAREST), (mx, my))
        draw.rectangle([mx, my, mx + msz - 1, my + msz - 1], outline=(96, 102, 118, 255))
        draw.text((mx, my + msz + 4), label, fill=(214, 220, 232, 255), font=font)

    # Right column: MERS mini + 4x zoomed crops (hazard/steel/brass/copper & cockpit)
    rx = pad + (msz + 32) * 2 + 8
    draw.text((rx, my), "MERS RGB (256x256)", fill=(210, 216, 228, 255), font=font)
    _draw_checker(sheet, rx, my + 16, 152, cell=8)
    sheet.alpha_composite(_mers_preview(mech_mers, mech_after).resize((152, 152), Image.NEAREST), (rx, my + 16))
    draw.rectangle([rx, my + 16, rx + 151, my + 167], outline=(96, 102, 118, 255))

    # Zoomed 4x detail crops (38x38 source -> 152x152 preview)
    cy = my + 188
    crops = (
        ("TOP-LEFT BEFORE", mech_before.crop((0, 0, 64, 64))),
        ("TOP-LEFT AFTER", mech_after.crop((0, 0, 64, 64))),
    )
    for idx, (clbl, cim) in enumerate(crops):
        yy = cy + idx * 170
        draw.text((rx, yy), clbl, fill=(210, 216, 228, 255), font=font)
        _draw_checker(sheet, rx, yy + 16, 152, cell=8)
        sheet.alpha_composite(cim.resize((152, 152), Image.NEAREST), (rx, yy + 16))
        draw.rectangle([rx, yy + 16, rx + 151, yy + 167], outline=(96, 102, 118, 255))

    # Bottom zoomed crop strip: copper/brass/steel/hazard/drill/cockpit (before vs after)
    by = my + msz + 28
    crop_specs = (
        ("Hazard & Steel", (0, 0, 48, 32)),
        ("Boiler & Brass", (80, 0, 128, 32)),
        ("Canopy Visor", (112, 0, 160, 32)),
        ("Copper Pipes", (0, 28, 48, 60)),
        ("Rivets & Trim", (96, 128, 144, 160)),
        ("Drill & Claw", (0, 176, 48, 208)),
    )
    cw = (width - pad * 2 - 5 * 14) // 6
    for i, (clbl, box) in enumerate(crop_specs):
        cx = pad + i * (cw + 14)
        draw.text((cx, by), clbl, fill=(224, 230, 240, 255), font=font)
        b_crop = mech_before.crop(box).resize((cw, 62), Image.NEAREST)
        a_crop = mech_after.crop(box).resize((cw, 62), Image.NEAREST)
        draw.text((cx, by + 13), "BEFORE:", fill=(255, 216, 144, 255), font=font)
        draw.rectangle([cx, by + 25, cx + cw - 1, by + 86], fill=(44, 48, 56, 255), outline=(86, 92, 108, 255))
        sheet.alpha_composite(b_crop, (cx, by + 25))
        draw.rectangle([cx, by + 25, cx + cw - 1, by + 86], outline=(86, 92, 108, 255))
        draw.text((cx, by + 91), "AFTER:", fill=(154, 244, 186, 255), font=font)
        draw.rectangle([cx, by + 103, cx + cw - 1, by + 164], fill=(44, 48, 56, 255), outline=(112, 198, 142, 255))
        sheet.alpha_composite(a_crop, (cx, by + 103))
        draw.rectangle([cx, by + 103, cx + cw - 1, by + 164], outline=(112, 198, 142, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, "PNG", optimize=True)


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def run_upgrade(source_rp: Path = DEFAULT_SOURCE_RP, out_dir: Path = DEFAULT_OUT_DIR) -> Dict[str, object]:
    src_tex = source_rp / "textures"
    src_geo = source_rp / "models" / "entity" / "mining_mech.geo.json"
    if not src_tex.is_dir():
        raise FileNotFoundError(f"Source textures directory missing: {src_tex}")
    if not src_geo.is_file():
        raise FileNotFoundError(f"Mining Mech geometry missing: {src_geo}")

    out_tex = out_dir / "textures"
    out_items = out_tex / "items"
    out_blocks = out_tex / "blocks"
    out_entity = out_tex / "entity"

    item_pairs: List[Tuple[str, Image.Image, Image.Image, Image.Image]] = []
    block_pairs: List[Tuple[str, Image.Image, Image.Image, Image.Image]] = []
    records: List[Dict[str, object]] = []
    atlas_entries: Dict[str, Dict[str, str]] = {}

    # 1. All 18 custom items (16x16 -> 32x32)
    item_files = sorted(
        p for p in (src_tex / "items").glob("*.png")
        if not any(p.name.endswith(sfx) for sfx in pa.PBR_SUFFIXES)
    )
    for p in item_files:
        stem = p.stem
        pre = Image.open(p).convert("RGBA")
        src_mers_p = p.with_name(f"{stem}_mers.png")
        src_mers = Image.open(src_mers_p).convert("RGBA") if src_mers_p.is_file() else None

        if stem == "bog_iron_bloom":
            post, mers, height = build_bog_iron_bloom()
            norm_strength = 3.2
        else:
            post = _refine_sprite_32(pre, stem, is_block_icon=False)
            mers, height = _synthesize_mers_and_height(
                post,
                stem=stem,
                src_mers=src_mers,
                preserve_emissive_stem=(stem == "holo_ball"),
            )
            norm_strength = 2.6

        hashes = _write_pbr_bundle(out_items, stem, post, mers, height, normal_strength=norm_strength)
        item_pairs.append((stem, pre, post, mers))
        atlas_entries[f"airship_{stem}"] = {"textures": f"textures/items/{stem}"}
        records.append({
            "group": "items",
            "stem": stem,
            "size_before": list(pre.size),
            "size_after": list(post.size),
            "hashes": hashes,
        })

    # 2. Key block-based icons (cannon / hangar / hatch / drawbridge: 16x16 -> 32x32)
    for stem in BLOCK_ICON_STEMS:
        p = src_tex / "blocks" / f"{stem}.png"
        if not p.is_file():
            continue
        pre = Image.open(p).convert("RGBA")
        src_mers_p = p.with_name(f"{stem}_mers.png")
        src_mers = Image.open(src_mers_p).convert("RGBA") if src_mers_p.is_file() else None
        post = _refine_sprite_32(pre, stem, is_block_icon=True)
        mers, height = _synthesize_mers_and_height(post, stem=stem, src_mers=src_mers)
        hashes = _write_pbr_bundle(out_blocks, stem, post, mers, height, normal_strength=2.8)
        block_pairs.append((stem, pre, post, mers))
        atlas_entries[f"airship_icon_{stem}"] = {"textures": f"textures/blocks/{stem}"}
        records.append({
            "group": "blocks",
            "stem": stem,
            "size_before": list(pre.size),
            "size_after": list(post.size),
            "hashes": hashes,
        })

    # 3. Mining Mech UV sheet (256x256 -> 256x256, 820 exact UV rects preserved)
    mech_p = src_tex / "entity" / "mining_mech.png"
    mech_before = Image.open(mech_p).convert("RGBA")
    mech_mers_p = src_tex / "entity" / "mining_mech_mers.png"
    mech_after, mech_mers, mech_height, mech_classes = refine_mining_mech(
        mech_p, src_geo, mech_mers_p if mech_mers_p.is_file() else None
    )
    mech_hashes = _write_pbr_bundle(out_entity, "mining_mech", mech_after, mech_mers, mech_height, normal_strength=2.5)
    records.append({
        "group": "entity",
        "stem": "mining_mech",
        "size_before": list(mech_before.size),
        "size_after": list(mech_after.size),
        "uv_rect_classes": dict(sorted(mech_classes.items())),
        "hashes": mech_hashes,
    })

    # Scoped item_texture.json for staged PBR audit
    atlas_doc = {
        "resource_pack_name": "airship_art_upgrade",
        "texture_name": "atlas.items",
        "texture_data": dict(sorted(atlas_entries.items())),
    }
    (out_tex / "item_texture.json").write_text(json.dumps(atlas_doc, indent=2) + "\n", encoding="utf-8")

    # 4. Before / After Contact Sheet (nearest-neighbor)
    sheet_path = out_dir / "before_after_sheet.png"
    _build_contact_sheet(sheet_path, item_pairs, block_pairs, mech_before, mech_after, mech_mers)

    # 5. Audit staged output with pbr_audit_alpha
    audit = pa.audit_pack_pbr(out_dir, check_matte=True, check_pow2=True)
    (out_dir / "pbr_audit_report.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")

    manifest = {
        "schema": "airship_art_upgrade/v1",
        "source_rp_readonly": str(source_rp),
        "out_dir": str(out_dir),
        "items_upgraded": len(item_pairs),
        "block_icons_upgraded": len(block_pairs),
        "mining_mech_size_before": list(mech_before.size),
        "mining_mech_size_after": list(mech_after.size),
        "mining_mech_uv_rect_classes": dict(sorted(mech_classes.items())),
        "contact_sheet": str(sheet_path),
        "pbr_audit_status": audit["status"],
        "pbr_audit_summary": audit["summary"],
        "records": records,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Upgrade Airship custom items + Mining Mech textures (read-only source).")
    parser.add_argument("--source-rp", type=Path, default=DEFAULT_SOURCE_RP)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)
    manifest = run_upgrade(args.source_rp, args.out_dir)
    print(json.dumps({
        "schema": manifest["schema"],
        "items_upgraded": manifest["items_upgraded"],
        "block_icons_upgraded": manifest["block_icons_upgraded"],
        "mining_mech_size_before": manifest["mining_mech_size_before"],
        "mining_mech_size_after": manifest["mining_mech_size_after"],
        "mining_mech_uv_rect_classes": manifest["mining_mech_uv_rect_classes"],
        "contact_sheet": manifest["contact_sheet"],
        "pbr_audit_status": manifest["pbr_audit_status"],
        "pbr_audit_summary": manifest["pbr_audit_summary"],
    }, indent=2))
    return 0 if manifest["pbr_audit_summary"]["fail_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
