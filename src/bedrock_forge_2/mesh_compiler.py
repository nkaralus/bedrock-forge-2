"""Phase 2 parametric mesh ops: ``studio_build`` ``op="mesh_*"`` on a ``src/models/<model>.geo.json`` document.

Pure CPU, deterministic, no models. Every op takes a high-level spec (bounds, segment counts, a side suffix, a texture
size) and does the multi-cube arithmetic itself, so an LLM never hand-calculates origins, pivots or UV offsets.

  mesh_mirror         ``*_left`` <-> ``*_right`` across the X axis (origins, pivots, rotations, joint limits; every mirrored cube
                      gets its own fresh box UV, ``mirror: true`` only with ``uv_flip``).
  mesh_extrude_taper  a chain of tapered / bent bones (tail, horn, limb, wing finger) along one axis.
  mesh_bevel_chamfer  a stepped, chamfered hull or armour plate from width / height / depth / chamfer_size.
  mesh_auto_uv        shelf-packed box-UV atlas for every cube (no UV_OUT_OF_BOUNDS, no UV_OVERLAP).

Every op ends in the same audit (raise = nothing is written by the studio / bus):
  * COPLANAR_Z_FIGHT   new cubes keep >= 0.002 px of plane separation from every other cube
  * DETACHED_HIERARCHY a new bone's pivot must meet its parent (kinematic audit, 0.5 px tolerance)
  * UV_OUT_OF_BOUNDS / UV_OVERLAP over the whole model
  * geometry.validate (bounds, floating parts) as compile_geo applies it
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import geometry, joint_limits, spatial

MESH_OPS = ("mesh_mirror", "mesh_extrude_taper", "mesh_bevel_chamfer", "mesh_auto_uv")
COPLANAR_EPSILON = 0.005  # 5x above Bedrock's 0.001 z-fighting threshold
MIN_SEP = COPLANAR_EPSILON
NUDGE = COPLANAR_EPSILON
UV_MARGIN = 1             # strict 1 px safety margin inside [0, tw - 1] x [0, th - 1]
UV_MAX = 2048
MAX_SEGMENTS = 16
MAX_STEPS = 4
FORMAT_VERSION = "1.12.0"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SIDE = re.compile(r"(^|_)(left|right)(?=_\d+$|$)")
CURVES = ("linear", "ease_in", "ease_out", "smooth")

Cube = Dict[str, Any]
Ref = Tuple[str, int]  # (bone name, cube index)


class MeshError(ValueError):
    """A mesh op refused. ``code`` is the stable fault code (COPLANAR_Z_FIGHT, DETACHED_HIERARCHY, UV_OUT_OF_BOUNDS ...)."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ helpers

def _r(v: float) -> float:
    return round(float(v), 4) + 0.0


def _vec(raw: Any, what: str, default: Optional[Sequence[float]] = None) -> List[float]:
    if raw is None and default is not None:
        return [float(x) for x in default]
    if not (isinstance(raw, (list, tuple)) and len(raw) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                                   and math.isfinite(x) for x in raw)):
        raise MeshError("H_PARAM", f"{what} must be 3 finite numbers")
    return [float(x) for x in raw]


def _pos(raw: Any, what: str, lo: float = 0.0, hi: float = 768.0) -> float:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or not math.isfinite(raw) or not lo < raw <= hi:
        raise MeshError("H_PARAM", f"{what} must be a number in ({lo}, {hi}], got {raw!r}")
    return float(raw)


def _int(raw: Any, what: str, lo: int, hi: int, default: int) -> int:
    v = default if raw is None else raw
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise MeshError("H_PARAM", f"{what} must be an integer in [{lo}, {hi}], got {v!r}")
    return v


def _bone_name(raw: Any, what: str) -> str:
    if not isinstance(raw, str) or not _NAME.fullmatch(raw):
        raise MeshError("H_PARAM", f"{what} must be a snake_case ASCII bone name, got {raw!r}")
    return raw


def _allow(spec: Dict[str, Any], allowed: Set[str], op: str) -> None:
    extra = sorted(set(spec) - allowed)
    if extra:
        raise MeshError("H_PARAM", f"{op}: unknown spec keys {extra}; allowed {sorted(allowed)}")


def new_model(name: str) -> Dict[str, Any]:
    return {"format_version": FORMAT_VERSION, "minecraft:geometry": [{
        "description": {"identifier": f"geometry.{name}", "texture_width": 16, "texture_height": 16}, "bones": []}]}


def geo_of(doc: Dict[str, Any]) -> Dict[str, Any]:
    geos = doc.get("minecraft:geometry")
    if not isinstance(geos, list) or len(geos) != 1 or not isinstance(geos[0], dict):
        raise MeshError("H_PARAM", "model must hold exactly one entry in 'minecraft:geometry'")
    return geos[0]


def _bones(geo: Dict[str, Any]) -> List[Dict[str, Any]]:
    return geo.setdefault("bones", [])


def _by_name(geo: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {b["name"]: b for b in _bones(geo) if isinstance(b.get("name"), str)}


def _tex(geo: Dict[str, Any]) -> Tuple[int, int]:
    d = geo.setdefault("description", {})
    return int(d.get("texture_width") or 16), int(d.get("texture_height") or 16)


def _set_tex(geo: Dict[str, Any], tw: int, th: int) -> None:
    d = geo.setdefault("description", {})
    d["texture_width"], d["texture_height"] = int(tw), int(th)


def swap_side(name: str) -> Optional[str]:
    """``arm_left`` -> ``arm_right``, ``wing_left_2`` -> ``wing_right_2``; None when the name has no side token."""
    m = _SIDE.search(name)
    if not m:
        return None
    other = "right" if m.group(2) == "left" else "left"
    return name[:m.start(2)] + other + name[m.end(2):]


# ------------------------------------------------------------------ UV allocation

def uv_size(c: Cube) -> Tuple[int, int]:
    """Box-UV footprint reserved for a cube (ceil-based, so it always covers geometry's truncated rectangle)."""
    sx, sy, sz = c["size"]
    return 2 * (math.ceil(sx) + math.ceil(sz)), math.ceil(sy) + math.ceil(sz)


def _rects_of(c: Cube) -> List[Tuple[int, int, int, int]]:
    uv = c.get("uv")
    if isinstance(uv, list) and len(uv) == 2 and all(isinstance(x, int) for x in uv):
        w, h = uv_size(c)
        return [(uv[0], uv[1], uv[0] + w, uv[1] + h)]
    if isinstance(uv, dict):  # per-face UV: every face is an obstacle
        out = []
        for face in uv.values():
            if isinstance(face, dict) and isinstance(face.get("uv"), list) and isinstance(face.get("uv_size"), list):
                u, v = face["uv"][0], face["uv"][1]
                su, sv = face["uv_size"][0], face["uv_size"][1]
                out.append((int(min(u, u + su)), int(min(v, v + sv)), int(math.ceil(max(u, u + su))), int(math.ceil(max(v, v + sv)))))
        return out
    return []


def _hit(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _find_slot(w: int, h: int, tw: int, th: int, obstacles: List[Tuple[int, int, int, int]], margin: int = UV_MARGIN) -> Optional[Tuple[int, int]]:
    """Lowest, then leftmost free position for a w x h rectangle with a 1 px safety margin."""
    if w + 2 * margin > tw or h + 2 * margin > th:
        return None
    xs = sorted({margin} | {r[2] for r in obstacles if r[2] + w <= tw - margin})
    ys = sorted({margin} | {r[3] for r in obstacles if r[3] + h <= th - margin})
    for y in ys:
        if y + h > th - margin:
            continue
        for x in xs:
            if x + w > tw - margin:
                continue
            cand = (x, y, x + w, y + h)
            if not any(_hit(cand, o) for o in obstacles):
                return x, y
    return None


def allocate_uv(geo: Dict[str, Any], new: Sequence[Cube], *, fixed: bool = False) -> int:
    """Give every cube in ``new`` a box-UV slot that collides with nothing already in the model. The texture grows
    (height, then width, powers of two) when needed unless ``fixed``. Returns the number of cubes placed."""
    tw, th = _tex(geo)
    new_ids = {id(c) for c in new}
    obstacles = [r for _b, c in geometry.cubes_of(geo) if id(c) not in new_ids for r in _rects_of(c)]
    order = sorted(range(len(new)), key=lambda i: (-uv_size(new[i])[1], -uv_size(new[i])[0], i))
    for i in order:
        c = new[i]
        w, h = uv_size(c)
        while True:
            slot = _find_slot(w, h, tw, th, obstacles)
            if slot is not None:
                break
            if fixed:
                raise MeshError("UV_OUT_OF_BOUNDS", f"cube {w}x{h} does not fit the fixed {tw}x{th} texture")
            if th <= tw and th < UV_MAX:
                th *= 2
            elif tw < UV_MAX:
                tw *= 2
            elif th < UV_MAX:
                th *= 2
            else:
                raise MeshError("UV_OUT_OF_BOUNDS", f"cubes do not fit a {UV_MAX}x{UV_MAX} texture; reduce size or segments")
        c["uv"] = [slot[0], slot[1]]
        obstacles.append((slot[0], slot[1], slot[0] + w, slot[1] + h))
    _set_tex(geo, tw, th)
    return len(new)


def _shelf(
    sizes: List[Tuple[int, int]],
    tw: int,
    th: Optional[int],
    margin: int = UV_MARGIN,
) -> Optional[Tuple[List[Tuple[int, int]], int]]:
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i][1], -sizes[i][0], i))
    x = margin
    y = margin
    shelf = 0
    pos: Dict[int, Tuple[int, int]] = {}
    max_x = tw - margin
    for i in order:
        sw, sh = sizes[i]
        if margin + sw > max_x:
            return None
        if x + sw > max_x:
            x, y, shelf = margin, y + shelf, 0
        pos[i] = (x, y)
        x += sw
        shelf = max(shelf, sh)
    used = y + shelf + margin
    if th is not None and used > th:
        return None
    return [pos[i] for i in range(len(sizes))], used


def _scale_uv_islands_to_fit(
    sizes: List[Tuple[int, int]],
    tw: int,
    th: int,
    margin: int = UV_MARGIN,
) -> Optional[Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]]:
    """Proportionally downscale UV island sizes so all islands fit inside [margin, tw - margin] x [margin, th - margin]."""
    usable_w = max(1, tw - 2 * margin)
    usable_h = max(1, th - 2 * margin)
    total_area = sum(w * h for w, h in sizes)
    if total_area <= 0:
        return None
    scale = min(1.0, math.sqrt((usable_w * usable_h * 0.85) / total_area))
    for _ in range(16):
        scaled = [(max(1, int(math.floor(w * scale))), max(1, int(math.floor(h * scale)))) for w, h in sizes]
        packed = _shelf(scaled, tw, th, margin=margin)
        if packed is not None:
            return packed[0], scaled
        scale *= 0.85
    return None


def repack_uv(
    geo: Dict[str, Any],
    texture_width: Optional[int] = None,
    texture_height: Optional[int] = None,
    *,
    auto_scale: bool = False,
) -> Tuple[int, int, int, bool]:
    """Re-allocate every box UV in the model with a 1 px safety margin inside [0, tw-1] x [0, th-1]."""
    cubes = [c for _b, c in geometry.cubes_of(geo)]
    for _b, c in geometry.cubes_of(geo):
        if isinstance(c.get("uv"), dict):
            raise MeshError("H_PARAM", "mesh_auto_uv only manages box UV; a cube uses per-face UV")
    if not cubes:
        raise MeshError("H_PARAM", "model has no cubes to pack")
    sizes = [uv_size(c) for c in cubes]
    best: Optional[Tuple[int, int, int, List[Tuple[int, int]]]] = None
    if texture_width is not None and texture_height is not None:
        packed = _shelf(sizes, texture_width, texture_height, margin=UV_MARGIN)
        if packed is None and auto_scale:
            res = _scale_uv_islands_to_fit(sizes, texture_width, texture_height, margin=UV_MARGIN)
            if res is not None:
                positions, scaled_sizes = res
                for c, pos, (sw, sh) in zip(cubes, positions, scaled_sizes):
                    u0, v0 = pos
                    c["uv"] = {
                        face: {"uv": [u0, v0], "uv_size": [sw, sh]}
                        for face in ("north", "east", "south", "west", "up", "down")
                    }
                _set_tex(geo, texture_width, texture_height)
                return len(cubes), texture_width, texture_height, True
        if packed is None:
            raise MeshError("UV_OUT_OF_BOUNDS", f"{len(cubes)} cubes do not fit a fixed {texture_width}x{texture_height} texture")
        best = (0, texture_width, texture_height, packed[0])
    else:
        widths = [texture_width] if texture_width else [16, 32, 64, 128, 256, 512, 1024, 2048]
        for w in widths:
            packed = _shelf(sizes, w, None, margin=UV_MARGIN)
            if packed is None:
                continue
            h = texture_height or 16
            while h < packed[1]:
                h *= 2
            if h > UV_MAX:
                continue
            if best is None or w * h < best[0]:
                best = (w * h, w, h, packed[0])
        if best is None:
            res = _scale_uv_islands_to_fit(sizes, UV_MAX, UV_MAX, margin=UV_MARGIN)
            if res is None:
                raise MeshError("UV_OUT_OF_BOUNDS", f"{len(cubes)} cubes do not fit a {UV_MAX}x{UV_MAX} texture")
            positions, scaled_sizes = res
            for c, pos, (sw, sh) in zip(cubes, positions, scaled_sizes):
                u0, v0 = pos
                c["uv"] = {
                    face: {"uv": [u0, v0], "uv_size": [sw, sh]}
                    for face in ("north", "east", "south", "west", "up", "down")
                }
            _set_tex(geo, UV_MAX, UV_MAX)
            return len(cubes), UV_MAX, UV_MAX, True
    for c, p in zip(cubes, best[3]):
        c["uv"] = [p[0], p[1]]
    _set_tex(geo, best[1], best[2])
    return len(cubes), best[1], best[2], False


def uv_audit(geo: Dict[str, Any]) -> List[str]:
    """UV_OUT_OF_BOUNDS / UV_OVERLAP findings over every box-UV cube (same rectangles geometry.validate uses)."""
    tw, th = _tex(geo)
    rects: List[Tuple[str, Tuple[int, int, int, int]]] = []
    out: List[str] = []
    for bname, c in geometry.cubes_of(geo):
        uv = c.get("uv")
        if not (isinstance(uv, list) and len(uv) == 2 and all(isinstance(x, int) for x in uv)):
            if uv is None:
                out.append(f"UV_OUT_OF_BOUNDS: {bname}: cube has no box UV")
            continue
        r = geometry._uv_rect(c)
        if r[0] < 0 or r[1] < 0 or r[2] > tw or r[3] > th:
            out.append(f"UV_OUT_OF_BOUNDS: {bname}: UV box {r} leaves the {tw}x{th} texture")
        rects.append((bname, r))
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if _hit(rects[i][1], rects[j][1]):
                out.append(f"UV_OVERLAP: {rects[i][0]} {rects[i][1]} overlaps {rects[j][0]} {rects[j][1]}")
    return out[:20]


# ------------------------------------------------------------------ coplanar separation

def _refs_of(geo: Dict[str, Any], cubes: Sequence[Cube]) -> Set[Ref]:
    ids = {id(c) for c in cubes}
    return {(b["name"], i) for b in _bones(geo) for i, c in enumerate(b.get("cubes", [])) if id(c) in ids}


def _all_cubes(geo: Dict[str, Any]) -> List[Tuple[Ref, Cube]]:
    return [((b["name"], i), c) for b in _bones(geo) for i, c in enumerate(b.get("cubes", []))]


def _plane_hit(a: Cube, b: Cube, same_bone: bool) -> Optional[Tuple[int, float, int]]:
    """(axis, plane distance, which face of ``a``: 0 = lower, 1 = upper) for the first face pair closer than MIN_SEP."""
    o1, s1, o2, s2 = a["origin"], a["size"], b["origin"], b["size"]
    m1 = [o1[k] + s1[k] for k in range(3)]
    m2 = [o2[k] + s2[k] for k in range(3)]
    for ax in range(3):
        other = [k for k in range(3) if k != ax]
        if not all(min(m1[k], m2[k]) - max(o1[k], o2[k]) > 0.0004 for k in other):
            continue
        for fa, f1 in enumerate((o1[ax], m1[ax])):
            for f2 in (o2[ax], m2[ax]):
                d = abs(f1 - f2)
                if d < MIN_SEP and (d > 0.0 or not same_bone):
                    return ax, d, fa
    return None


def settle_coplanar_logged(geo: Dict[str, Any], new: Sequence[Cube]) -> Tuple[int, List[Dict[str, Any]]]:
    """Grow the clashing face of a new cube outward by COPLANAR_EPSILON (0.005) until every distinct face plane is
    >= COPLANAR_EPSILON from other cubes' planes. Returns (nudge_count, clamp_log)."""
    new_ids = {id(c) for c in new}
    nudges = 0
    clamp_log: List[Dict[str, Any]] = []
    for _ in range(32):
        moved = False
        everything = _all_cubes(geo)
        for ref_a, ca in everything:
            if id(ca) not in new_ids:
                continue
            for ref_b, cb in everything:
                if cb is ca:
                    continue
                if id(cb) in new_ids and ref_b < ref_a:
                    continue  # each new/new pair once
                hit = _plane_hit(ca, cb, ref_a[0] == ref_b[0])
                if hit is None:
                    continue
                ax, dist, face = hit
                if face == 0:
                    ca["origin"][ax] = _r(ca["origin"][ax] - NUDGE)
                ca["size"][ax] = _r(ca["size"][ax] + NUDGE)
                nudges += 1
                clamp_log.append({
                    "bone": ref_a[0],
                    "cube_index": ref_a[1],
                    "against_bone": ref_b[0],
                    "against_cube_index": ref_b[1],
                    "axis": "xyz"[ax],
                    "face": "min" if face == 0 else "max",
                    "measured_gap": round(dist, 6),
                    "nudge": NUDGE,
                })
                moved = True
        if not moved:
            return nudges, clamp_log
    raise MeshError("COPLANAR_Z_FIGHT", f"could not reach {COPLANAR_EPSILON} px plane separation in 32 passes; change the spec")


def settle_coplanar(geo: Dict[str, Any], new: Sequence[Cube]) -> int:
    nudges, _ = settle_coplanar_logged(geo, new)
    return nudges


def settle_all_coplanar(doc: Dict[str, Any]) -> Tuple[int, List[Dict[str, Any]]]:
    """Run deterministic COPLANAR_EPSILON auto-nudge across all cubes in a compiled .geo.json document."""
    geo = geo_of(doc)
    all_c = [c for _ref, c in _all_cubes(geo)]
    return settle_coplanar_logged(geo, all_c)


MIN_CUBE_DIM = 0.005


def normalize_compiled_skeleton(doc: Dict[str, Any], kind: str = "entity") -> Dict[str, Any]:
    """Normalize pivots, non-zero cube sizes, root-chain connectivity, and joint_limits in a compiled .geo.json."""
    geo = geo_of(doc)
    bones = _bones(geo)
    by_name = {b.get("name"): b for b in bones if isinstance(b.get("name"), str)}
    pivots_fixed = 0
    cubes_clamped = 0
    limits_normalized = 0

    # Verify parent connectivity and detect cycles in the bone hierarchy
    for b in bones:
        bname = b.get("name")
        parent = b.get("parent")
        if parent is not None:
            if parent not in by_name:
                raise MeshError("DETACHED_HIERARCHY", f"bone {bname!r} references missing parent {parent!r}")
            seen = {bname}
            cur = parent
            while cur is not None:
                if cur in seen:
                    raise MeshError("DETACHED_HIERARCHY", f"bone hierarchy cycle detected at {cur!r}")
                seen.add(cur)
                cur = by_name[cur].get("parent") if cur in by_name else None

        # Normalize pivot to finite 3-float vector
        piv = b.get("pivot")
        if not (isinstance(piv, list) and len(piv) == 3 and all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in piv)):
            cubes = b.get("cubes") or []
            if cubes and isinstance(cubes[0].get("origin"), list) and isinstance(cubes[0].get("size"), list):
                o0, s0 = cubes[0]["origin"], cubes[0]["size"]
                b["pivot"] = [_r(float(o0[k]) + float(s0[k]) * 0.5) for k in range(3)]
            else:
                b["pivot"] = [0.0, 0.0, 0.0]
            pivots_fixed += 1

        # Enforce strict non-zero cube sizes (>= MIN_CUBE_DIM)
        for c in b.get("cubes") or []:
            sz = c.get("size")
            if isinstance(sz, list) and len(sz) == 3:
                new_sz = list(sz)
                changed = False
                for k in range(3):
                    val = float(sz[k])
                    if not math.isfinite(val) or val < MIN_CUBE_DIM:
                        new_sz[k] = MIN_CUBE_DIM
                        changed = True
                if changed:
                    c["size"] = new_sz
                    cubes_clamped += 1

        # Normalize explicit joint_limits if present
        if "joint_limits" in b and b["joint_limits"] is not None:
            b["joint_limits"] = joint_limits.resolve(b["joint_limits"], source="compiled")
            limits_normalized += 1

    return {
        "bones": len(bones),
        "pivots_fixed": pivots_fixed,
        "cubes_clamped": cubes_clamped,
        "limits_normalized": limits_normalized,
        "kind": kind,
    }


def clamp_render_box(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure visible_bounds_width/height/offset enclose all cubes (including rotated world corners, VIEWPORT_BOUNDS_CLIP-safe)."""
    geo = geo_of(doc)
    world_rows = [(b, c, pts) for b, c, pts in geometry.cube_world_corners(geo) if pts]
    if not world_rows:
        return {"clamped": False}
    clip = geometry.inspect_viewport_bounds_clip(doc, scale=1.0)
    if clip is None:
        return {"clamped": False}
    aabbs = [geometry.aabb_of_corners(pts) for _b, _c, pts in world_rows]
    mins = [min(b[k] for b in aabbs) for k in range(3)]
    maxs = [max(b[k + 3] for b in aabbs) for k in range(3)]
    cx = (mins[0] + maxs[0]) * 0.5
    cy = (mins[1] + maxs[1]) * 0.5
    cz = (mins[2] + maxs[2]) * 0.5
    span_x = maxs[0] - mins[0]
    span_y = maxs[1] - mins[1]
    span_z = maxs[2] - mins[2]
    req_w = round(max(1.0, math.ceil((max(span_x, span_z) + 2.0) / 16.0 * 4.0) / 4.0), 4)
    req_h = round(max(1.0, math.ceil((span_y + 2.0) / 16.0 * 4.0) / 4.0), 4)
    desc = geo.setdefault("description", {})
    desc["visible_bounds_width"] = req_w
    desc["visible_bounds_height"] = req_h
    desc["visible_bounds_offset"] = [round(cx / 16.0, 4), round(cy / 16.0, 4), round(cz / 16.0, 4)]
    return {
        "clamped": True,
        "visible_bounds_width": req_w,
        "visible_bounds_height": req_h,
        "visible_bounds_offset": desc["visible_bounds_offset"],
    }


def coplanar_audit(geo: Dict[str, Any], new: Sequence[Cube]) -> List[str]:
    new_ids = {id(c) for c in new}
    out = []
    everything = _all_cubes(geo)
    for ref_a, ca in everything:
        if id(ca) not in new_ids:
            continue
        for ref_b, cb in everything:
            if cb is not ca and (id(cb) not in new_ids or ref_b > ref_a):
                hit = _plane_hit(ca, cb, ref_a[0] == ref_b[0])
                if hit:
                    out.append(f"COPLANAR_Z_FIGHT: {ref_a[0]}[{ref_a[1]}] vs {ref_b[0]}[{ref_b[1]}] {'xyz'[hit[0]]}-plane {hit[1]:.4f} px apart")
    return out[:20]


# ------------------------------------------------------------------ shared finish + verify

def finish(doc: Dict[str, Any], new: Sequence[Cube], *, joint_tolerance: float = 0.5) -> Dict[str, Any]:
    """Settle planes, allocate UVs for new cubes, then run the full audit; raise MeshError on any fault."""
    geo = geo_of(doc)
    nudges, clamp_log = settle_coplanar_logged(geo, new)
    placed = allocate_uv(geo, [c for c in new if "uv" not in c])
    rb = clamp_render_box(doc)
    problems = coplanar_audit(geo, new) + uv_audit(geo)
    rep = geometry.validate(doc, "entity")
    problems += [f"MODEL_INVALID: {e}" for e in rep.errors]
    kin = spatial.rig_kinematic_audit(doc, joint_tolerance=joint_tolerance, use_default_limits=False)
    for e in kin["errors"]:
        problems.append(("DETACHED_HIERARCHY: " if "joint not attached" in e or "parent" in e or "root" in e else "KINEMATIC: ") + e)
    if problems:
        raise MeshError(problems[0].split(":", 1)[0], "; ".join(problems[:5]))
    tw, th = _tex(geo)
    return {"cubes": rep.cubes, "bounds": rep.bounds, "texture": [tw, th], "uv_allocated": placed,
            "coplanar_nudges": nudges, "coplanar_clamps": clamp_log, "render_box_clamped": rb["clamped"],
            "warnings": rep.warnings[:5]}


def _insert_bone(geo: Dict[str, Any], bone: Dict[str, Any]) -> None:
    if bone["name"] in _by_name(geo):
        raise MeshError("H_PARAM", f"bone {bone['name']!r} already exists")
    _bones(geo).append(bone)


def _check_parent(geo: Dict[str, Any], parent: Optional[str]) -> None:
    if parent is not None and parent not in _by_name(geo):
        raise MeshError("DETACHED_HIERARCHY", f"parent bone {parent!r} does not exist in the model")


def _bone_dict(name: str, parent: Optional[str], pivot: Sequence[float], rotation: Sequence[float], limits: Optional[Dict[str, Any]],
               cubes: List[Cube]) -> Dict[str, Any]:
    b: Dict[str, Any] = {"name": name}
    if parent:
        b["parent"] = parent
    b["pivot"] = [_r(v) for v in pivot]
    if any(abs(v) > 1e-9 for v in rotation):
        b["rotation"] = [_r(v) for v in rotation]
    if limits is not None:
        b["joint_limits"] = limits
    b["cubes"] = cubes
    return b


def _limits_spec(raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    try:
        joint_limits.resolve(raw)
    except ValueError as e:
        raise MeshError("H_PARAM", str(e)) from e
    return copy.deepcopy(raw)


# ------------------------------------------------------------------ mesh_mirror

MIRROR_KEYS = {"model", "bones", "side", "about", "overwrite", "uv_flip"}


def mesh_mirror(doc: Optional[Dict[str, Any]], spec: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    _allow(spec, MIRROR_KEYS, "mesh_mirror")
    if doc is None:
        raise MeshError("H_PARAM", "mesh_mirror needs an existing model; build bones with mesh_extrude_taper / mesh_bevel_chamfer first")
    doc = copy.deepcopy(doc)
    geo = geo_of(doc)
    by = _by_name(geo)
    about = float(spec.get("about", 0.0))
    overwrite = bool(spec.get("overwrite", False))
    uv_flip = bool(spec.get("uv_flip", False))
    names, side = spec.get("bones"), spec.get("side")
    if (names is None) == (side is None):
        raise MeshError("H_PARAM", "give exactly one of spec.bones (list of bone names) or spec.side ('left' | 'right')")
    if side is not None:
        if side not in ("left", "right"):
            raise MeshError("H_PARAM", "spec.side must be 'left' or 'right'")
        sources = [b["name"] for b in _bones(geo) if (m := _SIDE.search(b["name"])) and m.group(2) == side]
    else:
        if not isinstance(names, list) or not names:
            raise MeshError("H_PARAM", "spec.bones must be a non-empty list of bone names")
        sources = [_bone_name(n, "spec.bones[]") for n in names]
    if not sources:
        raise MeshError("H_PARAM", "no bone with a _left / _right suffix to mirror")
    for n in sources:
        if n not in by:
            raise MeshError("H_PARAM", f"bone {n!r} does not exist")
        if swap_side(n) is None:
            raise MeshError("H_PARAM", f"bone {n!r} has no _left / _right token; centre bones are not mirrored")
    pending = [n for n in sorted(set(sources), key=lambda n: [b["name"] for b in _bones(geo)].index(n))]
    created: List[str] = []
    new_cubes: List[Cube] = []
    while pending:
        progressed = False
        for n in list(pending):
            src = by[n]
            target = swap_side(n)
            parent = src.get("parent")
            if parent is not None and swap_side(parent) is not None:
                mp = swap_side(parent)
                if mp not in _by_name(geo):
                    if parent in pending:
                        continue  # its mirror is created first
                    raise MeshError("DETACHED_HIERARCHY", f"parent {parent!r} of {n!r} has no mirrored counterpart {mp!r}")
                parent = mp
            if target in _by_name(geo):
                if not overwrite:
                    raise MeshError("MIRROR_TARGET_EXISTS", f"{target!r} already exists (pass overwrite=true to replace it)")
                geo["bones"] = [b for b in _bones(geo) if b["name"] != target]
            rot = _vec(src.get("rotation"), "rotation", (0, 0, 0))
            piv = _vec(src.get("pivot"), f"{n}.pivot")
            cubes: List[Cube] = []
            for c in src.get("cubes", []):
                nc: Cube = {k: copy.deepcopy(v) for k, v in c.items() if k not in ("origin", "pivot", "rotation", "uv", "mirror")}
                o, s = c["origin"], c["size"]
                nc["origin"] = [_r(2 * about - (o[0] + s[0])), _r(o[1]), _r(o[2])]
                nc["size"] = list(s)
                if isinstance(c.get("pivot"), list):
                    nc["pivot"] = [_r(2 * about - c["pivot"][0]), _r(c["pivot"][1]), _r(c["pivot"][2])]
                if isinstance(c.get("rotation"), list):
                    cr = c["rotation"]
                    nc["rotation"] = [_r(cr[0]), _r(-cr[1]), _r(-cr[2])]
                flipped = (not c.get("mirror", False)) if uv_flip else bool(c.get("mirror", False))
                if flipped:
                    nc["mirror"] = True   # opt-in only: Battery D flags mirror=true on left/right bones (MIRROR_INFLATE_TRAP)
                cubes.append(nc)
            lim = joint_limits.mirror_x(src["joint_limits"]) if isinstance(src.get("joint_limits"), dict) else None
            nb = _bone_dict(target, parent, [2 * about - piv[0], piv[1], piv[2]], [rot[0], -rot[1], -rot[2]], lim, cubes)
            for k, v in src.items():
                if k in ("inflate", "reset", "neverRender", "material"):
                    nb[k] = copy.deepcopy(v)
            # keep the original's position in the file order: right after the source bone
            idx = [b["name"] for b in _bones(geo)].index(n) + 1
            _bones(geo).insert(idx, nb)
            created.append(target)
            new_cubes += cubes
            pending.remove(n)
            progressed = True
        if not progressed:
            raise MeshError("DETACHED_HIERARCHY", f"cannot order mirrored bones {pending}: their parents are not mirrored")
    out = finish(doc, new_cubes)
    return doc, {"op": "mesh_mirror", "bones_added": created, "cubes_added": len(new_cubes), **out}


# ------------------------------------------------------------------ mesh_extrude_taper

EXTRUDE_KEYS = {"model", "bone", "parent", "start", "axis", "length", "segments", "start_size", "end_size", "taper_curve",
                "bend_deg", "bend_axis", "overlap", "joint_limits", "joint_tolerance"}


def _curve(kind: Any, t: float) -> float:
    if isinstance(kind, (int, float)) and not isinstance(kind, bool):
        if kind <= 0:
            raise MeshError("H_PARAM", "numeric taper_curve (exponent) must be > 0")
        return t ** float(kind)
    if kind in (None, "linear"):
        return t
    if kind == "ease_in":
        return t * t
    if kind == "ease_out":
        return 1 - (1 - t) ** 2
    if kind == "smooth":
        return t * t * (3 - 2 * t)
    raise MeshError("H_PARAM", f"taper_curve must be one of {list(CURVES)} or a positive exponent, got {kind!r}")


def _section(raw: Any, what: str) -> List[float]:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return [_pos(raw, what, 0.0, 256.0)] * 2
    if isinstance(raw, list) and len(raw) == 2:
        return [_pos(raw[0], what + "[0]", 0.0, 256.0), _pos(raw[1], what + "[1]", 0.0, 256.0)]
    raise MeshError("H_PARAM", f"{what} must be a size or [a, b] for the two axes perpendicular to the chain")


def mesh_extrude_taper(doc: Optional[Dict[str, Any]], spec: Dict[str, Any], model: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    _allow(spec, EXTRUDE_KEYS, "mesh_extrude_taper")
    doc = copy.deepcopy(doc) if doc is not None else new_model(model)
    geo = geo_of(doc)
    base = _bone_name(spec.get("bone"), "spec.bone")
    parent = spec.get("parent")
    if parent is not None:
        parent = _bone_name(parent, "spec.parent")
    _check_parent(geo, parent)
    if parent is None and _bones(geo):
        raise MeshError("DETACHED_HIERARCHY", "spec.parent is required when the model already has bones")
    axis_s = spec.get("axis", "+y")
    if axis_s not in ("+x", "-x", "+y", "-y", "+z", "-z"):
        raise MeshError("H_PARAM", "axis must be one of +x -x +y -y +z -z")
    sign, ai = (1.0 if axis_s[0] == "+" else -1.0), "xyz".index(axis_s[1])
    perp = [k for k in range(3) if k != ai]
    n = _int(spec.get("segments"), "segments", 1, MAX_SEGMENTS, 4)
    length = _pos(spec.get("length"), "length", 0.0, 512.0)
    start_sec = _section(spec.get("start_size"), "start_size")
    end_sec = _section(spec.get("end_size", spec.get("start_size")), "end_size")
    if spec.get("start") is not None:
        start = _vec(spec.get("start"), "start")
    elif parent is not None:
        start = _vec(_by_name(geo)[parent].get("pivot"), "parent pivot")
    else:
        start = [0.0, 0.0, 0.0]
    bend = float(spec.get("bend_deg", 0.0))
    if not math.isfinite(bend) or abs(bend) > 720:
        raise MeshError("H_PARAM", "bend_deg must be within +-720")
    bend_default = {0: "z", 1: "x", 2: "x"}[ai]
    bend_axis = spec.get("bend_axis", bend_default)
    if bend_axis not in ("x", "y", "z"):
        raise MeshError("H_PARAM", "bend_axis must be x, y or z")
    if bend and "xyz".index(bend_axis) == ai:
        raise MeshError("H_PARAM", "bend_axis must differ from the chain axis (that would twist, not bend)")
    seg_len = length / n
    ov = _pos(spec.get("overlap", 0.5), "overlap", 0.0, 64.0)
    ov = min(ov, seg_len * 0.5)
    limits = _limits_spec(spec.get("joint_limits")) or {"role": "limb"}
    shrink = -1.0 if end_sec[0] + end_sec[1] <= start_sec[0] + start_sec[1] else 1.0
    new_cubes: List[Cube] = []
    names: List[str] = []
    prev = parent
    for i in range(n):
        t = i / (n - 1) if n > 1 else 0.0
        k = _curve(spec.get("taper_curve"), t)
        sec = []
        for d in range(2):
            v = start_sec[d] + (end_sec[d] - start_sec[d]) * k + shrink * i * 0.004  # >= 0.004 px steps keep side planes apart
            sec.append(max(0.01, v))
        s_i = start[ai] + sign * seg_len * i
        ext = seg_len + (ov if i < n - 1 else 0.0)
        lo_ax = s_i if sign > 0 else s_i - ext
        origin = [0.0, 0.0, 0.0]
        size = [0.0, 0.0, 0.0]
        origin[ai], size[ai] = lo_ax, ext
        for d, pk in enumerate(perp):
            origin[pk], size[pk] = start[pk] - sec[d] / 2, sec[d]
        cube: Cube = {"origin": [_r(v) for v in origin], "size": [_r(v) for v in size]}
        pivot = list(start)
        pivot[ai] = s_i
        rot = [0.0, 0.0, 0.0]
        if bend:
            rot["xyz".index(bend_axis)] = bend / n
        name = f"{base}_{i + 1}"
        _insert_bone(geo, _bone_dict(name, prev, pivot, rot, copy.deepcopy(limits), [cube]))
        new_cubes.append(cube)
        names.append(name)
        prev = name
    out = finish(doc, new_cubes, joint_tolerance=float(spec.get("joint_tolerance", 0.5)))
    return doc, {"op": "mesh_extrude_taper", "bones_added": names, "cubes_added": len(new_cubes), "axis": axis_s,
                 "segment_length": _r(seg_len), "tip_section": [_r(v) for v in sec], **out}


# ------------------------------------------------------------------ mesh_bevel_chamfer

BEVEL_KEYS = {"model", "bone", "parent", "origin", "width", "height", "depth", "chamfer_size", "chamfer_steps", "edges", "pivot",
              "rotation", "joint_limits", "joint_tolerance"}
Rect = Tuple[float, float, float, float]  # x, z, w, d


def _strips(x0: float, z0: float, w: float, d: float, c: float, n: int) -> List[Rect]:
    """Non-overlapping footprint rectangles of a w x d plan whose four corners are cut in an n-step staircase of
    total depth c (left and right column groups, then the full-depth centre)."""
    if c <= 0:
        return [(x0, z0, w, d)]
    t = c / n
    out: List[Rect] = []
    for k in range(n):
        inset = c * (n - k) / n
        out.append((x0 + k * t, z0 + inset, t, d - 2 * inset))
        out.append((x0 + w - (k + 1) * t, z0 + inset, t, d - 2 * inset))
    out.append((x0 + c, z0, w - 2 * c, d))
    return out


def _clip(r: Rect, x0: float, z0: float, x1: float, z1: float) -> Optional[Rect]:
    a, b = max(r[0], x0), max(r[1], z0)
    c, d = min(r[0] + r[2], x1), min(r[1] + r[3], z1)
    return (a, b, c - a, d - b) if c - a > 1e-6 and d - b > 1e-6 else None


def mesh_bevel_chamfer(doc: Optional[Dict[str, Any]], spec: Dict[str, Any], model: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    _allow(spec, BEVEL_KEYS, "mesh_bevel_chamfer")
    doc = copy.deepcopy(doc) if doc is not None else new_model(model)
    geo = geo_of(doc)
    name = _bone_name(spec.get("bone"), "spec.bone")
    parent = spec.get("parent")
    if parent is not None:
        parent = _bone_name(parent, "spec.parent")
    _check_parent(geo, parent)
    if parent is None and _bones(geo):
        raise MeshError("DETACHED_HIERARCHY", "spec.parent is required when the model already has bones")
    w = _pos(spec.get("width"), "width", 0.0, 512.0)
    h = _pos(spec.get("height"), "height", 0.0, 512.0)
    d = _pos(spec.get("depth"), "depth", 0.0, 512.0)
    c = spec.get("chamfer_size", 0)
    if not isinstance(c, (int, float)) or isinstance(c, bool) or not math.isfinite(c) or c < 0:
        raise MeshError("H_PARAM", "chamfer_size must be a number >= 0")
    c = float(c)
    n = _int(spec.get("chamfer_steps"), "chamfer_steps", 1, MAX_STEPS, 1)
    edges = spec.get("edges", "vertical")
    if edges not in ("vertical", "all"):
        raise MeshError("H_PARAM", "edges must be 'vertical' (corner posts cut) or 'all' (top and bottom stepped as well)")
    if c > 0:
        if 2 * c >= min(w, d):
            raise MeshError("H_PARAM", f"chamfer_size {c} must stay below half of width/depth ({min(w, d) / 2})")
        if edges == "all" and 2 * c >= h:
            raise MeshError("H_PARAM", f"chamfer_size {c} must stay below half of height ({h / 2}) for edges='all'")
        if c / n < 0.25:
            raise MeshError("H_PARAM", "each chamfer step must be >= 0.25 px; lower chamfer_steps")
    origin = _vec(spec.get("origin"), "origin", (-w / 2, 0.0, -d / 2))
    pivot = _vec(spec.get("pivot"), "pivot", (origin[0] + w / 2, origin[1] + h / 2, origin[2] + d / 2))
    rot = _vec(spec.get("rotation"), "rotation", (0, 0, 0))
    x0, y0, z0 = origin
    foot = _strips(x0, z0, w, d, c, n)
    layers: List[Tuple[float, float, float]] = []  # (y, height, inset)
    if c > 0 and edges == "all":
        t = c / n
        for j in range(n, 0, -1):
            layers.append((y0 + (n - j) * t, t, j * t))
        layers.append((y0 + c, h - 2 * c, 0.0))
        for j in range(1, n + 1):
            layers.append((y0 + h - c + (j - 1) * t, t, j * t))
    else:
        layers.append((y0, h, 0.0))
    cubes: List[Cube] = []
    for y, hh, inset in layers:
        for r in foot:
            rr = _clip(r, x0 + inset, z0 + inset, x0 + w - inset, z0 + d - inset) if inset else r
            if rr is None:
                continue
            cubes.append({"origin": [_r(rr[0]), _r(y), _r(rr[1])], "size": [_r(rr[2]), _r(hh), _r(rr[3])]})
    cubes = [cu for cu in cubes if min(cu["size"]) > 0]
    _insert_bone(geo, _bone_dict(name, parent, pivot, rot, _limits_spec(spec.get("joint_limits")), cubes))
    out = finish(doc, cubes, joint_tolerance=float(spec.get("joint_tolerance", 0.5)))
    return doc, {"op": "mesh_bevel_chamfer", "bones_added": [name], "cubes_added": len(cubes), "chamfer_size": c, "chamfer_steps": n,
                 "edges": edges, **out}


# ------------------------------------------------------------------ mesh_auto_uv

AUTO_UV_KEYS = {"model", "texture_width", "texture_height", "mode"}


def mesh_auto_uv(doc: Optional[Dict[str, Any]], spec: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    _allow(spec, AUTO_UV_KEYS, "mesh_auto_uv")
    if doc is None:
        raise MeshError("H_PARAM", "mesh_auto_uv needs an existing model")
    doc = copy.deepcopy(doc)
    geo = geo_of(doc)
    tw = _int(spec["texture_width"], "texture_width", 16, UV_MAX, 16) if spec.get("texture_width") is not None else None
    th = _int(spec["texture_height"], "texture_height", 16, UV_MAX, 16) if spec.get("texture_height") is not None else None
    mode = spec.get("mode", "repack")
    if mode not in ("repack", "fill"):
        raise MeshError("H_PARAM", "mode must be 'repack' (re-allocate every cube) or 'fill' (place only cubes without a valid UV)")
    auto_scale = bool(spec.get("auto_scale", False))
    scaled_used = False
    if mode == "repack":
        count, tw2, th2, scaled_used = repack_uv(geo, tw, th, auto_scale=auto_scale)
    else:
        if tw and th:
            _set_tex(geo, tw, th)
        unplaced = [c for _b, c in geometry.cubes_of(geo) if "uv" not in c]
        count = allocate_uv(geo, unplaced, fixed=bool(tw and th))
        tw2, th2 = _tex(geo)
    rb = clamp_render_box(doc)
    problems = uv_audit(geo)
    rep = geometry.validate(doc, "entity")
    problems += [f"MODEL_INVALID: {e}" for e in rep.errors if not e.startswith("UV box")]
    if problems:
        raise MeshError(problems[0].split(":", 1)[0], "; ".join(problems[:5]))
    return doc, {"op": "mesh_auto_uv", "mode": mode, "cubes_placed": count, "texture": [tw2, th2], "cubes": rep.cubes,
                 "uv_out_of_bounds": 0, "uv_overlap": 0, "uv_margin_px": UV_MARGIN,
                 "uv_scaled": scaled_used, "render_box_clamped": rb["clamped"]}


# ------------------------------------------------------------------ dispatch

def run(op: str, doc: Optional[Dict[str, Any]], spec: Dict[str, Any], model: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    if op == "mesh_mirror":
        return mesh_mirror(doc, spec)
    if op == "mesh_extrude_taper":
        return mesh_extrude_taper(doc, spec, model)
    if op == "mesh_bevel_chamfer":
        return mesh_bevel_chamfer(doc, spec, model)
    if op == "mesh_auto_uv":
        return mesh_auto_uv(doc, spec)
    raise MeshError("H_PARAM", f"unknown mesh op {op!r}; use one of {list(MESH_OPS)}")
