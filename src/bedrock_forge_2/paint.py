"""In-house texture and PBR studio (clean-room, Pillow only): procedural shaded albedo + MERS for a compiled geo.

Every cube face gets material-specific structure (grain, weave, brushed streaks, blotches), directional light and a
1 px bevel; flat solid fills fail closed. Output follows Bedrock 1.21.30+: binary-alpha colour map, a 4-channel
`*_mers.png` (R metalness, G emissive, B roughness, A subsurface) and a texture_set.json. Transparent pixels carry
zero RGB and zero MERS. Contracts: classify, pattern, upgrade_surface, build_mers, pack_mers, texture_set, enforce_binary."""
from __future__ import annotations

import fnmatch
import hashlib
import io
import math
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image

MAX_SIDE = 2048
# material: (base rgb, pattern amplitude, metalness, roughness, emissive, subsurface)
MATERIALS: Dict[str, Tuple[Tuple[int, int, int], float, int, int, int, int]] = {
    "iron": ((148, 153, 163), 0.16, 205, 105, 0, 0),
    "brass": ((196, 154, 62), 0.16, 225, 85, 0, 0),
    "copper": ((184, 112, 62), 0.18, 215, 95, 0, 0),
    "wood": ((128, 88, 50), 0.22, 0, 205, 0, 0),
    "stone": ((120, 121, 126), 0.20, 0, 225, 0, 0),
    "cloth": ((156, 64, 70), 0.14, 0, 215, 0, 6),
    "skin": ((206, 160, 128), 0.08, 0, 175, 0, 48),
    "rope": ((160, 130, 82), 0.20, 0, 235, 0, 0),
    "glow": ((240, 214, 130), 0.10, 0, 120, 255, 0),
}
FACE_LIGHT = {"up": 1.14, "north": 1.0, "south": 0.92, "east": 0.86, "west": 0.95, "down": 0.68}


class PaintError(ValueError):
    pass


def classify(name: str, rgb_mean: Optional[Sequence[float]] = None) -> str:
    """Material from a bone name, falling back to the colour mean; deterministic and always a known material."""
    n = name.lower()
    for mat, keys in (("skin", ("head", "face", "skin", "hand")), ("cloth", ("sail", "cloth", "robe", "torso", "body",
                      "shirt", "leg", "arm", "banner")), ("wood", ("hull", "deck", "mast", "plank", "keel", "wood",
                      "cabin", "log")), ("stone", ("stone", "rock", "brick")), ("brass", ("brass", "gold", "trim")),
                      ("copper", ("copper", "pipe")), ("rope", ("rope", "rigging")), ("iron", ("iron", "steel",
                      "plate", "anchor", "cannon"))):
        if any(k in n for k in keys):
            return mat
    if rgb_mean is not None:
        r, g, b = (float(x) + 1e-6 for x in rgb_mean)
        if r > 1.25 * b and r > g:
            return "wood"
        return "iron" if abs(r - g) < 0.12 * max(r, g) and abs(g - b) < 0.12 * max(g, b) else "cloth"
    return "iron"


def _hash_rng(*parts: Any) -> random.Random:
    return random.Random(int(hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:12], 16))


def pattern(mat: str, h: int, w: int, rng: random.Random) -> List[List[float]]:
    """h x w grid of structure values in [-1, 1] with material-specific shape."""
    if mat not in MATERIALS:
        raise PaintError(f"unknown material {mat!r}; use {sorted(MATERIALS)}")
    if h <= 0 or w <= 0:
        raise PaintError("pattern size must be positive")
    blocks = [[rng.uniform(-1, 1) for _ in range((w + 1) // 2 + 1)] for _ in range((h + 1) // 2 + 1)]
    rows = [rng.uniform(-1, 1) for _ in range(h + 2)]
    cols = [rng.uniform(-1, 1) for _ in range(w + 2)]
    out: List[List[float]] = []
    for y in range(h):
        row = []
        for x in range(w):
            px = rng.uniform(-1, 1)
            blob = blocks[y // 2][x // 2]
            if mat == "wood":
                v = 0.6 * rows[y] + 0.25 * math.sin(x * 0.55 + rows[y] * 3) + 0.15 * px
            elif mat in ("iron", "brass", "copper"):
                v = 0.55 * cols[x] + 0.25 * blob + 0.2 * px
            elif mat == "cloth":
                v = (0.5 if (x + y) % 2 == 0 else -0.5) * 0.7 + 0.3 * blob
            elif mat == "stone":
                v = 0.7 * blob + 0.3 * px
            elif mat == "rope":
                v = (0.6 if (x + y // 2) % 3 == 0 else -0.4) + 0.2 * px
            elif mat == "glow":
                v = 0.5 * blob + 0.5 * px
            else:  # skin
                v = 0.5 * blob + 0.5 * px
            row.append(max(-1.0, min(1.0, v)))
        out.append(row)
    return out


def face_rects(u: int, v: int, sx: int, sy: int, sz: int) -> Dict[str, Tuple[int, int, int, int]]:
    """Bedrock box-UV layout for a cube at uv (u, v) with integer sizes: face -> (x, y, w, h)."""
    return {"up": (u + sz, v, sx, sz), "down": (u + sz + sx, v, sx, sz), "east": (u, v + sz, sz, sy),
            "north": (u + sz, v + sz, sx, sy), "west": (u + sz + sx, v + sz, sz, sy),
            "south": (u + 2 * sz + sx, v + sz, sx, sy)}


def _clamp(x: float) -> int:
    return 0 if x < 0 else 255 if x > 255 else int(round(x))


def paint_geo(model: Dict[str, Any], materials: Optional[Dict[str, str]] = None,
              colors: Optional[Dict[str, Sequence[int]]] = None, seed: int = 1, details: bool = True
              ) -> Tuple[Image.Image, Image.Image, Dict[str, Any]]:
    """(albedo RGBA, mers RGBA, report). materials/colors map bone names or globs ('arm_*') to a material / base rgb."""
    geo = model["minecraft:geometry"][0]
    desc = geo["description"]
    tw, th = int(desc["texture_width"]), int(desc["texture_height"])
    if not (1 <= tw <= MAX_SIDE and 1 <= th <= MAX_SIDE):
        raise PaintError(f"texture {tw}x{th} outside 1..{MAX_SIDE}")
    albedo = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    mers = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    ap, mp = albedo.load(), mers.load()
    faces_painted: List[Tuple[str, str, Tuple[int, int, int, int]]] = []
    used: Dict[str, str] = {}

    def lookup(table: Optional[Dict[str, Any]], bone: str) -> Any:
        if not table:
            return None
        # Check specific patterns before catch-all '*'
        ordered = sorted(table.items(), key=lambda kv: (kv[0] == "*", "*" in kv[0], -len(kv[0])))
        for pat, val in ordered:
            if fnmatch.fnmatchcase(bone, pat):
                return val
        return None
    for bone in geo["bones"]:
        bname = bone["name"]
        mat = lookup(materials, bname) or classify(bname)
        if mat not in MATERIALS:
            raise PaintError(f"bone {bname!r}: unknown material {mat!r}; use {sorted(MATERIALS)}")
        used[bname] = mat
        base, amp, metal, rough, emis, sss = MATERIALS[mat]
        override = lookup(colors, bname)
        if override is not None:
            if len(override) != 3 or any(not isinstance(c, int) or not 0 <= c <= 255 for c in override):
                raise PaintError(f"bone {bname!r}: colour must be 3 ints 0..255")
            base = tuple(override)  # type: ignore[assignment]
        tint = _hash_rng(seed, "tint", bname).uniform(0.94, 1.06)
        for ci, c in enumerate(bone.get("cubes", [])):
            if "uv" not in c:
                raise PaintError(f"bone {bname!r}: cube has no uv; compile the model first")
            sx, sy, sz = (math.ceil(v) for v in c["size"])
            for face, (fx, fy, fw, fh) in face_rects(int(c["uv"][0]), int(c["uv"][1]), sx, sy, sz).items():
                if fw <= 0 or fh <= 0:
                    continue
                if fx < 0 or fy < 0 or fx + fw > tw or fy + fh > th:
                    raise PaintError(f"bone {bname!r}: {face} face {fx, fy, fw, fh} leaves the {tw}x{th} texture")
                rng = _hash_rng(seed, bname, ci, face)
                pat = pattern(mat, fh, fw, rng)
                for y in range(fh):
                    for x in range(fw):
                        v = amp * pat[y][x]
                        light = FACE_LIGHT[face]
                        if fw >= 3 and fh >= 3:
                            if x == 0 or y == 0:
                                light *= 1.10
                            elif x == fw - 1 or y == fh - 1:
                                light *= 0.86
                        r, g, b = (_clamp(ch * tint * (1 + v) * light) for ch in base)
                        m, e, ro, s = metal, emis, rough, sss
                        if mat in ("iron", "brass", "copper") and fw >= 6 and fh >= 6 and (x, y) in (
                                (1, 1), (fw - 2, 1), (1, fh - 2), (fw - 2, fh - 2)):  # rivets
                            r, g, b = (_clamp(ch * 1.35) for ch in (r, g, b))
                        if details and mat == "skin" and "head" in bname and face == "north" and fh >= 4 and fw >= 4:
                            ey = max(1, fh // 2 - 1)
                            if y in (ey, ey + 1) and x in (max(1, fw // 4), fw - 1 - max(1, fw // 4)):
                                r, g, b = 28, 24, 36
                            elif y == min(fh - 2, ey + 3) and fw // 4 + 1 <= x <= fw - 2 - fw // 4:
                                r, g, b = _clamp(r * 0.55), _clamp(g * 0.45), _clamp(b * 0.45)
                        ro = _clamp(ro + 22 * pat[y][x])
                        if metal:
                            m = _clamp(metal + 14 * pat[y][x])
                        ap[fx + x, fy + y] = (r, g, b, 255)
                        mp[fx + x, fy + y] = (m, e, ro, s)
                faces_painted.append((bname, face, (fx, fy, fw, fh)))
    stats = enforce_binary(albedo, mers)
    report = assert_not_flat(albedo, faces_painted)
    report.update({"materials": used, "faces": len(faces_painted), "alpha_fixed": stats, "texture": [tw, th]})
    return albedo, mers, report


def blend_detail(albedo: Image.Image, detail: Image.Image, weight: float = 0.5) -> int:
    """Blend a generated detail image into the albedo in place, only where the albedo is opaque; alpha and MERS are
    untouched, so binary alpha and the zero-RGB-where-transparent rule still hold. Returns the pixels changed."""
    if not 0.0 <= weight <= 1.0:
        raise PaintError("detail weight must be within 0..1")
    src = detail.convert("RGB").resize(albedo.size, Image.NEAREST)
    a, d, changed = albedo.load(), src.load(), 0
    for y in range(albedo.size[1]):
        for x in range(albedo.size[0]):
            r, g, b, al = a[x, y]
            if al:
                n = tuple(_clamp(c * (1 - weight) + e * weight) for c, e in zip((r, g, b), d[x, y]))
                changed += n != (r, g, b)
                a[x, y] = (*n, 255)
    return changed


def enforce_binary(albedo: Image.Image, mers: Image.Image) -> int:
    """Alpha becomes 0 or 255; transparent pixels get zero RGB and zero MERS. Returns the number of alpha changes."""
    if albedo.size != mers.size or albedo.mode != "RGBA" or mers.mode != "RGBA":
        raise PaintError("albedo and mers must be RGBA images of equal size")
    a, m, changed = albedo.load(), mers.load(), 0
    for y in range(albedo.size[1]):
        for x in range(albedo.size[0]):
            r, g, b, al = a[x, y]
            fixed = 255 if al >= 128 else 0
            changed += fixed != al
            if fixed == 0:
                a[x, y], m[x, y] = (0, 0, 0, 0), (0, 0, 0, 0)
            else:
                a[x, y] = (r, g, b, 255)
    return changed


def assert_not_flat(albedo: Image.Image, faces: Sequence[Tuple[str, str, Tuple[int, int, int, int]]],
                    min_face_colors: int = 3, min_total_colors: int = 24) -> Dict[str, Any]:
    """Fail closed on flat placeholders: every face of >= 16 px needs >= 3 distinct colours and the sheet >= 24."""
    px = albedo.load()
    flat: List[str] = []
    for bone, face, (x0, y0, w, h) in faces:
        if w * h < 16:
            continue
        colors = {px[x0 + x, y0 + y] for y in range(h) for x in range(w)}
        if len(colors) < min_face_colors:
            flat.append(f"{bone}.{face}")
    total = len({p for p in albedo.getdata() if p[3] == 255})
    if flat:
        raise PaintError(f"flat solid fills refused on faces: {flat[:6]}")
    if faces and total < min_total_colors:
        raise PaintError(f"texture has only {total} distinct colours (< {min_total_colors}); refusing a flat placeholder")
    return {"distinct_colors": total}


def pack_mers(albedo: Image.Image, material: str = "auto") -> Image.Image:
    """MERS from a finished albedo and one material (auto = classify per pixel). Transparent pixels stay 0."""
    if albedo.mode != "RGBA":
        raise PaintError("albedo must be RGBA")
    if material != "auto" and material not in MATERIALS:
        raise PaintError(f"unknown material {material!r}")
    out = Image.new("RGBA", albedo.size, (0, 0, 0, 0))
    src, dst = albedo.load(), out.load()
    for y in range(albedo.size[1]):
        for x in range(albedo.size[0]):
            r, g, b, a = src[x, y]
            if a < 128:
                continue
            mat = material if material != "auto" else classify("", (r, g, b))
            _, _, metal, rough, emis, sss = MATERIALS[mat]
            dst[x, y] = (metal, emis, rough, sss)
    return out


# metalness_emissive_roughness_subsurface (4-channel MERS) needs 1.21.30; the 3-channel metalness_emissive_roughness key keeps 1.16.100.
TEXTURE_SET_FORMAT = "1.21.30"
TEXTURE_SET_FORMAT_3CH = "1.16.100"


def texture_set(name: str) -> Dict[str, Any]:
    if not isinstance(name, str) or not name or "/" in name or ".." in name:
        raise PaintError("texture name must be a plain file stem")
    return {"format_version": TEXTURE_SET_FORMAT, "minecraft:texture_set": {
        "color": name, "metalness_emissive_roughness_subsurface": f"{name}_mers"}}


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()
