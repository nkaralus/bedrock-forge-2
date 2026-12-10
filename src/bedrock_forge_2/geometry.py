"""Pure-CPU Bedrock geometry validation (format 1.12.0+ cuboids with bone/cube rotations)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

Box = Tuple[float, float, float, float, float, float]  # x0 y0 z0 x1 y1 z1
Vec3 = Tuple[float, float, float]
Corners = List[Vec3]
KIND_LIMITS = {"block": 30.0, "entity": 512.0}
MIN_DETAIL_CUBES = {"block": 6, "entity": 1}


@dataclass
class Report:
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    cubes: int = 0
    bounds: Dict[str, float] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings, "cubes": self.cubes,
                "bounds": self.bounds}


def _num3(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)


def geometry_of(model: Dict[str, Any]) -> Dict[str, Any]:
    geos = model.get("minecraft:geometry")
    if not isinstance(geos, list) or len(geos) != 1:
        raise ValueError("expected exactly one entry in 'minecraft:geometry'")
    return geos[0]


def cubes_of(geo: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    return [(b.get("name", "?"), c) for b in geo.get("bones", []) for c in b.get("cubes", [])]


def box(c: Dict[str, Any]) -> Box:
    o, s = c["origin"], c["size"]
    return (o[0], o[1], o[2], o[0] + s[0], o[1] + s[1], o[2] + s[2])


def _rotate_point(pt: Vec3, pivot: Vec3, rot_deg: Vec3) -> Vec3:
    x, y, z = pt[0] - pivot[0], pt[1] - pivot[1], pt[2] - pivot[2]
    rx, ry, rz = (math.radians(a) for a in rot_deg)
    if rx:
        c, s = math.cos(rx), math.sin(rx)
        y, z = y * c - z * s, y * s + z * c
    if ry:
        c, s = math.cos(ry), math.sin(ry)
        x, z = x * c + z * s, -x * s + z * c
    if rz:
        c, s = math.cos(rz), math.sin(rz)
        x, y = x * c - y * s, x * s + y * c
    return (x + pivot[0], y + pivot[1], z + pivot[2])


def _vec3(v: Any, default: Vec3 = (0.0, 0.0, 0.0)) -> Vec3:
    if _num3(v):
        return (float(v[0]), float(v[1]), float(v[2]))
    return default


def cube_world_corners(geo: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any], Corners]]:
    bones = {b["name"]: b for b in geo.get("bones", []) if "name" in b}
    out: List[Tuple[str, Dict[str, Any], Corners]] = []
    for b in geo.get("bones", []):
        bname = b.get("name", "?")
        chain: List[Dict[str, Any]] = []
        cur: Optional[Dict[str, Any]] = b
        seen = set()
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            chain.append(cur)
            pname = cur.get("parent")
            cur = bones.get(pname) if isinstance(pname, str) else None
        for c in b.get("cubes", []):
            if not (_num3(c.get("origin")) and _num3(c.get("size"))):
                out.append((bname, c, []))
                continue
            bx = box(c)
            pts: Corners = [(x, y, z) for x in (bx[0], bx[3]) for y in (bx[1], bx[4]) for z in (bx[2], bx[5])]
            if _num3(c.get("rotation")):
                cpiv = _vec3(c.get("pivot"))
                crot = _vec3(c.get("rotation"))
                pts = [_rotate_point(p, cpiv, crot) for p in pts]
            for anc in chain:
                if _num3(anc.get("rotation")):
                    apiv = _vec3(anc.get("pivot"))
                    arot = _vec3(anc.get("rotation"))
                    pts = [_rotate_point(p, apiv, arot) for p in pts]
            out.append((bname, c, pts))
    return out


def aabb_of_corners(pts: Corners) -> Box:
    return (
        min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts),
        max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts),
    )


def _overlap_vol(a: Box, b: Box) -> float:
    d = [min(a[i + 3], b[i + 3]) - max(a[i], b[i]) for i in range(3)]
    return d[0] * d[1] * d[2] if all(x > 0 for x in d) else 0.0


def _touch(a: Box, b: Box, eps: float = 1e-6) -> bool:
    return all(min(a[i + 3], b[i + 3]) - max(a[i], b[i]) >= -eps for i in range(3))


def _uv_rect(c: Dict[str, Any]) -> Tuple[int, int, int, int]:
    u, v = c["uv"]
    sx, sy, sz = c["size"]
    return (int(u), int(v), int(u + 2 * (sx + sz)), int(v + sy + sz))


def validate(model: Dict[str, Any], kind: str = "block") -> Report:
    r = Report()
    if kind not in KIND_LIMITS:
        raise ValueError(f"kind must be one of {sorted(KIND_LIMITS)}")
    try:
        geo = geometry_of(model)
    except ValueError as e:
        r.errors.append(str(e))
        return r
    desc = geo.get("description", {})
    tw, th = desc.get("texture_width"), desc.get("texture_height")
    if not desc.get("identifier"):
        r.errors.append("description.identifier is required")
    if not (isinstance(tw, int) and isinstance(th, int) and tw > 0 and th > 0):
        r.errors.append("description.texture_width/texture_height must be positive integers")
        tw = th = 0
    boxes: List[Box] = []
    rects: List[Tuple[int, int, int, int]] = []
    for bone, c, pts in cube_world_corners(geo):
        tag = f"{bone}"
        if not pts:
            r.errors.append(f"{tag}: cube origin/size must be 3 finite numbers")
            continue
        if min(c["size"]) < 0 or max(c["size"]) == 0:
            r.errors.append(f"{tag}: cube size must be non-negative with a positive extent")
            continue
        boxes.append(aabb_of_corners(pts))
        uv = c.get("uv")
        if (isinstance(uv, list) and len(uv) == 2 and all(isinstance(x, int) for x in uv)) and tw:
            rect = _uv_rect(c)
            if rect[0] < 0 or rect[1] < 0 or rect[2] > tw or rect[3] > th:
                r.errors.append(f"{tag}: UV box {rect} leaves the {tw}x{th} texture")
            rects.append(rect)
        else:
            r.warnings.append(f"{tag}: cube has no integer box UV [u, v]")
    r.cubes = len(boxes)
    if not boxes:
        r.errors.append("model has no cubes")
        return r
    ext = [max(b[i + 3] for b in boxes) - min(b[i] for b in boxes) for i in range(3)]
    r.bounds = {"w": ext[0], "h": ext[1], "d": ext[2]}
    lim = KIND_LIMITS[kind]
    if max(ext) > lim:
        r.errors.append(f"bounds {ext} exceed {lim} px for kind {kind!r}")
    if len(boxes) < MIN_DETAIL_CUBES[kind]:
        r.warnings.append(f"only {len(boxes)} cubes; {kind} detail standard is {MIN_DETAIL_CUBES[kind]}+")
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            a, b = rects[i], rects[j]
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                r.errors.append(f"UV boxes {i} and {j} overlap")
    # contact graph: floating = more than one connected component
    parent = list(range(len(boxes)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if _touch(boxes[i], boxes[j]):
                parent[find(i)] = find(j)
            if _overlap_vol(boxes[i], boxes[j]) > 0:
                r.warnings.append(f"cubes {i} and {j} interpenetrate")
    r.warnings = r.warnings[:20]
    if len({find(i) for i in range(len(boxes))}) > 1:
        r.errors.append("floating parts: cubes do not form one connected body")
    return r
