"""Matte MERS pass: rewrite every glossy `<name>_mers.png` of a resource pack from its own albedo.

Usage (PYTHONPATH=src):  python scripts/matte_mers_pass.py <textures_dir> [--exclude SUBSTR ...] [--check]

Only a texture whose current MERS fails the matte law (roughness >= MATTE_ROUGH_FLOOR, metalness <= MATTE_METAL_CAP on opaque pixels)
is rewritten, so already-matte art is never touched. Names containing any --exclude substring are skipped. --check writes nothing
and exits 1 when a glossy texture is left (idempotence guard). A texture without an albedo PNG is reported and skipped.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image

from bedrock_forge_2 import pbr_painter as pp


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("textures_dir")
    ap.add_argument("--exclude", nargs="*", default=[], help="skip names containing any of these substrings")
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 if any non-excluded MERS is still glossy")
    a = ap.parse_args()
    root = Path(a.textures_dir)
    glossy, fixed, skipped = [], [], []
    for mers_path in sorted(root.glob("*_mers.png")):
        name = mers_path.name[: -len("_mers.png")]
        if any(x in name for x in a.exclude):
            skipped.append(f"{name} (excluded)")
            continue
        albedo_path = root / f"{name}.png"
        if not albedo_path.exists():
            skipped.append(f"{name} (no albedo)")
            continue
        with Image.open(albedo_path) as al, Image.open(mers_path) as base:
            albedo, mers = al.convert("RGBA"), base.convert("RGBA")
        if pp.audit_matte(mers, albedo)["ok"]:
            continue
        glossy.append(name)
        if a.check:
            continue
        new = pp.matte_mers_from_albedo(albedo, mers)
        assert pp.audit_matte(new, albedo)["ok"], name
        new.save(mers_path, optimize=True)
        fixed.append(name)
    for s in skipped:
        print("skipped", s)
    if a.check:
        print("matte_mers_pass --check: " + ("up to date" if not glossy else "glossy: " + ", ".join(glossy)))
        return 1 if glossy else 0
    print(f"matte_mers_pass: rewrote {len(fixed)} MERS: " + ", ".join(fixed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
