"""Bedrock 1.21.30+ PBR (*.texture_set.json, *_mers.png) and binary-alpha texture validation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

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
