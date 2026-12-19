#!/usr/bin/env python3
"""Standalone deterministic PBR / MERS / Texture-Set Pre-Flight Auditor (alpha).

Pure Python (standard library only — includes a minimal PNG IHDR/IDAT decoder).
Scans a Bedrock resource-pack root (or project root containing `RP/`) and emits a
deterministic JSON report (`pbr_audit_alpha/v1`) suitable for rung-0 gating.

Checks:
  a) `*.texture_set.json`: valid schema, required `color` ref, file existence on
     disk, `format_version` vs 4-channel `metalness_emissive_roughness_subsurface`,
     conflicting MERS/MER keys, dual `normal` + `heightmap` conflict.
  b) Dimensions & mode: power-of-two checks and dimension parity across albedo,
     `*_mers.png` / `*_mer.png`, `*_normal.png`, and `*_heightmap.png`, plus RGBA
     mode enforcement on 4-channel MERS maps.
  c) MERS pixel sanity (aligned with `bedrock_forge_2.pbr_painter` matte law:
     `MATTE_ROUGH_FLOOR = 168`, `MATTE_METAL_CAP = 112`): pure-zero maps, pure-zero
     roughness, clipped/blown-out R/G/B channels, and matte-law violations.
  d) Atlas / block texture refs: `textures/terrain_texture.json`,
     `textures/item_texture.json`, and `blocks.json` texture paths/keys on disk.

Exit codes:
  0 = CLEAN
  1 = WARN
  2 = FAIL
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCHEMA_VERSION = "pbr_audit_alpha/v1"

# Matches src/bedrock_forge_2/pbr_painter.py matte conventions.
MATTE_ROUGH_FLOOR = 168
MATTE_METAL_CAP = 112

PBR_KEYS = (
    "color",
    "metalness_emissive_roughness_subsurface",
    "metalness_emissive_roughness",
    "normal",
    "heightmap",
)
MERS_KEY = "metalness_emissive_roughness_subsurface"
MER_KEY = "metalness_emissive_roughness"
PBR_SUFFIXES = ("_mers.png", "_mer.png", "_normal.png", "_heightmap.png")

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_COLOR_TYPE_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_COLOR_TYPE_MODE = {0: "L", 2: "RGB", 3: "P", 4: "LA", 6: "RGBA"}
_FACE_KEYS = ("up", "down", "north", "south", "east", "west", "side")


# ---------------------------------------------------------------------------
# Pure-stdlib PNG reader (IHDR + non-interlaced 8/16-bit IDAT scanlines)
# ---------------------------------------------------------------------------

class PngInfo:
    __slots__ = ("width", "height", "bit_depth", "color_type", "interlace", "mode", "pixels")

    def __init__(
        self,
        width: int,
        height: int,
        bit_depth: int,
        color_type: int,
        interlace: int,
        pixels: Optional[List[Tuple[int, int, int, int]]],
    ) -> None:
        self.width = width
        self.height = height
        self.bit_depth = bit_depth
        self.color_type = color_type
        self.interlace = interlace
        self.mode = _COLOR_TYPE_MODE.get(color_type, f"CT{color_type}")
        self.pixels = pixels


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png(path: Path, *, load_pixels: bool = False) -> PngInfo:
    data = path.read_bytes()
    if len(data) < 33 or data[:8] != _PNG_SIG:
        raise ValueError(f"{path.name}: not a valid PNG file")

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    saw_ihdr = False
    idat_parts: List[bytes] = []

    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > len(data):
            raise ValueError(f"{path.name}: truncated PNG chunk {ctype!r}")
        chunk = data[chunk_start:chunk_end]
        pos = chunk_end + 4

        if ctype == b"IHDR":
            if length != 13:
                raise ValueError(f"{path.name}: invalid IHDR length {length}")
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", chunk)
            if comp != 0 or flt != 0:
                raise ValueError(f"{path.name}: unsupported PNG compression/filter method")
            saw_ihdr = True
        elif ctype == b"IDAT" and load_pixels:
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break

    if not saw_ihdr:
        raise ValueError(f"{path.name}: missing IHDR chunk")

    pixels: Optional[List[Tuple[int, int, int, int]]] = None
    if load_pixels and interlace == 0 and bit_depth in (8, 16) and color_type in (0, 2, 4, 6):
        channels = _COLOR_TYPE_CHANNELS[color_type]
        sample_bytes = bit_depth // 8
        bpp = channels * sample_bytes
        stride = width * bpp
        raw = zlib.decompress(b"".join(idat_parts))
        expected = height * (1 + stride)
        if len(raw) < expected:
            raise ValueError(f"{path.name}: decompressed IDAT shorter than expected")

        prev = bytearray(stride)
        out: List[Tuple[int, int, int, int]] = []
        rpos = 0
        for _ in range(height):
            ftype = raw[rpos]
            rpos += 1
            curr = bytearray(raw[rpos:rpos + stride])
            rpos += stride

            if ftype == 0:
                pass
            elif ftype == 1:
                for i in range(bpp, stride):
                    curr[i] = (curr[i] + curr[i - bpp]) & 0xFF
            elif ftype == 2:
                for i in range(stride):
                    curr[i] = (curr[i] + prev[i]) & 0xFF
            elif ftype == 3:
                for i in range(stride):
                    a = curr[i - bpp] if i >= bpp else 0
                    curr[i] = (curr[i] + ((a + prev[i]) >> 1)) & 0xFF
            elif ftype == 4:
                for i in range(stride):
                    a = curr[i - bpp] if i >= bpp else 0
                    b = prev[i]
                    c = prev[i - bpp] if i >= bpp else 0
                    curr[i] = (curr[i] + _paeth(a, b, c)) & 0xFF
            else:
                raise ValueError(f"{path.name}: unsupported PNG filter type {ftype}")

            if color_type == 6:
                for x in range(0, stride, bpp):
                    out.append((curr[x], curr[x + sample_bytes], curr[x + 2 * sample_bytes], curr[x + 3 * sample_bytes]))
            elif color_type == 2:
                for x in range(0, stride, bpp):
                    out.append((curr[x], curr[x + sample_bytes], curr[x + 2 * sample_bytes], 255))
            elif color_type == 4:
                for x in range(0, stride, bpp):
                    g = curr[x]
                    out.append((g, g, g, curr[x + sample_bytes]))
            else:  # color_type == 0
                for x in range(0, stride, bpp):
                    g = curr[x]
                    out.append((g, g, g, 255))
            prev = curr
        pixels = out

    return PngInfo(width, height, bit_depth, color_type, interlace, pixels)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_pow2(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def _parse_version(raw: Any) -> Optional[Tuple[int, int, int]]:
    if not isinstance(raw, str):
        return None
    parts = raw.strip().split(".")
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:3]):
        return None
    nums = [int(p) for p in parts[:3]]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def _resolve_rp_root(path: Path) -> Path:
    if (path / "RP").is_dir():
        return path / "RP"
    return path


def _resolve_tex_ref(base_dir: Path, ref: str) -> Path:
    p = base_dir / ref
    if p.suffix.lower() != ".png":
        p = base_dir / f"{ref}.png"
    return p


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _finding(
    code: str,
    severity: str,
    source: str,
    location: str,
    message: str,
    *,
    details: Optional[Dict[str, Any]] = None,
    suggested_fix: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "code": code,
        "severity": severity,
        "source": source,
        "location": location,
        "message": message,
    }
    if details is not None:
        item["details"] = details
    if suggested_fix is not None:
        item["suggested_fix"] = suggested_fix
    return item


# ---------------------------------------------------------------------------
# MERS pixel audit
# ---------------------------------------------------------------------------

def _audit_mers_pixels(
    mers: PngInfo,
    albedo: Optional[PngInfo],
    loc: str,
    *,
    check_matte: bool,
    findings: List[Dict[str, Any]],
) -> None:
    if mers.pixels is None:
        return

    al_pixels = (
        albedo.pixels
        if albedo is not None and albedo.pixels is not None and (albedo.width, albedo.height) == (mers.width, mers.height)
        else None
    )

    total = 0
    all_zero = True
    r_min = g_min = b_min = 255
    r_max = g_max = b_max = 0
    glossy = 0
    over_metal = 0

    for i, (r, g, b, a) in enumerate(mers.pixels):
        if al_pixels is not None and al_pixels[i][3] < 250:
            continue
        total += 1
        if r != 0 or g != 0 or b != 0 or a != 0:
            all_zero = False
        if r < r_min:
            r_min = r
        if r > r_max:
            r_max = r
        if g < g_min:
            g_min = g
        if g > g_max:
            g_max = g
        if b < b_min:
            b_min = b
        if b > b_max:
            b_max = b
        if b < MATTE_ROUGH_FLOOR:
            glossy += 1
        if r > MATTE_METAL_CAP:
            over_metal += 1

    if total == 0:
        return

    if all_zero:
        findings.append(
            _finding(
                "MERS_PURE_ZERO_IMAGE",
                "FAIL",
                "mers",
                loc,
                f"MERS map '{loc}' is pure zero (0,0,0,0) across all {total} opaque pixels.",
                details={"pixels": total},
            )
        )
        return

    if b_max == 0:
        findings.append(
            _finding(
                "MERS_ZERO_ROUGHNESS",
                "FAIL",
                "mers",
                loc,
                f"MERS roughness channel (B) is pure zero across all {total} opaque pixels (mirror artifact).",
                details={"pixels": total, "b_min": b_min, "b_max": b_max},
            )
        )

    clipped: List[str] = []
    if r_min == 255:
        clipped.append("R(metalness=255)")
    if g_min == 255:
        clipped.append("G(emissive=255)")
    if b_min == 255:
        clipped.append("B(roughness=255)")
    if clipped:
        findings.append(
            _finding(
                "MERS_CLIPPED_CHANNEL",
                "WARN",
                "mers",
                loc,
                f"MERS map has saturated/clipped channel(s) across all {total} opaque pixels: {', '.join(clipped)}.",
                details={
                    "pixels": total,
                    "clipped_channels": clipped,
                    "ranges": {"r": [r_min, r_max], "g": [g_min, g_max], "b": [b_min, b_max]},
                },
            )
        )

    if check_matte and (glossy > 0 or over_metal > 0):
        findings.append(
            _finding(
                "MERS_MATTE_VIOLATION",
                "WARN",
                "mers",
                loc,
                (
                    f"MERS map violates matte law (roughness >= {MATTE_ROUGH_FLOOR}, metalness <= {MATTE_METAL_CAP}): "
                    f"{glossy} glossy pixel(s), {over_metal} over-metal pixel(s) out of {total}."
                ),
                details={
                    "pixels": total,
                    "glossy_pixels": glossy,
                    "over_metal_pixels": over_metal,
                    "matte_rough_floor": MATTE_ROUGH_FLOOR,
                    "matte_metal_cap": MATTE_METAL_CAP,
                },
                suggested_fix={"op": "matte_mers_pass", "rough_floor": MATTE_ROUGH_FLOOR, "metal_cap": MATTE_METAL_CAP},
            )
        )


# ---------------------------------------------------------------------------
# Texture-set auditing
# ---------------------------------------------------------------------------

def _audit_texture_sets(
    rp_root: Path,
    *,
    check_matte: bool,
    check_pow2: bool,
    findings: List[Dict[str, Any]],
) -> Tuple[int, int, Set[Path]]:
    tex_dir = rp_root / "textures"
    if not tex_dir.is_dir():
        return 0, 0, set()

    sets_scanned = 0
    mers_scanned = 0
    seen_mers: Set[Path] = set()

    for ts_path in sorted(tex_dir.rglob("*.texture_set.json")):
        sets_scanned += 1
        rel = _rel(rp_root, ts_path)
        try:
            data = json.loads(ts_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            findings.append(
                _finding("INVALID_TEXTURE_SET", "FAIL", "texture_set", rel, f"Invalid JSON: {exc}")
            )
            continue

        if not isinstance(data, dict):
            findings.append(
                _finding("INVALID_TEXTURE_SET", "FAIL", "texture_set", rel, "Top-level JSON must be an object.")
            )
            continue

        ts = data.get("minecraft:texture_set")
        if not isinstance(ts, dict):
            findings.append(
                _finding(
                    "INVALID_TEXTURE_SET",
                    "FAIL",
                    "texture_set",
                    rel,
                    "Missing 'minecraft:texture_set' object.",
                )
            )
            continue

        # format_version check for 4-channel MERS
        fmt = _parse_version(data.get("format_version"))
        if MERS_KEY in ts and (fmt is None or fmt < (1, 21, 30)):
            findings.append(
                _finding(
                    "TEXTURE_SET_VERSION_MISMATCH",
                    "FAIL",
                    "texture_set",
                    rel,
                    f"'{MERS_KEY}' requires format_version >= 1.21.30, got {data.get('format_version')!r}.",
                    details={"format_version": data.get("format_version")},
                )
            )

        # Dual relief conflict (SOP: never wire both normal and heightmap)
        if ts.get("normal") and ts.get("heightmap"):
            findings.append(
                _finding(
                    "PBR_DUAL_NORMAL_HEIGHT_CONFLICT",
                    "FAIL",
                    "texture_set",
                    rel,
                    "Declares both 'normal' and 'heightmap'; Bedrock rejects dual relief layers.",
                    details={"normal": ts.get("normal"), "heightmap": ts.get("heightmap")},
                    suggested_fix={"op": "keep_single_relief_layer", "preferred": "normal"},
                )
            )

        # Conflicting 4-channel vs 3-channel MERS keys
        if MERS_KEY in ts and MER_KEY in ts:
            findings.append(
                _finding(
                    "CONFLICTING_MERS_KEYS",
                    "FAIL",
                    "texture_set",
                    rel,
                    f"Cannot declare both '{MERS_KEY}' and '{MER_KEY}' in the same texture_set.",
                )
            )

        # Required color reference
        color_ref = ts.get("color")
        if color_ref is None or (isinstance(color_ref, str) and not color_ref.strip()):
            findings.append(
                _finding(
                    "MISSING_COLOR_REF",
                    "FAIL",
                    "texture_set",
                    rel,
                    "Texture set is missing required 'color' reference.",
                )
            )

        dims: Dict[str, Tuple[int, int]] = {}
        decoded_by_key: Dict[str, PngInfo] = {}
        path_by_key: Dict[str, Path] = {}

        for key in PBR_KEYS:
            ref = ts.get(key)
            if ref is None:
                continue
            if isinstance(ref, list):
                if key in (MERS_KEY, MER_KEY):
                    findings.append(
                        _finding(
                            "UNIFORM_INLINE_MERS",
                            "WARN",
                            "texture_set",
                            f"{rel}.{key}",
                            f"Uniform inline array used for '{key}' instead of a painted map.",
                            details={"value": ref},
                        )
                    )
                continue
            if not isinstance(ref, str) or not ref.strip():
                findings.append(
                    _finding(
                        "INVALID_TEXTURE_REF",
                        "FAIL",
                        "texture_set",
                        f"{rel}.{key}",
                        f"Reference '{key}' must be a non-empty string.",
                        details={"value": ref},
                    )
                )
                continue

            png_path = _resolve_tex_ref(ts_path.parent, ref)
            if not png_path.is_file():
                hint = (
                    " (never override vanilla .texture_set.json without a shipped color PNG)"
                    if key == "color"
                    else ""
                )
                findings.append(
                    _finding(
                        "MISSING_TEXTURE_FILE",
                        "FAIL",
                        "texture_set",
                        f"{rel}.{key}",
                        f"Missing '{key}' PNG '{_rel(rp_root, png_path)}'{hint}.",
                        details={"key": key, "ref": ref, "resolved": _rel(rp_root, png_path)},
                    )
                )
                continue

            try:
                info = _decode_png(png_path, load_pixels=(key in ("color", MERS_KEY, MER_KEY)))
            except (OSError, ValueError, zlib.error) as exc:
                findings.append(
                    _finding(
                        "CORRUPT_PNG",
                        "FAIL",
                        "png",
                        _rel(rp_root, png_path),
                        f"Failed to parse PNG: {exc}",
                    )
                )
                continue

            decoded_by_key[key] = info
            path_by_key[key] = png_path
            dims[key] = (info.width, info.height)

            if check_pow2 and (not _is_pow2(info.width) or not _is_pow2(info.height)):
                findings.append(
                    _finding(
                        "NON_POW2_TEXTURE",
                        "WARN",
                        "png",
                        _rel(rp_root, png_path),
                        f"Texture '{png_path.name}' has non-power-of-two dimensions {info.width}x{info.height}.",
                        details={"key": key, "width": info.width, "height": info.height},
                    )
                )

            if key == MERS_KEY and info.color_type != 6:
                findings.append(
                    _finding(
                        "MERS_WRONG_MODE",
                        "FAIL",
                        "mers",
                        _rel(rp_root, png_path),
                        f"4-channel MERS map '{png_path.name}' must be RGBA, got {info.mode}.",
                        details={"mode": info.mode},
                    )
                )

        # Also check sibling unreferenced _normal / _heightmap / _mers maps for dim mismatch
        color_info = decoded_by_key.get("color")
        if color_info is not None and "color" in path_by_key:
            stem = path_by_key["color"].stem
            for suffix, map_key in (
                ("_mers.png", "sibling_mers"),
                ("_normal.png", "sibling_normal"),
                ("_heightmap.png", "sibling_heightmap"),
            ):
                sib = path_by_key["color"].parent / f"{stem}{suffix}"
                if not sib.is_file() or sib.resolve() in {p.resolve() for p in path_by_key.values()}:
                    continue
                try:
                    sib_info = _decode_png(sib, load_pixels=False)
                except (OSError, ValueError, zlib.error):
                    continue
                dims[map_key] = (sib_info.width, sib_info.height)

        if len(set(dims.values())) > 1:
            findings.append(
                _finding(
                    "TEXTURE_DIMENSION_MISMATCH",
                    "FAIL",
                    "texture_set",
                    rel,
                    f"Mismatched dimensions across texture set maps: {dims}.",
                    details={"dimensions": {k: list(v) for k, v in sorted(dims.items())}},
                )
            )

        for mkey in (MERS_KEY, MER_KEY):
            if mkey in decoded_by_key:
                mers_scanned += 1
                seen_mers.add(path_by_key[mkey].resolve())
                _audit_mers_pixels(
                    decoded_by_key[mkey],
                    color_info,
                    _rel(rp_root, path_by_key[mkey]),
                    check_matte=check_matte,
                    findings=findings,
                )

    return sets_scanned, mers_scanned, seen_mers


def _audit_orphan_mers_files(
    rp_root: Path,
    seen_mers: Set[Path],
    *,
    check_matte: bool,
    check_pow2: bool,
    findings: List[Dict[str, Any]],
) -> int:
    tex_dir = rp_root / "textures"
    if not tex_dir.is_dir():
        return 0
    extra = 0
    for path in sorted(tex_dir.rglob("*_mers.png")):
        if path.resolve() in seen_mers:
            continue
        extra += 1
        rel = _rel(rp_root, path)
        try:
            info = _decode_png(path, load_pixels=True)
        except (OSError, ValueError, zlib.error) as exc:
            findings.append(_finding("CORRUPT_PNG", "FAIL", "png", rel, f"Failed to parse PNG: {exc}"))
            continue
        if check_pow2 and (not _is_pow2(info.width) or not _is_pow2(info.height)):
            findings.append(
                _finding(
                    "NON_POW2_TEXTURE",
                    "WARN",
                    "png",
                    rel,
                    f"MERS map '{path.name}' has non-power-of-two dimensions {info.width}x{info.height}.",
                    details={"width": info.width, "height": info.height},
                )
            )
        if info.color_type != 6:
            findings.append(
                _finding(
                    "MERS_WRONG_MODE",
                    "FAIL",
                    "mers",
                    rel,
                    f"4-channel MERS map '{path.name}' must be RGBA, got {info.mode}.",
                    details={"mode": info.mode},
                )
            )
        # Try finding sibling albedo for translucent skipping + dim check.
        al_path = path.parent / (path.name[: -len("_mers.png")] + ".png")
        al_info: Optional[PngInfo] = None
        if al_path.is_file():
            try:
                al_info = _decode_png(al_path, load_pixels=True)
                if (al_info.width, al_info.height) != (info.width, info.height):
                    findings.append(
                        _finding(
                            "TEXTURE_DIMENSION_MISMATCH",
                            "FAIL",
                            "mers",
                            rel,
                            f"MERS map {info.width}x{info.height} does not match albedo '{al_path.name}' {al_info.width}x{al_info.height}.",
                            details={"mers": [info.width, info.height], "albedo": [al_info.width, al_info.height]},
                        )
                    )
            except (OSError, ValueError, zlib.error):
                al_info = None
        _audit_mers_pixels(info, al_info, rel, check_matte=check_matte, findings=findings)
    return extra


# ---------------------------------------------------------------------------
# Atlas & blocks.json auditing
# ---------------------------------------------------------------------------

def _extract_atlas_paths(entry: Any) -> List[str]:
    if isinstance(entry, str):
        return [entry]
    if isinstance(entry, dict):
        p = entry.get("path")
        return [p] if isinstance(p, str) else []
    if isinstance(entry, list):
        out: List[str] = []
        for item in entry:
            out.extend(_extract_atlas_paths(item))
        return out
    return []


def _atlas_path_exists(rp_root: Path, tex_ref: str) -> bool:
    clean = tex_ref.replace("\\", "/").strip()
    if not clean:
        return False
    base = rp_root / clean
    if base.suffix.lower() in (".png", ".tga"):
        return base.is_file()
    return (
        base.with_suffix(".png").is_file()
        or base.with_suffix(".tga").is_file()
        or Path(f"{base}.texture_set.json").is_file()
    )


def _audit_atlas_file(
    rp_root: Path,
    atlas_rel: str,
    findings: List[Dict[str, Any]],
) -> Tuple[int, Optional[Set[str]]]:
    atlas_path = rp_root / atlas_rel
    if not atlas_path.is_file():
        return 0, None

    try:
        data = json.loads(atlas_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        findings.append(_finding("INVALID_ATLAS_JSON", "FAIL", "atlas", atlas_rel, f"Invalid JSON: {exc}"))
        return 0, set()

    td = data.get("texture_data") if isinstance(data, dict) else None
    if not isinstance(td, dict):
        findings.append(
            _finding("INVALID_ATLAS_JSON", "FAIL", "atlas", atlas_rel, "Missing 'texture_data' object.")
        )
        return 0, set()

    refs_checked = 0
    keys: Set[str] = set()
    for key in sorted(td):
        keys.add(key)
        entry = td[key]
        tex_field = entry.get("textures") if isinstance(entry, dict) else None
        for tref in _extract_atlas_paths(tex_field):
            refs_checked += 1
            if not _atlas_path_exists(rp_root, tref):
                findings.append(
                    _finding(
                        "MISSING_ATLAS_TEXTURE",
                        "FAIL",
                        "atlas",
                        f"{atlas_rel}:{key}",
                        f"Atlas key '{key}' references missing texture '{tref}'.",
                        details={"atlas": atlas_rel, "key": key, "texture_path": tref},
                    )
                )
    return refs_checked, keys


def _audit_blocks_json(
    rp_root: Path,
    terrain_keys: Optional[Set[str]],
    findings: List[Dict[str, Any]],
) -> int:
    blocks_path = rp_root / "blocks.json"
    if not blocks_path.is_file():
        return 0

    try:
        data = json.loads(blocks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        findings.append(_finding("INVALID_BLOCKS_JSON", "FAIL", "blocks", "blocks.json", f"Invalid JSON: {exc}"))
        return 0

    if not isinstance(data, dict):
        findings.append(_finding("INVALID_BLOCKS_JSON", "FAIL", "blocks", "blocks.json", "Top-level JSON must be an object."))
        return 0

    if terrain_keys is None:
        return 0

    checked = 0
    for block_id in sorted(data):
        if block_id == "format_version":
            continue
        entry = data[block_id]
        if not isinstance(entry, dict):
            continue
        tex = entry.get("textures")
        keys_to_check: List[Tuple[str, str]] = []
        if isinstance(tex, str):
            keys_to_check.append(("all", tex))
        elif isinstance(tex, dict):
            for face in _FACE_KEYS:
                val = tex.get(face)
                if isinstance(val, str):
                    keys_to_check.append((face, val))
        for face, tkey in keys_to_check:
            checked += 1
            if tkey not in terrain_keys:
                findings.append(
                    _finding(
                        "MISSING_BLOCK_TEXTURE_KEY",
                        "FAIL",
                        "blocks",
                        f"blocks.json:{block_id}.{face}",
                        f"Block '{block_id}' ({face}) references undefined terrain_texture key '{tkey}'.",
                        details={"block_id": block_id, "face": face, "texture_key": tkey},
                    )
                )
    return checked


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def audit_pack_pbr(
    root: Path,
    *,
    check_matte: bool = True,
    check_pow2: bool = True,
) -> Dict[str, Any]:
    """Audit PBR texture sets, MERS maps, atlases, and blocks.json under a pack or RP root."""
    rp_root = _resolve_rp_root(root)
    if not rp_root.is_dir():
        raise FileNotFoundError(f"Resource pack directory not found: {rp_root}")

    findings: List[Dict[str, Any]] = []
    sets_scanned, mers_scanned, seen_mers = _audit_texture_sets(
        rp_root, check_matte=check_matte, check_pow2=check_pow2, findings=findings
    )
    mers_scanned += _audit_orphan_mers_files(
        rp_root, seen_mers, check_matte=check_matte, check_pow2=check_pow2, findings=findings
    )

    terrain_refs, terrain_keys = _audit_atlas_file(rp_root, "textures/terrain_texture.json", findings)
    item_refs, _ = _audit_atlas_file(rp_root, "textures/item_texture.json", findings)
    blocks_checked = _audit_blocks_json(rp_root, terrain_keys, findings)

    sev_rank = {"FAIL": 0, "WARN": 1}
    findings.sort(key=lambda f: (sev_rank.get(f["severity"], 9), f["code"], f["location"]))

    fail_count = sum(1 for f in findings if f["severity"] == "FAIL")
    warn_count = sum(1 for f in findings if f["severity"] == "WARN")
    by_code: Dict[str, int] = {}
    for f in findings:
        by_code[f["code"]] = by_code.get(f["code"], 0) + 1

    if fail_count > 0:
        status = "FAIL"
    elif warn_count > 0:
        status = "WARN"
    else:
        status = "CLEAN"

    return {
        "schema": SCHEMA_VERSION,
        "status": status,
        "root": str(rp_root),
        "parameters": {
            "check_matte": bool(check_matte),
            "check_pow2": bool(check_pow2),
            "matte_rough_floor": MATTE_ROUGH_FLOOR,
            "matte_metal_cap": MATTE_METAL_CAP,
        },
        "summary": {
            "total_findings": len(findings),
            "fail_count": fail_count,
            "warn_count": warn_count,
            "by_code": dict(sorted(by_code.items())),
            "primary_code": findings[0]["code"] if findings else "CLEAN",
            "texture_sets_scanned": sets_scanned,
            "mers_maps_scanned": mers_scanned,
            "atlas_refs_checked": terrain_refs + item_refs,
            "block_texture_keys_checked": blocks_checked,
        },
        "findings": findings,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic Bedrock PBR / MERS / texture-set pre-flight auditor (alpha)."
    )
    parser.add_argument("pack_root", type=Path, help="Path to resource pack root or project root containing RP/.")
    parser.add_argument("--skip-matte-check", action="store_true", help="Disable matte-law roughness/metalness checks.")
    parser.add_argument("--skip-pow2-check", action="store_true", help="Disable power-of-two dimension warnings.")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report.")
    args = parser.parse_args(argv)

    try:
        report = audit_pack_pbr(
            args.pack_root,
            check_matte=not args.skip_matte_check,
            check_pow2=not args.skip_pow2_check,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err = {"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}
        sys.stderr.write(json.dumps(err, indent=2) + "\n")
        return 3

    payload = json.dumps(report, indent=2) + "\n"
    if args.output is not None:
        args.output.write_text(payload, encoding="utf-8")
    else:
        sys.stdout.write(payload)

    if report["status"] == "CLEAN":
        return 0
    if report["status"] == "WARN":
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
