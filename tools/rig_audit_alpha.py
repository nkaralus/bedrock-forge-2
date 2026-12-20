#!/usr/bin/env python3
"""Standalone deterministic Rig & Coplanar Z-Fight Pre-Flight Auditor (alpha).

Pure Python (standard library only). Scans a Bedrock `.geo.json` file plus optional
`.render_controllers.json` and `.animation.json` files and emits a deterministic
JSON report suitable for gating `render_rig_views` and `model_validate`.

Detects:
  a) True coplanar overlapping faces (same-facing Z-fighting, including rotated
     bones/cubes via 3D oriented quads + Sutherland-Hodgman polygon clipping) while
     distinguishing clean abutting flush contacts (opposite-facing normals).
  b) Zero-volume / degenerate cubes, invalid transforms/pivots, negative-Y or
     unflipped mirror pivots, duplicate bone names, orphan parents, and bone-parent
     cycles.
  c) Deprecated/broken Molang queries (e.g. `q.is_first_person` /
     `query.is_first_person`) and malformed `query.*` syntax in render controllers
     and animations.

Exit codes:
  0 = CLEAN
  1 = WARN
  2 = FAIL
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

SCHEMA_VERSION = "rig_audit_alpha/v1"

Vec3 = Tuple[float, float, float]
Vec2 = Tuple[float, float]
AABB = Tuple[float, float, float, float, float, float]

# Bedrock face quads in unit-cube space [0,1]^3 with CCW outward winding (right-handed).
_FACE_DEFS: Tuple[Tuple[str, Vec3, Tuple[int, int, int, int]], ...] = (
    ("west", (-1.0, 0.0, 0.0), (0, 1, 3, 2)),
    ("east", (1.0, 0.0, 0.0), (5, 4, 6, 7)),
    ("down", (0.0, -1.0, 0.0), (0, 4, 5, 1)),
    ("up", (0.0, 1.0, 0.0), (3, 7, 6, 2)),
    ("north", (0.0, 0.0, -1.0), (4, 0, 2, 6)),
    ("south", (0.0, 0.0, 1.0), (1, 5, 7, 3)),
)

# Verified Bedrock-deprecated / broken Molang queries mapped to replacements.
DEPRECATED_MOLANG_QUERIES: Dict[str, str] = {
    "is_first_person": "variable.is_first_person",
}

_MOLANG_PREFIXES = (
    "q",
    "query",
    "v",
    "variable",
    "t",
    "temp",
    "c",
    "context",
    "math",
)

_RE_DEPRECATED_QUERY = re.compile(
    r"\b(?:q|query)\.(" + "|".join(re.escape(k) for k in DEPRECATED_MOLANG_QUERIES) + r")\b"
)
_RE_MOLANG_HINT = re.compile(
    r"\b(?:q|query|v|variable|t|temp|c|context|math|qry|quey|quary)\s*\.",
)
_RE_TYPO_PREFIX = re.compile(r"\b(qry|quey|quary)\.[A-Za-z_][A-Za-z0-9_]*")
_RE_TRAILING_DOT = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(_MOLANG_PREFIXES) + r")\.(?![A-Za-z_])"
)
_RE_DOUBLE_DOT = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(_MOLANG_PREFIXES) + r")\.[A-Za-z0-9_]*\.\."
)
_RE_SPACE_AFTER_DOT = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(_MOLANG_PREFIXES) + r")\.\s+[A-Za-z_]"
)
_RE_EMPTY_CALL_ARG = re.compile(
    r"\b(?:q|query|math)\.[A-Za-z_][A-Za-z0-9_]*\s*\(\s*(?:,|\s*[^)]*,\s*\)|\s*[^)]*,\s*,)"
)
_RE_LEFT_BONE = re.compile(r"^left([_\-.\s])(.+)$", re.IGNORECASE)
_RE_RIGHT_BONE = re.compile(r"^right([_\-.\s])(.+)$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Vector / 3D geometry helpers
# ---------------------------------------------------------------------------

def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _is_vec3(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(_is_num(x) for x in v)


def _vec3(v: Any, default: Vec3 = (0.0, 0.0, 0.0)) -> Vec3:
    if _is_vec3(v):
        return (float(v[0]), float(v[1]), float(v[2]))
    return default


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _normalize(a: Vec3) -> Optional[Vec3]:
    n = _norm(a)
    if n <= 1e-12:
        return None
    return (a[0] / n, a[1] / n, a[2] / n)


def _rotate_point(pt: Vec3, pivot: Vec3, rot_deg: Vec3) -> Vec3:
    """Apply XYZ Euler rotation in degrees around pivot (matches Bedrock & geometry.py)."""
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


def _plane_basis(normal: Vec3) -> Tuple[Vec3, Vec3]:
    ref: Vec3 = (0.0, 0.0, 1.0) if abs(normal[0]) > 0.9 else (1.0, 0.0, 0.0)
    u = _normalize(_cross(ref, normal))
    assert u is not None
    v = _normalize(_cross(normal, u))
    assert v is not None
    return u, v


def _clip_polygon_edge(poly: List[Vec2], a: Vec2, b: Vec2) -> List[Vec2]:
    """Clip subject polygon against directed half-plane left of edge (a -> b)."""
    if not poly:
        return []
    ex, ey = b[0] - a[0], b[1] - a[1]

    def inside(p: Vec2) -> float:
        return ex * (p[1] - a[1]) - ey * (p[0] - a[0])

    def intersect(p1: Vec2, p2: Vec2, d1: float, d2: float) -> Vec2:
        denom = d1 - d2
        if abs(denom) <= 1e-15:
            return p1
        t = d1 / denom
        return (p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1]))

    out: List[Vec2] = []
    prev = poly[-1]
    prev_d = inside(prev)
    for curr in poly:
        curr_d = inside(curr)
        if curr_d >= -1e-12:
            if prev_d < -1e-12:
                out.append(intersect(prev, curr, prev_d, curr_d))
            out.append(curr)
        elif prev_d >= -1e-12:
            out.append(intersect(prev, curr, prev_d, curr_d))
        prev, prev_d = curr, curr_d
    return out


def _polygon_area_2d(poly: Sequence[Vec2]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def _ensure_ccw_2d(poly: List[Vec2]) -> List[Vec2]:
    n = len(poly)
    if n < 3:
        return poly
    signed = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        signed += x1 * y2 - x2 * y1
    return list(reversed(poly)) if signed < 0.0 else poly


def _convex_overlap_area_2d(subject: List[Vec2], clipper: List[Vec2]) -> float:
    poly = _ensure_ccw_2d(subject)
    clip = _ensure_ccw_2d(clipper)
    for i in range(len(clip)):
        poly = _clip_polygon_edge(poly, clip[i], clip[(i + 1) % len(clip)])
        if len(poly) < 3:
            return 0.0
    return _polygon_area_2d(poly)


def _aabb_of_points(pts: Sequence[Vec3], pad: float = 0.0) -> AABB:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    zs = [p[2] for p in pts]
    return (
        min(xs) - pad,
        min(ys) - pad,
        min(zs) - pad,
        max(xs) + pad,
        max(ys) + pad,
        max(zs) + pad,
    )


def _aabbs_overlap(a: AABB, b: AABB) -> bool:
    return (
        a[0] <= b[3] and a[3] >= b[0]
        and a[1] <= b[4] and a[4] >= b[1]
        and a[2] <= b[5] and a[5] >= b[2]
    )


def _dominant_axis_name(normal: Vec3) -> str:
    ax = (abs(normal[0]), abs(normal[1]), abs(normal[2]))
    if ax[0] >= ax[1] and ax[0] >= ax[2]:
        return "x"
    if ax[1] >= ax[2]:
        return "y"
    return "z"


# ---------------------------------------------------------------------------
# Finding builder
# ---------------------------------------------------------------------------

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
# Geometry auditing (cycles, pivots, degenerate cubes, coplanar Z-fights)
# ---------------------------------------------------------------------------

class _WorldFace:
    __slots__ = (
        "bone",
        "cube_index",
        "cube_key",
        "face_name",
        "verts",
        "normal",
        "center",
        "aabb",
    )

    def __init__(
        self,
        bone: str,
        cube_index: int,
        face_name: str,
        verts: List[Vec3],
        normal: Vec3,
        pad: float,
    ) -> None:
        self.bone = bone
        self.cube_index = cube_index
        self.cube_key = f"{bone}[{cube_index}]"
        self.face_name = face_name
        self.verts = verts
        self.normal = normal
        n = float(len(verts))
        self.center = (
            sum(p[0] for p in verts) / n,
            sum(p[1] for p in verts) / n,
            sum(p[2] for p in verts) / n,
        )
        self.aabb = _aabb_of_points(verts, pad=pad)


def _detect_bone_cycles(
    bones: List[Dict[str, Any]],
    geo_id: str,
    findings: List[Dict[str, Any]],
) -> Set[str]:
    """Detect duplicate bone names, orphan parents, and parent cycles."""
    bone_map: Dict[str, Dict[str, Any]] = {}
    for idx, bone in enumerate(bones):
        if not isinstance(bone, dict):
            findings.append(
                _finding(
                    "INVALID_BONE_SCHEMA",
                    "FAIL",
                    "geo",
                    f"{geo_id}.bones[{idx}]",
                    "Bone entry must be a JSON object.",
                )
            )
            continue
        name = bone.get("name")
        if not isinstance(name, str) or not name.strip():
            findings.append(
                _finding(
                    "INVALID_BONE_SCHEMA",
                    "FAIL",
                    "geo",
                    f"{geo_id}.bones[{idx}]",
                    "Bone is missing a non-empty string 'name'.",
                )
            )
            continue
        if name in bone_map:
            findings.append(
                _finding(
                    "DUPLICATE_BONE_NAME",
                    "FAIL",
                    "geo",
                    f"{geo_id}.{name}",
                    f"Duplicate bone name '{name}' in geometry '{geo_id}'.",
                    details={"bone": name, "bone_index": idx},
                )
            )
        else:
            bone_map[name] = bone

    # Check orphan parents.
    for name in sorted(bone_map):
        parent = bone_map[name].get("parent")
        if parent is None:
            continue
        if not isinstance(parent, str) or parent not in bone_map:
            findings.append(
                _finding(
                    "ORPHAN_BONE_PARENT",
                    "WARN",
                    "geo",
                    f"{geo_id}.{name}",
                    f"Bone '{name}' references missing parent '{parent}'.",
                    details={"bone": name, "parent": parent},
                )
            )

    # Detect cycles deterministically.
    cycles_seen: Set[Tuple[str, ...]] = set()
    cycle_bones: Set[str] = set()
    for name in sorted(bone_map):
        path: List[str] = []
        index_in_path: Dict[str, int] = {}
        cur: Optional[str] = name
        while cur is not None and cur in bone_map:
            if cur in index_in_path:
                raw_cycle = path[index_in_path[cur]:]
                min_pos = min(range(len(raw_cycle)), key=lambda i: raw_cycle[i])
                canonical = tuple(raw_cycle[min_pos:] + raw_cycle[:min_pos])
                if canonical not in cycles_seen:
                    cycles_seen.add(canonical)
                    cycle_bones.update(canonical)
                    cycle_display = list(canonical) + [canonical[0]]
                    findings.append(
                        _finding(
                            "BONE_PARENT_CYCLE",
                            "FAIL",
                            "geo",
                            f"{geo_id}.{canonical[0]}",
                            f"Bone parent cycle detected: {' -> '.join(cycle_display)}.",
                            details={"cycle": cycle_display},
                            suggested_fix={
                                "op": "break_bone_cycle",
                                "bone": canonical[-1],
                                "clear_parent": canonical[0],
                            },
                        )
                    )
                break
            index_in_path[cur] = len(path)
            path.append(cur)
            nxt = bone_map[cur].get("parent")
            cur = nxt if isinstance(nxt, str) else None

    return cycle_bones


JOINT_TOLERANCE = 0.5  # px; same limit as bedrock_forge_2.spatial.rig_kinematic_audit / mesh_compiler (DETACHED_HIERARCHY)


def _finite3_list(v: Any) -> bool:
    return isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v)


def _bone_box(bone: Dict[str, Any]) -> Optional[Tuple[List[float], List[float]]]:
    """Union of a bone's cube extents (model space), or None when it has no valid cube."""
    los: List[List[float]] = []
    his: List[List[float]] = []
    for cube in bone.get("cubes") or ():
        if not isinstance(cube, dict) or not (_finite3_list(cube.get("origin")) and _finite3_list(cube.get("size"))):
            continue
        if min(cube["size"]) < 0 or max(cube["size"]) == 0:
            continue
        los.append([float(x) for x in cube["origin"]])
        his.append([float(cube["origin"][i]) + float(cube["size"][i]) for i in range(3)])
    if not los:
        return None
    return [min(v[i] for v in los) for i in range(3)], [max(v[i] for v in his) for i in range(3)]


def _box_gap(a: Tuple[List[float], List[float]], b: Tuple[List[float], List[float]]) -> float:
    return math.sqrt(sum(max(a[0][i] - b[1][i], b[0][i] - a[1][i], 0.0) ** 2 for i in range(3)))


def _audit_joint_attachment(bones: List[Dict[str, Any]], geo_id: str, findings: List[Dict[str, Any]]) -> None:
    """DETACHED_JOINT: a child bone's pivot must meet its parent's cubes within JOINT_TOLERANCE px.

    Mirrors spatial.rig_kinematic_audit (review_staging trap: "compass_core: joint not attached to parent 'wheel_hub' (pivot is
    1.000 px away)"). A pivot that lies inside the child's own cubes is fine when those cubes touch the parent. Parents without
    cubes (pure transform bones) and missing parents are skipped (ORPHAN_BONE_PARENT already covers the latter)."""
    by: Dict[str, Dict[str, Any]] = {}
    for bone in bones:
        if isinstance(bone, dict) and isinstance(bone.get("name"), str) and bone["name"] not in by:
            by[bone["name"]] = bone
    boxes = {name: _bone_box(b) for name, b in by.items()}
    for name in sorted(by):
        parent = by[name].get("parent")
        piv = by[name].get("pivot")
        if not isinstance(parent, str) or parent not in by or not _finite3_list(piv):
            continue
        pbox, cbox = boxes.get(parent), boxes.get(name)
        if pbox is None:
            continue
        point = ([float(x) for x in piv], [float(x) for x in piv])
        near = _box_gap(point, pbox)
        inside_own = cbox is not None and _box_gap(point, cbox) <= JOINT_TOLERANCE
        if near > JOINT_TOLERANCE and not (inside_own and _box_gap(cbox, pbox) <= JOINT_TOLERANCE):
            findings.append(
                _finding(
                    "DETACHED_JOINT",
                    "FAIL",
                    "geo",
                    f"{geo_id}.{name}",
                    f"{name}: joint not attached to parent '{parent}' (pivot is {near:.3f} px away).",
                    details={"bone": name, "parent": parent, "pivot_gap_px": round(near, 3), "tolerance_px": JOINT_TOLERANCE},
                )
            )


def _audit_pivots(
    bones: List[Dict[str, Any]],
    geo_id: str,
    findings: List[Dict[str, Any]],
) -> None:
    """Validate bone/cube pivots and rotations, plus mirror-pair sign inversion."""
    left_pivots: Dict[str, Tuple[str, Vec3]] = {}
    right_pivots: Dict[str, Tuple[str, Vec3]] = {}

    for b in bones:
        if not isinstance(b, dict):
            continue
        bname = str(b.get("name") or "?")
        if "pivot" in b and b["pivot"] is not None:
            if not _is_vec3(b["pivot"]):
                findings.append(
                    _finding(
                        "INVALID_PIVOT",
                        "FAIL",
                        "geo",
                        f"{geo_id}.{bname}.pivot",
                        f"Bone '{bname}' pivot must be 3 finite numbers.",
                        details={"pivot": b["pivot"]},
                    )
                )
            else:
                piv = _vec3(b["pivot"])
                if piv[1] < 0.0:
                    findings.append(
                        _finding(
                            "NEGATIVE_Y_PIVOT",
                            "WARN",
                            "geo",
                            f"{geo_id}.{bname}.pivot",
                            f"Bone '{bname}' has negative Y pivot ({piv[1]}), below ground plane y=0.",
                            details={"bone": bname, "pivot": list(piv)},
                        )
                    )
                m_l = _RE_LEFT_BONE.match(bname)
                m_r = _RE_RIGHT_BONE.match(bname)
                if m_l:
                    left_pivots[m_l.group(2).lower()] = (bname, piv)
                elif m_r:
                    right_pivots[m_r.group(2).lower()] = (bname, piv)

        if "rotation" in b and b["rotation"] is not None and not _is_vec3(b["rotation"]):
            findings.append(
                _finding(
                    "INVALID_ROTATION",
                    "FAIL",
                    "geo",
                    f"{geo_id}.{bname}.rotation",
                    f"Bone '{bname}' rotation must be 3 finite numbers.",
                    details={"rotation": b["rotation"]},
                )
            )

        for cidx, cube in enumerate(b.get("cubes") or []):
            if not isinstance(cube, dict):
                continue
            if "pivot" in cube and cube["pivot"] is not None:
                if not _is_vec3(cube["pivot"]):
                    findings.append(
                        _finding(
                            "INVALID_PIVOT",
                            "FAIL",
                            "geo",
                            f"{geo_id}.{bname}[{cidx}].pivot",
                            f"Cube '{bname}[{cidx}]' pivot must be 3 finite numbers.",
                            details={"pivot": cube["pivot"]},
                        )
                    )
                elif float(cube["pivot"][1]) < 0.0:
                    findings.append(
                        _finding(
                            "NEGATIVE_Y_PIVOT",
                            "WARN",
                            "geo",
                            f"{geo_id}.{bname}[{cidx}].pivot",
                            f"Cube '{bname}[{cidx}]' has negative Y pivot ({cube['pivot'][1]}).",
                            details={"bone": bname, "cube_index": cidx, "pivot": list(cube["pivot"])},
                        )
                    )
            if "rotation" in cube and cube["rotation"] is not None and not _is_vec3(cube["rotation"]):
                findings.append(
                    _finding(
                        "INVALID_ROTATION",
                        "FAIL",
                        "geo",
                        f"{geo_id}.{bname}[{cidx}].rotation",
                        f"Cube '{bname}[{cidx}]' rotation must be 3 finite numbers.",
                        details={"rotation": cube["rotation"]},
                    )
                )

    for suffix in sorted(set(left_pivots) & set(right_pivots)):
        lname, lp = left_pivots[suffix]
        rname, rp = right_pivots[suffix]
        if lp[0] != 0.0 and rp[0] != 0.0 and (lp[0] * rp[0] > 0.0):
            findings.append(
                _finding(
                    "INVERTED_MIRROR_PIVOT",
                    "WARN",
                    "geo",
                    f"{geo_id}.{lname}/{rname}",
                    (
                        f"Mirrored bone pair '{lname}' (x={lp[0]}) and '{rname}' (x={rp[0]}) "
                        "share the same X-pivot sign (possible unflipped/inverted pivot)."
                    ),
                    details={"left_bone": lname, "left_pivot": list(lp), "right_bone": rname, "right_pivot": list(rp)},
                )
            )


def _audit_geometry_entry(
    geo: Dict[str, Any],
    idx: int,
    *,
    plane_eps: float,
    flush_eps: float,
    area_eps: float,
    normal_eps: float,
    scales: Sequence[float],
    allow_flat_planes: bool,
    findings: List[Dict[str, Any]],
) -> Dict[str, int]:
    desc = geo.get("description") if isinstance(geo.get("description"), dict) else {}
    geo_id = str(desc.get("identifier") or f"geometry[{idx}]")
    bones = geo.get("bones")
    if not isinstance(bones, list):
        findings.append(
            _finding(
                "INVALID_GEO_SCHEMA",
                "FAIL",
                "geo",
                geo_id,
                f"Geometry '{geo_id}' is missing a 'bones' list.",
            )
        )
        return {"bones": 0, "cubes": 0, "faces_compared": 0, "flush_contacts": 0, "coplanar_z_fights": 0}

    _detect_bone_cycles(bones, geo_id, findings)
    _audit_pivots(bones, geo_id, findings)
    _audit_joint_attachment(bones, geo_id, findings)

    bone_map = {
        b["name"]: b
        for b in bones
        if isinstance(b, dict) and isinstance(b.get("name"), str)
    }

    # Build valid world-space cube records for coplanar checks.
    cubes_meta: List[Tuple[str, int, List[Dict[str, Any]], Dict[str, Any], Vec3, Vec3]] = []
    cubes_scanned = 0

    for b in bones:
        if not isinstance(b, dict):
            continue
        bname = str(b.get("name") or "?")
        cubes = b.get("cubes") or []
        if not isinstance(cubes, list):
            findings.append(
                _finding(
                    "INVALID_GEO_SCHEMA",
                    "FAIL",
                    "geo",
                    f"{geo_id}.{bname}.cubes",
                    f"Bone '{bname}' field 'cubes' must be a list.",
                )
            )
            continue

        # Safe ancestor walk (immune to cycles).
        chain: List[Dict[str, Any]] = []
        seen_ids: Set[int] = set()
        cur: Optional[Dict[str, Any]] = b
        while cur is not None and id(cur) not in seen_ids:
            seen_ids.add(id(cur))
            chain.append(cur)
            pname = cur.get("parent")
            cur = bone_map.get(pname) if isinstance(pname, str) else None

        for cidx, cube in enumerate(cubes):
            cubes_scanned += 1
            loc = f"{geo_id}.{bname}[{cidx}]"
            if not isinstance(cube, dict):
                findings.append(
                    _finding(
                        "INVALID_CUBE_TRANSFORM",
                        "FAIL",
                        "geo",
                        loc,
                        f"Cube '{bname}[{cidx}]' must be a JSON object.",
                    )
                )
                continue

            origin = cube.get("origin")
            size = cube.get("size")
            if not (_is_vec3(origin) and _is_vec3(size)):
                findings.append(
                    _finding(
                        "INVALID_CUBE_TRANSFORM",
                        "FAIL",
                        "geo",
                        loc,
                        f"Cube '{bname}[{cidx}]' origin/size must each be 3 finite numbers.",
                        details={"origin": origin, "size": size},
                    )
                )
                continue

            o = _vec3(origin)
            s = _vec3(size)
            inflate_raw = cube.get("inflate", 0.0)
            inflate = float(inflate_raw) if _is_num(inflate_raw) else 0.0
            if not _is_num(inflate_raw):
                findings.append(
                    _finding(
                        "INVALID_CUBE_TRANSFORM",
                        "FAIL",
                        "geo",
                        loc,
                        f"Cube '{bname}[{cidx}]' inflate must be a finite number.",
                        details={"inflate": inflate_raw},
                    )
                )

            if any(v < 0.0 for v in s):
                findings.append(
                    _finding(
                        "DEGENERATE_CUBE",
                        "FAIL",
                        "geo",
                        loc,
                        f"Cube '{bname}[{cidx}]' has negative size {list(s)}.",
                        details={"kind": "negative_size", "size": list(s)},
                    )
                )
                continue

            zero_axes = sum(1 for v in s if abs(v) <= 1e-9)
            if zero_axes >= 2:
                kind = "point" if zero_axes == 3 else "line"
                findings.append(
                    _finding(
                        "DEGENERATE_CUBE",
                        "FAIL",
                        "geo",
                        loc,
                        f"Cube '{bname}[{cidx}]' is degenerate ({kind}) with size {list(s)}.",
                        details={"kind": kind, "size": list(s)},
                    )
                )
                continue
            if zero_axes == 1 and not allow_flat_planes:
                findings.append(
                    _finding(
                        "ZERO_VOLUME_CUBE",
                        "FAIL",
                        "geo",
                        loc,
                        f"Cube '{bname}[{cidx}]' has zero volume (flat plane) with size {list(s)}.",
                        details={"kind": "flat_plane", "size": list(s)},
                    )
                )
                # Still include valid flat planes? Skip box faces so zero-volume cube doesn't spam 4 extra coplanar hits.
                continue

            eff_min = (o[0] - inflate, o[1] - inflate, o[2] - inflate)
            eff_max = (o[0] + s[0] + inflate, o[1] + s[1] + inflate, o[2] + s[2] + inflate)
            cubes_meta.append((bname, cidx, chain, cube, eff_min, eff_max))

    faces_compared = 0
    flush_contacts = 0
    z_fight_count = 0
    reported_pairs: Set[Tuple[str, str, str, str, float]] = set()

    for sc in scales:
        faces: List[_WorldFace] = []
        for bname, cidx, chain, cube, bmin, bmax in cubes_meta:
            corners: List[Vec3] = [
                (x, y, z)
                for x in (bmin[0], bmax[0])
                for y in (bmin[1], bmax[1])
                for z in (bmin[2], bmax[2])
            ]
            if _is_vec3(cube.get("rotation")):
                cpiv = _vec3(cube.get("pivot"))
                crot = _vec3(cube.get("rotation"))
                corners = [_rotate_point(p, cpiv, crot) for p in corners]
            for anc in chain:
                if _is_vec3(anc.get("rotation")):
                    apiv = _vec3(anc.get("pivot"))
                    arot = _vec3(anc.get("rotation"))
                    corners = [_rotate_point(p, apiv, arot) for p in corners]
            if sc != 1.0:
                corners = [(p[0] * sc, p[1] * sc, p[2] * sc) for p in corners]

            for fname, _, idxs in _FACE_DEFS:
                quad = [corners[k] for k in idxs]
                e1 = _sub(quad[1], quad[0])
                e2 = _sub(quad[2], quad[0])
                unit_n = _normalize(_cross(e1, e2))
                if unit_n is None:
                    continue
                faces.append(
                    _WorldFace(
                        bone=bname,
                        cube_index=cidx,
                        face_name=fname,
                        verts=quad,
                        normal=unit_n,
                        pad=max(plane_eps, flush_eps),
                    )
                )

        # Deterministic face-pair comparison with AABB broadphase.
        n_faces = len(faces)
        for i in range(n_faces):
            f1 = faces[i]
            for j in range(i + 1, n_faces):
                f2 = faces[j]
                if f1.cube_key == f2.cube_key:
                    continue
                if not _aabbs_overlap(f1.aabb, f2.aabb):
                    continue
                faces_compared += 1
                dot_n = _dot(f1.normal, f2.normal)
                same_facing = dot_n >= (1.0 - normal_eps)
                opp_facing = dot_n <= (-1.0 + normal_eps)
                if not (same_facing or opp_facing):
                    continue

                dist = abs(_dot(f1.normal, _sub(f2.center, f1.verts[0])))
                if same_facing and dist > plane_eps:
                    continue
                if opp_facing and dist > flush_eps:
                    continue

                u, v = _plane_basis(f1.normal)
                p0 = f1.verts[0]
                proj1 = [(_dot(_sub(p, p0), u), _dot(_sub(p, p0), v)) for p in f1.verts]
                proj2 = [(_dot(_sub(p, p0), u), _dot(_sub(p, p0), v)) for p in f2.verts]
                overlap_area = _convex_overlap_area_2d(proj1, proj2)
                if overlap_area <= area_eps:
                    continue

                if opp_facing:
                    flush_contacts += 1
                    continue

                key = (f1.cube_key, f1.face_name, f2.cube_key, f2.face_name, float(sc))
                if key in reported_pairs:
                    continue
                reported_pairs.add(key)
                z_fight_count += 1
                ax_name = _dominant_axis_name(f1.normal)
                suggested_delta = round(max(0.002, plane_eps * 2.0), 6)
                findings.append(
                    _finding(
                        "COPLANAR_Z_FIGHT",
                        "FAIL",
                        "geo",
                        f"{geo_id}:{f1.cube_key}.{f1.face_name} <-> {f2.cube_key}.{f2.face_name}",
                        (
                            f"Coplanar Z-fight ({dist:.6f} px <= {plane_eps}) between "
                            f"{f1.cube_key}.{f1.face_name} and {f2.cube_key}.{f2.face_name} "
                            f"on {ax_name}-plane (overlap area {overlap_area:.4f} px^2, scale={sc})."
                        ),
                        details={
                            "cube_a": f1.cube_key,
                            "face_a": f1.face_name,
                            "cube_b": f2.cube_key,
                            "face_b": f2.face_name,
                            "same_bone": f1.bone == f2.bone,
                            "axis": ax_name,
                            "normal": [round(x, 6) for x in f1.normal],
                            "plane_distance": round(dist, 6),
                            "overlap_area": round(overlap_area, 6),
                            "scale": float(sc),
                        },
                        suggested_fix={
                            "op": "offset_coplanar_face",
                            "args": {
                                "bone": f2.bone,
                                "cube_index": f2.cube_index,
                                "axis": ax_name,
                                "delta": suggested_delta,
                            },
                        },
                    )
                )

    return {
        "bones": len(bones),
        "cubes": cubes_scanned,
        "faces_compared": faces_compared,
        "flush_contacts": flush_contacts,
        "coplanar_z_fights": z_fight_count,
    }


# ---------------------------------------------------------------------------
# Molang auditing (render_controllers & animations)
# ---------------------------------------------------------------------------

def _iter_strings(obj: Any, path: str = "") -> Iterable[Tuple[str, str]]:
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            yield from _iter_strings(item, f"{path}[{i}]")
    elif isinstance(obj, dict):
        for k in sorted(obj):
            nxt = f"{path}.{k}" if path else str(k)
            yield from _iter_strings(obj[k], nxt)


def _check_balanced_parens(expr: str) -> bool:
    depth = 0
    in_quote = False
    for ch in expr:
        if ch == "'":
            in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
    return depth == 0 and not in_quote


def _audit_molang_expr(
    source: str,
    location: str,
    expr: str,
    findings: List[Dict[str, Any]],
) -> None:
    stripped = expr.strip()
    if not stripped:
        return

    # Deprecated / broken query references (exact match e.g. q.is_first_person).
    seen_dep: Set[str] = set()
    for match in _RE_DEPRECATED_QUERY.finditer(stripped):
        token = match.group(0)
        qname = match.group(1)
        if token in seen_dep:
            continue
        seen_dep.add(token)
        replacement = DEPRECATED_MOLANG_QUERIES[qname]
        findings.append(
            _finding(
                "DEPRECATED_MOLANG_QUERY",
                "WARN",
                source,
                location,
                f"Deprecated/broken Molang query '{token}' in '{stripped}'; use '{replacement}' instead.",
                details={"expression": stripped, "query": token, "replacement": replacement},
                suggested_fix={
                    "op": "replace_molang_query",
                    "old": token,
                    "new": replacement,
                },
            )
        )

    # Malformed query syntax checks.
    if _RE_TYPO_PREFIX.search(stripped):
        typo = _RE_TYPO_PREFIX.search(stripped).group(0)  # type: ignore[union-attr]
        findings.append(
            _finding(
                "MALFORMED_MOLANG_QUERY",
                "FAIL",
                source,
                location,
                f"Misspelled Molang prefix in '{typo}' within expression '{stripped}'.",
                details={"expression": stripped, "token": typo},
            )
        )
    if _RE_TRAILING_DOT.search(stripped):
        findings.append(
            _finding(
                "MALFORMED_MOLANG_QUERY",
                "FAIL",
                source,
                location,
                f"Trailing dot / missing identifier in Molang expression '{stripped}'.",
                details={"expression": stripped},
            )
        )
    if _RE_DOUBLE_DOT.search(stripped):
        findings.append(
            _finding(
                "MALFORMED_MOLANG_QUERY",
                "FAIL",
                source,
                location,
                f"Double dot syntax error in Molang expression '{stripped}'.",
                details={"expression": stripped},
            )
        )
    if _RE_SPACE_AFTER_DOT.search(stripped):
        findings.append(
            _finding(
                "MALFORMED_MOLANG_QUERY",
                "FAIL",
                source,
                location,
                f"Whitespace after namespace dot in Molang expression '{stripped}'.",
                details={"expression": stripped},
            )
        )
    if _RE_EMPTY_CALL_ARG.search(stripped):
        findings.append(
            _finding(
                "MALFORMED_MOLANG_QUERY",
                "FAIL",
                source,
                location,
                f"Malformed/empty argument list in Molang expression '{stripped}'.",
                details={"expression": stripped},
            )
        )
    if not _check_balanced_parens(stripped):
        findings.append(
            _finding(
                "MALFORMED_MOLANG_QUERY",
                "FAIL",
                source,
                location,
                f"Unbalanced parentheses or unclosed quote in Molang expression '{stripped}'.",
                details={"expression": stripped},
            )
        )


def _looks_like_molang(key_path: str, expr: str) -> bool:
    if _RE_MOLANG_HINT.search(expr):
        return True
    low = key_path.lower()
    if any(seg in low for seg in ("part_visibility", "uv_anim", "molang", "pre_animation", "animate")):
        return any(ch in expr for ch in ("(", ")", "?", ":", "!", ";", "'"))
    return False


def _audit_render_controllers_doc(
    doc: Dict[str, Any],
    label: str,
    findings: List[Dict[str, Any]],
) -> int:
    scanned = 0
    rcs = doc.get("render_controllers")
    if not isinstance(rcs, dict):
        findings.append(
            _finding(
                "INVALID_RENDER_CONTROLLER",
                "FAIL",
                "render_controller",
                label,
                f"Render controller file '{label}' is missing 'render_controllers' object.",
            )
        )
        return 0
    for path, val in _iter_strings(rcs, label):
        if not _looks_like_molang(path, val):
            continue
        scanned += 1
        _audit_molang_expr("render_controller", path, val, findings)
    return scanned


def _audit_animation_doc(
    doc: Dict[str, Any],
    label: str,
    findings: List[Dict[str, Any]],
) -> int:
    scanned = 0
    anims = doc.get("animations")
    if not isinstance(anims, dict):
        findings.append(
            _finding(
                "INVALID_ANIMATION",
                "FAIL",
                "animation",
                label,
                f"Animation file '{label}' is missing 'animations' object.",
            )
        )
        return 0
    for path, val in _iter_strings(anims, label):
        if not _looks_like_molang(path, val):
            continue
        scanned += 1
        _audit_molang_expr("animation", path, val, findings)
    return scanned


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def audit_documents(
    geo_doc: Dict[str, Any],
    *,
    render_controllers: Optional[Sequence[Tuple[str, Dict[str, Any]]]] = None,
    animations: Optional[Sequence[Tuple[str, Dict[str, Any]]]] = None,
    geo_label: str = "<memory>",
    plane_eps: float = 0.002,
    flush_eps: float = 0.0001,
    area_eps: float = 0.0001,
    normal_eps: float = 1e-3,
    scales: Sequence[float] = (1.0,),
    allow_flat_planes: bool = False,
) -> Dict[str, Any]:
    """Audit parsed Bedrock geometry (+ optional render controller / animation dicts)."""
    findings: List[Dict[str, Any]] = []
    totals = {
        "bones_scanned": 0,
        "cubes_scanned": 0,
        "faces_compared": 0,
        "flush_contacts": 0,
        "coplanar_z_fights": 0,
        "molang_expressions_scanned": 0,
    }

    geos = geo_doc.get("minecraft:geometry") if isinstance(geo_doc, dict) else None
    if not isinstance(geos, list) or not geos:
        findings.append(
            _finding(
                "INVALID_GEO_SCHEMA",
                "FAIL",
                "geo",
                geo_label,
                "Expected non-empty 'minecraft:geometry' list.",
            )
        )
    else:
        for idx, geo in enumerate(geos):
            if not isinstance(geo, dict):
                findings.append(
                    _finding(
                        "INVALID_GEO_SCHEMA",
                        "FAIL",
                        "geo",
                        f"{geo_label}[{idx}]",
                        "Geometry entry must be a JSON object.",
                    )
                )
                continue
            stats = _audit_geometry_entry(
                geo,
                idx,
                plane_eps=plane_eps,
                flush_eps=flush_eps,
                area_eps=area_eps,
                normal_eps=normal_eps,
                scales=scales,
                allow_flat_planes=allow_flat_planes,
                findings=findings,
            )
            totals["bones_scanned"] += stats["bones"]
            totals["cubes_scanned"] += stats["cubes"]
            totals["faces_compared"] += stats["faces_compared"]
            totals["flush_contacts"] += stats["flush_contacts"]
            totals["coplanar_z_fights"] += stats["coplanar_z_fights"]

    rc_labels: List[str] = []
    for label, doc in render_controllers or ():
        rc_labels.append(label)
        totals["molang_expressions_scanned"] += _audit_render_controllers_doc(doc, label, findings)

    anim_labels: List[str] = []
    for label, doc in animations or ():
        anim_labels.append(label)
        totals["molang_expressions_scanned"] += _audit_animation_doc(doc, label, findings)

    # Deterministic ordering: FAIL before WARN, then code, then location.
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

    # Map cleanly to bedrock_forge_2.render.DEFECT_CODES for downstream gating.
    if by_code.get("COPLANAR_Z_FIGHT"):
        defect_code = "COPLANAR_Z_FIGHT"
    elif by_code.get("BONE_PARENT_CYCLE") or by_code.get("ORPHAN_BONE_PARENT") or by_code.get("DETACHED_JOINT"):
        defect_code = "DETACHED_HIERARCHY"
    else:
        defect_code = "CLEAN"

    return {
        "schema": SCHEMA_VERSION,
        "status": status,
        "files": {
            "geo": geo_label,
            "render_controllers": rc_labels,
            "animations": anim_labels,
        },
        "parameters": {
            "plane_eps": float(plane_eps),
            "flush_eps": float(flush_eps),
            "area_eps": float(area_eps),
            "normal_eps": float(normal_eps),
            "scales": [float(s) for s in scales],
            "allow_flat_planes": bool(allow_flat_planes),
        },
        "summary": {
            "total_findings": len(findings),
            "fail_count": fail_count,
            "warn_count": warn_count,
            "by_code": dict(sorted(by_code.items())),
            "defect_code": defect_code,
            "primary_code": findings[0]["code"] if findings else "CLEAN",
            **totals,
        },
        "findings": findings,
    }


def _load_json(path: Path) -> Dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: top-level JSON value must be an object")
    return raw


def audit_files(
    geo_path: Path,
    *,
    render_controller_paths: Sequence[Path] = (),
    animation_paths: Sequence[Path] = (),
    plane_eps: float = 0.002,
    flush_eps: float = 0.0001,
    area_eps: float = 0.0001,
    normal_eps: float = 1e-3,
    scales: Sequence[float] = (1.0,),
    allow_flat_planes: bool = False,
) -> Dict[str, Any]:
    """Load JSON files from disk and return the structured audit report."""
    geo_doc = _load_json(geo_path)
    rcs = [(str(p), _load_json(p)) for p in render_controller_paths]
    anims = [(str(p), _load_json(p)) for p in animation_paths]
    return audit_documents(
        geo_doc,
        render_controllers=rcs,
        animations=anims,
        geo_label=str(geo_path),
        plane_eps=plane_eps,
        flush_eps=flush_eps,
        area_eps=area_eps,
        normal_eps=normal_eps,
        scales=scales,
        allow_flat_planes=allow_flat_planes,
    )


def _parse_scales(raw: str) -> List[float]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("scales must be a comma-separated list of positive numbers")
    out: List[float] = []
    for p in parts:
        val = float(p)
        if not math.isfinite(val) or val <= 0.0:
            raise argparse.ArgumentTypeError(f"invalid scale {p!r}; must be > 0")
        out.append(val)
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic Bedrock rig, coplanar Z-fight, and Molang pre-flight auditor (alpha)."
    )
    parser.add_argument("geo", type=Path, help="Path to Bedrock .geo.json file.")
    parser.add_argument(
        "--render-controller",
        dest="render_controllers",
        action="append",
        default=[],
        type=Path,
        help="Optional .render_controllers.json path (repeatable).",
    )
    parser.add_argument(
        "--animation",
        dest="animations",
        action="append",
        default=[],
        type=Path,
        help="Optional .animation.json path (repeatable).",
    )
    parser.add_argument("--plane-eps", type=float, default=0.002, help="Coplanar distance epsilon (default: 0.002).")
    parser.add_argument("--flush-eps", type=float, default=0.0001, help="Flush contact tolerance (default: 0.0001).")
    parser.add_argument("--area-eps", type=float, default=0.0001, help="Min overlap area in px^2 (default: 0.0001).")
    parser.add_argument("--scales", type=_parse_scales, default=[1.0], help="Comma-separated scales (default: 1.0).")
    parser.add_argument(
        "--allow-flat-planes",
        action="store_true",
        help="Allow single-axis zero-thickness flat plane cubes without failing ZERO_VOLUME_CUBE.",
    )
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report.")
    args = parser.parse_args(argv)

    try:
        report = audit_files(
            args.geo,
            render_controller_paths=args.render_controllers,
            animation_paths=args.animations,
            plane_eps=args.plane_eps,
            flush_eps=args.flush_eps,
            area_eps=args.area_eps,
            scales=args.scales,
            allow_flat_planes=args.allow_flat_planes,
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
