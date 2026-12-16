"""Deterministic pre-checks that run BEFORE the vision model, so Gemma only judges what code cannot.
Entity models must be articulated, textured with a non-flat albedo and a varied MERS map, with no floating parts."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from PIL import Image

from . import geometry, paint, pbr_compiler


MIN_ENTITY_CUBES = 6
MIN_ENTITY_BONES = 14      # a flat 6-bone Steve skeleton has no elbows, knees, neck or pelvis
MIN_CHAIN_DEPTH = 4        # deepest parent chain, root = 1 (e.g. chest -> shoulder -> upper_arm -> forearm)


def articulation_failures(bones: List[Dict[str, Any]]) -> List[str]:
    """Steve-tier rigs fail closed: an entity needs >= MIN_ENTITY_BONES bones and secondary joints (a parent chain >= MIN_CHAIN_DEPTH)."""
    parent = {b.get("name"): b.get("parent") for b in bones}
    depth = 0
    for name in parent:
        d, cur, seen = 1, parent.get(name), set()
        while cur is not None and cur in parent and cur not in seen:
            seen.add(cur)
            d, cur = d + 1, parent.get(cur)
        depth = max(depth, d)
    out: List[str] = []
    if len(bones) < MIN_ENTITY_BONES:
        out.append(f"too few bones: {len(bones)}; a character needs >= {MIN_ENTITY_BONES} articulated bones "
                   "(pelvis, neck, jaw, upper arm / forearm / hand, thigh / shin / foot); use create_rig template=humanoid")
    if depth < MIN_CHAIN_DEPTH:
        out.append(f"no secondary joints: deepest bone chain is {depth}; elbows, knees and a neck need a chain of >= {MIN_CHAIN_DEPTH}")
    return out


def _face_rects(model: Dict[str, Any]) -> List[Any]:
    out = []
    geo = model["minecraft:geometry"][0]
    for bone in geo["bones"]:
        for c in bone.get("cubes", []):
            uv = c.get("uv")
            if isinstance(uv, (list, tuple)) and len(uv) >= 2:
                sx, sy, sz = (-(-v // 1) for v in c["size"])
                for face, r in paint.face_rects(int(uv[0]), int(uv[1]), int(sx), int(sy), int(sz)).items():
                    out.append((bone["name"], face, r))
            elif isinstance(uv, dict):
                for face, fdata in uv.items():
                    if isinstance(fdata, dict) and "uv" in fdata and "uv_size" in fdata:
                        u, v = int(fdata["uv"][0]), int(fdata["uv"][1])
                        w, h = max(1, int(fdata["uv_size"][0])), max(1, int(fdata["uv_size"][1]))
                        out.append((bone["name"], face, (u, v, w, h)))
    return out


def precheck(model: Dict[str, Any], root: Path, stem: str, kind: str) -> List[str]:
    """Reasons the gate must fail without asking the vision model. Empty list means the model may be reviewed."""
    failures: List[str] = []
    rep = geometry.validate(model, kind)
    failures += [f"geometry: {e}" for e in rep.errors if "float" in e.lower() or "disconnected" in e.lower()]
    if kind != "entity":
        return failures
    bones = model["minecraft:geometry"][0]["bones"]
    failures += articulation_failures(bones)
    pivots = {tuple(b.get("pivot", (0, 0, 0))) for b in bones}
    if len(bones) < 3 or len(pivots) < 3:
        failures.append(f"not articulated: {len(bones)} bone(s) / {len(pivots)} distinct pivot(s); need >= 3 of each")
    cubes = sum(len(b.get("cubes", [])) for b in bones)
    if cubes < MIN_ENTITY_CUBES:   # Gemma 4 E2B cannot tell a 3-box stack from a creature (live-tested), so code decides
        failures.append(f"low detail: {cubes} cube(s); an entity needs >= {MIN_ENTITY_CUBES} sculpted sub-cubes")
    tex = Path(root) / "RP" / "textures" / "entity"
    albedo = tex / f"{stem}.png"
    mers = tex / f"{stem}_mers.png"
    mer = tex / f"{stem}_mer.png"
    tset_path = tex / f"{stem}.texture_set.json"
    if not albedo.is_file():
        failures.append(f"untextured: RP/textures/entity/{stem}.png is missing (run paint_pbr)")
        return failures
    mer_file = mer if mer.is_file() else (mers if mers.is_file() else None)
    if mer_file is None or not tset_path.is_file():
        failures.append(f"no PBR: {stem}_mer.png / {stem}_mers.png and {stem}.texture_set.json are required")
    if tset_path.is_file():
        try:
            tset_doc = json.loads(tset_path.read_text(encoding="utf-8"))
            dual_err = pbr_compiler.check_texture_set_dual_relief(tset_doc)
            if dual_err is not None:
                failures.append(f"{dual_err['code']}: {dual_err['message']}")
        except Exception as e:
            failures.append(f"invalid texture_set.json: {e}")
    with Image.open(albedo) as im:
        a = im.convert("RGBA")
    lum_err = pbr_compiler.check_albedo_luminance(a)
    if lum_err is not None:
        failures.append(f"{lum_err['code']}: {lum_err['message']}")
    try:
        paint.assert_not_flat(a, _face_rects(model))
    except paint.PaintError as e:
        failures.append(f"flat or unshaded albedo: {e}")
    if mer_file is not None:
        with Image.open(mer_file) as im:
            m = im.convert("RGBA")
        vals = {p for p in m.getdata() if p[3] or p[0] or p[1] or p[2]}
        if len(vals) < 2:
            failures.append("MER/MERS map is uniform; metalness/roughness must vary across the surface")
    return failures


def texture_preview(root: Path, stem: str, scale: int = 8, max_side: int = 768) -> bytes:
    """Albedo upscaled with nearest-neighbour on a grey backdrop so the vision model can judge shading."""
    import io
    with Image.open(Path(root) / "RP" / "textures" / "entity" / f"{stem}.png") as im:
        a = im.convert("RGBA")
    k = max(1, min(scale, max_side // max(a.size)))
    big = a.resize((a.size[0] * k, a.size[1] * k), Image.NEAREST)
    bg = Image.new("RGBA", big.size, (216, 218, 220, 255))
    bg.alpha_composite(big)
    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()
