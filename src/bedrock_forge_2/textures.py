"""Bedrock 1.21.30+ PBR (*.texture_set.json, *_mers.png) and binary-alpha texture validation."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from PIL import Image

PBR_KEYS = (
    "color",
    "metalness_emissive_roughness_subsurface",
    "metalness_emissive_roughness",
    "normal",
    "heightmap",
)
PBR_SUFFIXES = ("_mers.png", "_mer.png", "_normal.png", "_heightmap.png")


def _resolve_png(base_dir: Path, ref: str) -> Path:
    p = base_dir / ref
    if p.suffix.lower() != ".png":
        p = base_dir / f"{ref}.png"
    return p


def texture_fingerprint(root: Path) -> str:
    tex_dir = Path(root) / "RP" / "textures"
    if not tex_dir.is_dir():
        return ""
    h = hashlib.sha256()
    for p in sorted(tex_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".png", ".json"):
            h.update(p.relative_to(root).as_posix().encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def validate_pack_textures(root: Path) -> List[str]:
    tex_dir = Path(root) / "RP" / "textures"
    if not tex_dir.is_dir():
        return []

    errors: List[str] = []
    translucent_paths: Set[Path] = set()

    for ts_path in sorted(tex_dir.rglob("*.texture_set.json")):
        rel = ts_path.relative_to(root).as_posix()
        try:
            data = json.loads(ts_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            errors.append(f"{rel}: invalid JSON ({e})")
            continue

        ts = data.get("minecraft:texture_set")
        if not isinstance(ts, dict):
            errors.append(f"{rel}: missing 'minecraft:texture_set' object")
            continue

        is_translucent = ts.get("translucent") is True or ts.get("blend_mode") == "translucent"
        if not isinstance(ts.get("color"), str) or not ts["color"]:
            errors.append(f"{rel}: 'color' texture reference is required")

        dims: Dict[str, Tuple[int, int]] = {}
        for key in PBR_KEYS:
            ref = ts.get(key)
            if ref is None:
                continue
            if not isinstance(ref, str) or not ref:
                errors.append(f"{rel}: '{key}' must be a non-empty string")
                continue
            png_path = _resolve_png(ts_path.parent, ref)
            if not png_path.is_file():
                hint = " (NEVER override vanilla .texture_set.json files without a shipped color texture)" if key == "color" else ""
                errors.append(f"{rel}: missing '{key}' texture {png_path.relative_to(root).as_posix()}{hint}")
                continue
            if key == "color" and is_translucent:
                translucent_paths.add(png_path.resolve())
            with Image.open(png_path) as img:
                dims[key] = img.size
                if key == "metalness_emissive_roughness_subsurface" and img.mode != "RGBA":
                    errors.append(
                        f"{rel}: '{key}' ({png_path.name}) must be 4-channel RGBA (MERS), got {img.mode}"
                    )

        if len(set(dims.values())) > 1:
            errors.append(f"{rel}: mismatched texture dimensions {dims}")

    for png_path in sorted(tex_dir.rglob("*.png")):
        name_lower = png_path.name.lower()
        if name_lower.endswith(PBR_SUFFIXES):
            continue
        if "translucent" in name_lower or png_path.resolve() in translucent_paths:
            continue
        with Image.open(png_path) as img:
            if img.mode == "RGBA":
                alpha = img.getchannel("A")
                if any(0 < a < 255 for a in alpha.getdata()):
                    rel = png_path.relative_to(root).as_posix()
                    errors.append(
                        f"{rel}: semi-transparent alpha (1..254) violates Bedrock 1.21.30+ binary-alpha cutout rule"
                    )

    return errors


# Pure checks ported from Forge 1 (visual_gate.py), rewritten on Pillow only (no numpy). Standalone: not wired into
# validate_pack_textures or any gate.
def check_mers_zero_under_transparent(diffuse_img: Image.Image, mers_img: Image.Image) -> Tuple[bool, List[str]]:
    """The MERS map must be exactly [0, 0, 0, 0] wherever the diffuse alpha == 0."""
    d, m = diffuse_img.convert("RGBA"), mers_img.convert("RGBA")
    if d.size != m.size:
        return False, [f"Diffuse dimensions {d.size} do not match MERS dimensions {m.size}."]
    bad = sum(1 for dp, mp in zip(d.getdata(), m.getdata()) if dp[3] == 0 and mp != (0, 0, 0, 0))
    if bad:
        return False, [f"Detected {bad} non-zero MERS pixels under transparent (alpha == 0) diffuse pixels."]
    return True, []


# Soft translucent vapor / smoke sprite thresholds.
VAPOR_MIN_LUMA = 235.0       # alpha-weighted Rec.709 luma: near-white, so a particle tint (which only multiplies) can reach white
VAPOR_SOOT_LUMA = 200.0      # no half-opaque pixel may be darker than this
VAPOR_BORDER_ALPHA_MAX = 8   # the outermost pixel ring is transparent; a visible edge there is a hard bounding-box clip
VAPOR_FALLOFF_SLACK = 12.0   # mean alpha may rise by at most this from one radial ring to the next one out
VAPOR_MIN_CORE_DROP = 100.0  # centre ring at least this much more opaque than the outer ring
VAPOR_MAX_STEP = 0.65        # largest neighbour alpha jump as a share of the peak alpha
VAPOR_MIN_COVERAGE = 0.25    # at least this share of the tile is visible


def particle_tile_image(img: Image.Image, tile: Optional[Sequence[int]] = None) -> Image.Image:
    """The RGBA sprite to judge: the whole image, or the `tile` = [x, y, w, h] cell of a particle atlas."""
    rgba = img.convert("RGBA")
    if tile is None:
        return rgba
    x, y, w, h = (int(v) for v in tile)
    if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > rgba.width or y + h > rgba.height:
        raise ValueError(f"particle_tile {list(tile)} leaves the {rgba.width} x {rgba.height} image")
    return rgba.crop((x, y, x + w, y + h))


def check_particle_vapor(img: Image.Image) -> Tuple[bool, List[str], Dict[str, float]]:
    """Deterministic checks for a soft translucent vapor sprite: radial alpha falloff (centre opaque, rim transparent, never rising
    outward, no hard step), near-white tintable luminance (>= 235), no clipping at the bounding box."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    px = list(rgba.getdata())
    a = [[px[y * w + x][3] for x in range(w)] for y in range(h)]
    luma = [[0.2126 * px[y * w + x][0] + 0.7152 * px[y * w + x][1] + 0.0722 * px[y * w + x][2] for x in range(w)] for y in range(h)]
    flat_a = [v for row in a for v in row]
    errs: List[str] = []
    vis = sum(1 for v in flat_a if v > 0) / float(len(flat_a))
    metrics: Dict[str, float] = {"coverage": round(vis, 3)}
    if vis < VAPOR_MIN_COVERAGE:
        errs.append(f"VAPOR_EMPTY: only {vis:.0%} of the sprite is visible (needs >= {VAPOR_MIN_COVERAGE:.0%})")
        return False, errs, metrics
    tot = sum(v for v in flat_a if v > 0)
    mean_luma = sum(luma[y][x] * a[y][x] for y in range(h) for x in range(w) if a[y][x] > 0) / tot
    metrics["mean_luma"] = round(mean_luma, 1)
    if mean_luma < VAPOR_MIN_LUMA:
        errs.append(f"VAPOR_NOT_NEAR_WHITE: alpha-weighted luminance {mean_luma:.1f} < {VAPOR_MIN_LUMA:.0f}; a tint can only darken, so it can never reach clean white")
    solid = [luma[y][x] for y in range(h) for x in range(w) if a[y][x] >= 128]
    if solid and min(solid) < VAPOR_SOOT_LUMA:
        errs.append(f"VAPOR_SOOT: a half-opaque pixel has luminance {min(solid):.0f} < {VAPOR_SOOT_LUMA:.0f} (grey or black speck in the cloud)")
    border = a[0] + a[-1] + [row[0] for row in a] + [row[-1] for row in a]
    metrics["border_alpha_max"] = float(max(border))
    if max(border) > VAPOR_BORDER_ALPHA_MAX:
        errs.append(f"VAPOR_CLIPPED: the sprite's outer pixel ring reaches alpha {max(border):.0f} > {VAPOR_BORDER_ALPHA_MAX}: a hard bounding-box clip instead of a fade")
    cx, cy, half = (w - 1) / 2.0, (h - 1) / 2.0, min(w, h) / 2.0
    edges = [0.0, 0.3, 0.55, 0.8, 1.0]
    bins: List[List[int]] = [[] for _ in range(4)]
    for y in range(h):
        for x in range(w):
            r = math.hypot(x - cx, y - cy) / half
            for i in range(4):
                if edges[i] <= r < edges[i + 1]:
                    bins[i].append(a[y][x])
                    break
    ring = [sum(b) / len(b) if b else 0.0 for b in bins]
    metrics["ring_alpha"] = [round(v, 1) for v in ring]
    for i in range(1, len(ring)):
        if ring[i] > ring[i - 1] + VAPOR_FALLOFF_SLACK:
            errs.append(f"VAPOR_NO_FALLOFF: ring {i} (alpha {ring[i]:.0f}) is more opaque than the ring inside it ({ring[i - 1]:.0f}): alpha must fall off radially")
            break
    jumps = [abs(a[y + 1][x] - a[y][x]) for y in range(h - 1) for x in range(w)] + [abs(a[y][x + 1] - a[y][x]) for y in range(h) for x in range(w - 1)]
    step = (max(jumps) if jumps else 0) / max(float(max(flat_a)), 1.0)
    metrics["max_alpha_step"] = round(step, 3)
    if step > VAPOR_MAX_STEP:
        errs.append(f"VAPOR_HARD_EDGE: neighbouring pixels jump {step:.0%} of the peak alpha (> {VAPOR_MAX_STEP:.0%}): a hard-edged shape, not a soft fade")
    if ring[0] - ring[-1] < VAPOR_MIN_CORE_DROP:
        errs.append(f"VAPOR_FLAT: centre alpha {ring[0]:.0f} vs rim {ring[-1]:.0f}: less than {VAPOR_MIN_CORE_DROP:.0f} apart, a flat disc or square, not a soft puff")
    return not errs, errs, metrics
