"""Pure-CPU Bedrock geometry validation (format 1.12.0+ cuboids with bone/cube rotations)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

Box = Tuple[float, float, float, float, float, float]  # x0 y0 z0 x1 y1 z1
Vec3 = Tuple[float, float, float]
Corners = List[Vec3]
KIND_LIMITS = {"block": 30.0, "entity": 768.0}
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


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def inspect_viewport_bounds_clip(model: Dict[str, Any], *, scale: float = 1.0) -> Optional[Dict[str, Any]]:
    """Inspect a .geo.json model for VIEWPORT_BOUNDS_CLIP (Subtype A UV overflow, Subtype B render-box clip).

    Returns structured {subtype, bone, message, measured, expected_bound, computed_valid_patch} or None.
    """
    geos = model.get("minecraft:geometry") or []
    if not isinstance(geos, list) or not geos or not isinstance(geos[0], dict):
        return None
    geo = geos[0]
    desc = geo.get("description") or {}
    tw = desc.get("texture_width")
    th = desc.get("texture_height")
    vb_w = desc.get("visible_bounds_width")
    vb_h = desc.get("visible_bounds_height")
    vb_off = desc.get("visible_bounds_offset")
    ox, oy, oz = (
        (float(vb_off[0]), float(vb_off[1]), float(vb_off[2]))
        if isinstance(vb_off, list) and len(vb_off) == 3 and all(_num(v) for v in vb_off)
        else (0.0, 0.0, 0.0)
    )

    # Subtype A: UV Canvas Overflow
    if isinstance(tw, int) and isinstance(th, int) and tw > 0 and th > 0:
        for bone in geo.get("bones") or []:
            bname = str(bone.get("name") or "bone")
            for cidx, c in enumerate(bone.get("cubes") or []):
                uv = c.get("uv")
                sz = c.get("size")
                if (
                    isinstance(uv, list) and len(uv) == 2 and all(isinstance(v, int) for v in uv)
                    and isinstance(sz, list) and len(sz) == 3 and all(_num(v) for v in sz)
                ):
                    u, v = int(uv[0]), int(uv[1])
                    du = int(2 * (float(sz[0]) + float(sz[2])))
                    dv = int(float(sz[1]) + float(sz[2]))
                    over_u = max(0, (u + du) - tw)
                    over_v = max(0, (v + dv) - th)
                    if u < 0 or v < 0 or over_u > 0 or over_v > 0:
                        u_new = max(0, tw - du) if over_u > 0 else max(0, u)
                        v_new = max(0, th - dv) if over_v > 0 else max(0, v)
                        return {
                            "subtype": "UV_CANVAS_OVERFLOW",
                            "bone": bname,
                            "message": f"{bname} cube[{cidx}] UV [{u},{v}]+[{du},{dv}] overflows {tw}x{th} canvas",
                            "measured": {
                                "subtype": "UV_CANVAS_OVERFLOW",
                                "u": u,
                                "v": v,
                                "du": du,
                                "dv": dv,
                                "overflow_u": over_u,
                                "overflow_v": over_v,
                            },
                            "expected_bound": {
                                "max_u": tw,
                                "max_v": th,
                                "texture_width": tw,
                                "texture_height": th,
                            },
                            "computed_valid_patch": {
                                "op": "clamp_uv_origin",
                                "bone": bname,
                                "cube_index": cidx,
                                "uv_old": [u, v],
                                "uv_new": [u_new, v_new],
                                "u_new": u_new,
                                "v_new": v_new,
                            },
                        }

    # Subtype B: Render-Box / Scale Clip
    if _num(vb_w) and _num(vb_h) and float(vb_w) > 0 and float(vb_h) > 0:
        fw, fh = float(vb_w), float(vb_h)
        min_bx, max_bx = ox * 16.0 - fw * 8.0, ox * 16.0 + fw * 8.0
        min_by, max_by = oy * 16.0 - fh * 8.0, oy * 16.0 + fh * 8.0
        min_bz, max_bz = oz * 16.0 - fw * 8.0, oz * 16.0 + fw * 8.0
        bounds = ((min_bx, max_bx), (min_by, max_by), (min_bz, max_bz))
        # Use rotated world corners (1:1 with model_validate and render_rig_views)
        corners_map: Dict[Tuple[str, int], Tuple[List[float], List[float]]] = {}
        for bname_c, _c_ref, pts in cube_world_corners(geo):
            if not pts:
                continue
            b_idx = sum(1 for k in corners_map if k[0] == bname_c)
            bx = aabb_of_corners(pts)
            corners_map[(bname_c, b_idx)] = (
                [round(bx[0], 4), round(bx[1], 4), round(bx[2], 4)],
                [round(bx[3], 4), round(bx[4], 4), round(bx[5], 4)],
            )
        for bone in geo.get("bones") or []:
            bname = str(bone.get("name") or "bone")
            for cidx, c in enumerate(bone.get("cubes") or []):
                ori, sz = c.get("origin"), c.get("size")
                if not (_num3(ori) and _num3(sz)):
                    continue
                if (bname, cidx) in corners_map:
                    cmin, cmax = corners_map[(bname, cidx)]
                else:
                    cmin = [round(float(ori[k]), 4) for k in range(3)]
                    cmax = [round(float(ori[k]) + float(sz[k]), 4) for k in range(3)]
                overs = [
                    round(max(0.0, max(bounds[k][0] - cmin[k], cmax[k] - bounds[k][1])), 4)
                    for k in range(3)
                ]
                if any(o > 1e-4 for o in overs):
                    deltas = []
                    for k in range(3):
                        if cmax[k] > bounds[k][1]:
                            deltas.append(-(overs[k] + 0.05))
                        elif cmin[k] < bounds[k][0]:
                            deltas.append(overs[k] + 0.05)
                        else:
                            deltas.append(0.0)
                    ori_new = [round(float(ori[k]) + deltas[k], 4) for k in range(3)]
                    return {
                        "subtype": "RENDER_BOX_SCALE_CLIP",
                        "bone": bname,
                        "message": f"{bname} cube[{cidx}] {cmin}..{cmax} clips visible_bounds ({fw}x{fh} at scale={scale})",
                        "measured": {
                            "subtype": "RENDER_BOX_SCALE_CLIP",
                            "cube_min": cmin,
                            "cube_max": cmax,
                            "overflow_x": overs[0],
                            "overflow_y": overs[1],
                            "overflow_z": overs[2],
                        },
                        "expected_bound": {
                            "visible_bounds_width": fw,
                            "visible_bounds_height": fh,
                            "scale": float(scale),
                        },
                        "computed_valid_patch": {
                            "op": "clamp_cube_origin",
                            "bone": bname,
                            "cube_index": cidx,
                            "origin_old": [float(ori[k]) for k in range(3)],
                            "origin_new": ori_new,
                        },
                    }
    return None


def inspect_coplanar_z_fight(
    model: Dict[str, Any],
    *,
    scales: Tuple[float, ...] = (0.5, 1.0, 2.0),
    eps: float = 0.001,
    include_flush: bool = False,
) -> Optional[Dict[str, Any]]:
    """Detect two distinct faces on separate cubes within < 0.001 units plane distance across scales.

    When include_flush=True, also detects exact coplanar (delta == 0.0, including x == 0.0 centerline)
    faces on separate bones with overlapping 2D face footprints (area intersection > 0), while
    allowing non-overlapping abutting cubes (0 face-footprint overlap) to pass cleanly.
    """
    geos = model.get("minecraft:geometry") or []
    if not isinstance(geos, list) or not geos or not isinstance(geos[0], dict):
        return None
    bones = geos[0].get("bones") or []
    raw_cubes: List[Tuple[str, int, List[float], List[float]]] = []
    for b in bones:
        bname = str(b.get("name") or "bone")
        for cidx, c in enumerate(b.get("cubes") or []):
            o, s = c.get("origin"), c.get("size")
            if _num3(o) and _num3(s):
                raw_cubes.append((bname, cidx, [float(v) for v in o], [float(v) for v in s]))

    axes = ("x", "y", "z")
    for sc in scales:
        scaled = [
            (bn, ci, [v * sc for v in o], [v * sc for v in s])
            for bn, ci, o, s in raw_cubes
        ]
        for i in range(len(scaled)):
            b1, ci1, o1, s1 = scaled[i]
            m1 = [o1[k] + s1[k] for k in range(3)]
            for j in range(i + 1, len(scaled)):
                b2, ci2, o2, s2 = scaled[j]
                m2 = [o2[k] + s2[k] for k in range(3)]
                for ax in range(3):
                    other = [k for k in range(3) if k != ax]
                    if not all(min(m1[k], m2[k]) - max(o1[k], o2[k]) > eps for k in other):
                        continue
                    for f1 in (o1[ax], m1[ax]):
                        for f2 in (o2[ax], m2[ax]):
                            delta = abs(f1 - f2)
                            hit = (0.0 <= delta < eps) if (include_flush and b1 != b2) else (0.0 < delta < eps)
                            if hit:
                                # Pick the cube with the larger face coordinate so +0.002 always increases separation
                                if f2 >= f1:
                                    t_bone, t_cidx = b2, ci2
                                else:
                                    t_bone, t_cidx = b1, ci1
                                cube_a = f"{b1}[{ci1}]"
                                cube_b = f"{b2}[{ci2}]"
                                ax_name = axes[ax]
                                return {
                                    "code": "COPLANAR_Z_FIGHT",
                                    "bone": t_bone,
                                    "scale": float(sc),
                                    "message": (
                                        f"Coplanar z-fighting ({round(delta, 6)} px < {eps}) on {ax_name} "
                                        f"between {cube_a} and {cube_b} at scale={sc}"
                                    ),
                                    "measured": {
                                        "cube_a": cube_a,
                                        "cube_b": cube_b,
                                        "axis": ax_name,
                                        "plane_distance": round(delta, 6),
                                    },
                                    "expected_bound": {"min_plane_separation": 0.002},
                                    "computed_valid_patch": {
                                        "op": "offset_coplanar_face",
                                        "args": {
                                            "bone": t_bone,
                                            "cube_index": t_cidx,
                                            "axis": ax_name,
                                            "delta": 0.002,
                                        },
                                    },
                                }
    return None
