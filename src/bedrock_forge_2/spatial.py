"""Pure-CPU spatial invariants (clean-room): contact graph, rig kinematic audit, residual invariance guard."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import rig as rigmod

Box = Tuple[List[float], List[float]]


# ------------------------------------------------------------------ contact graph

def _box(p: Dict[str, Any]) -> Box:
    mn, sz = p["min"], p["size"]
    if len(mn) != 3 or len(sz) != 3 or any(not math.isfinite(x) for x in list(mn) + list(sz)):
        raise ValueError(f"part {p.get('id')!r}: min/size must be 3 finite numbers")
    return list(mn), [mn[i] + sz[i] for i in range(3)]


def box_gap(a: Box, b: Box) -> float:
    """Euclidean distance between two boxes; 0 when they touch or overlap."""
    return math.sqrt(sum(max(a[0][i] - b[1][i], b[0][i] - a[1][i], 0.0) ** 2 for i in range(3)))


def overlap_depths(a: Box, b: Box) -> Optional[List[float]]:
    """Per-axis penetration depths when the boxes interpenetrate on every axis, else None."""
    d = [min(a[1][i], b[1][i]) - max(a[0][i], b[0][i]) for i in range(3)]
    return d if all(x > 0 for x in d) else None


def _ancestors(parent: Dict[str, Optional[str]], pid: str) -> Set[str]:
    out: Set[str] = set()
    cur = parent.get(pid)
    while cur is not None and cur not in out:
        out.add(cur)
        cur = parent.get(cur)
    return out


def _allowed(allow: Sequence[Any], x: str, y: str) -> bool:
    for entry in allow or []:
        pair = entry.split("|") if isinstance(entry, str) else list(entry)
        if len(pair) != 2:
            continue
        pa, pb = str(pair[0]), str(pair[1])
        if (fnmatch.fnmatchcase(x, pa) and fnmatch.fnmatchcase(y, pb)) or \
                (fnmatch.fnmatchcase(x, pb) and fnmatch.fnmatchcase(y, pa)):
            return True
    return False


def contact_graph_audit(parts: Sequence[Dict[str, Any]], gap_threshold: float = 0.01, overlap_tolerance: float = 0.01,
                        roots: Optional[Iterable[str]] = None, allow_overlap: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
    """ok only when every part is reachable from a root through contacts (gap <= gap_threshold) and no unrelated
    parts interpenetrate deeper than overlap_tolerance. Overlaps between an ancestor and its descendant are
    hierarchy-aware and allowed (counted as nested_overlaps_ok); allow_overlap takes 'a|b' or [a, b] globs."""
    if gap_threshold < 0 or overlap_tolerance < 0:
        raise ValueError("gap_threshold and overlap_tolerance must be >= 0")
    ids = [p["id"] for p in parts]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate part ids")
    boxes = {p["id"]: _box(p) for p in parts}
    parent = {p["id"]: p.get("parent") for p in parts}
    root_ids = list(roots) if roots else [i for i in ids if parent[i] is None]
    unknown = [r for r in root_ids if r not in boxes]
    if unknown:
        raise ValueError(f"unknown roots {unknown}")
    adj: Dict[str, Set[str]] = {i: set() for i in ids}
    penetrations: List[Dict[str, Any]] = []
    allowlisted: List[List[str]] = []
    nested = 0
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            if box_gap(boxes[a], boxes[b]) <= gap_threshold:
                adj[a].add(b)
                adj[b].add(a)
            depths = overlap_depths(boxes[a], boxes[b])
            if depths is None or min(depths) <= overlap_tolerance:
                continue
            if b in _ancestors(parent, a) or a in _ancestors(parent, b):
                nested += 1
            elif _allowed(allow_overlap or [], a, b):
                allowlisted.append([a, b])
            else:
                penetrations.append({"parts": [a, b], "depth": round(min(depths), 6)})
    seen: Set[str] = set()
    stack = list(root_ids)
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(adj[cur] - seen)
    floating = sorted(set(ids) - seen)
    return {"ok": not floating and not penetrations, "floating": floating, "penetrations": penetrations,
            "allowlisted_overlaps": allowlisted, "nested_overlaps_ok": nested, "parts": len(ids)}


def contact_graph_of_rig(rig: rigmod.CanonicalRig, **kw: Any) -> Dict[str, Any]:
    return contact_graph_audit([{"id": p.id, "parent": p.parent, "min": p.min, "size": p.size} for p in rig.parts], **kw)


# ------------------------------------------------------------------ kinematic audit

_HINGE = ("knee", "elbow", "shin", "forearm", "calf")
Quat = Tuple[float, float, float, float]


def default_limits(bone: str) -> Dict[str, List[float]]:
    name = bone.lower()
    if any(h in name for h in _HINGE):
        return {"min": [-5.0, -10.0, -10.0], "max": [150.0, 10.0, 10.0]}
    if "head" in name:
        return {"min": [-90.0, -90.0, -45.0], "max": [90.0, 90.0, 45.0]}
    return {"min": [-180.0] * 3, "max": [180.0] * 3}


def euler_to_quat(rot: Sequence[float]) -> Quat:
    """XYZ-order Euler degrees to a unit quaternion (w, x, y, z)."""
    rx, ry, rz = (math.radians(a) / 2 for a in rot)
    cx, sx, cy, sy, cz, sz = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    return (cx * cy * cz + sx * sy * sz, sx * cy * cz - cx * sy * sz, cx * sy * cz + sx * cy * sz, cx * cy * sz - sx * sy * cz)


def swing_twist(q: Quat, axis: Sequence[float] = (0.0, 1.0, 0.0)) -> Tuple[float, float]:
    """(swing_deg, twist_deg) of unit quaternion q about axis: q = swing * twist."""
    n = math.sqrt(sum(a * a for a in axis)) or 1.0
    ax = [a / n for a in axis]
    w, x, y, z = q
    proj = x * ax[0] + y * ax[1] + z * ax[2]
    norm = math.hypot(w, proj)
    if norm < 1e-12:  # 180 degrees of pure swing
        return 180.0, 0.0
    tw, tp = w / norm, proj / norm
    twist = math.degrees(2 * math.atan2(tp, tw))
    if twist > 180:
        twist -= 360
    elif twist < -180:
        twist += 360
    # swing = q * conj(twist); its scalar part is w*tw + proj*tp
    sw_w = w * tw + proj * tp
    swing = math.degrees(2 * math.acos(max(-1.0, min(1.0, abs(sw_w)))))
    return round(swing, 6), round(twist, 6)


def _geo_of(model: Dict[str, Any]) -> Dict[str, Any]:
    if "minecraft:geometry" in model:
        geos = model["minecraft:geometry"]
        if not isinstance(geos, list) or len(geos) != 1:
            raise ValueError("expected exactly one entry in 'minecraft:geometry'")
        return geos[0]
    return model


def _finite3(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)


def rig_kinematic_audit(geo: Dict[str, Any], limits: Optional[Dict[str, Dict[str, Any]]] = None,
                        poses: Optional[Dict[str, Sequence[float]]] = None, joint_tolerance: float = 0.5,
                        use_default_limits: bool = True) -> Dict[str, Any]:
    """Audit a .geo.json: unique bone names, valid acyclic parents with reachable roots, explicit pivots, finite
    non-zero cubes, attached joints (child pivot meets the parent within joint_tolerance) and pose limits
    (per-axis Euler range plus optional swing_max/twist_max about the bone's Y axis)."""
    g = _geo_of(geo)
    errors: List[str] = []
    bones = g.get("bones", [])
    names = [b.get("name") for b in bones]
    for n in sorted({n for n in names if names.count(n) > 1}):
        errors.append(f"duplicate bone name {n!r}")
    by = {b["name"]: b for b in bones if isinstance(b.get("name"), str)}
    boxes: Dict[str, Optional[Box]] = {}
    for name, b in by.items():
        if not _finite3(b.get("pivot")):
            errors.append(f"{name}: missing or invalid pivot")
        los, his = [], []
        for c in b.get("cubes", []):
            if not (_finite3(c.get("origin")) and _finite3(c.get("size"))) or min(c["size"]) < 0 or max(c["size"]) == 0:
                errors.append(f"{name}: invalid cube origin/size")
                continue
            los.append(c["origin"])
            his.append([c["origin"][i] + c["size"][i] for i in range(3)])
        boxes[name] = ([min(v[i] for v in los) for i in range(3)], [max(v[i] for v in his) for i in range(3)]) if los else None
        if b.get("cubes") and boxes[name] is None:
            errors.append(f"{name}: no valid cube bounds")
    parent = {n: b.get("parent") for n, b in by.items()}
    for n, p in parent.items():
        if p is not None and p not in by:
            errors.append(f"{n}: parent {p!r} does not exist")
    for n in by:
        seen, cur = set(), n
        while cur in parent and parent[cur] is not None:
            if cur in seen:
                errors.append(f"parent cycle through {n!r}")
                break
            seen.add(cur)
            cur = parent[cur]
    roots = [n for n, p in parent.items() if p is None]
    if by and not roots:
        errors.append("no root bone (every bone has a parent)")
    for n, p in parent.items():
        pb, cb, piv = boxes.get(p) if p else None, boxes.get(n), by[n].get("pivot")
        if p is None or pb is None or not _finite3(piv):
            continue
        near = box_gap((list(piv), list(piv)), pb)
        inside_own = cb is not None and box_gap((list(piv), list(piv)), cb) <= joint_tolerance
        if near > joint_tolerance and not (inside_own and box_gap(cb, pb) <= joint_tolerance):
            errors.append(f"{n}: joint not attached to parent {p!r} (pivot is {near:.3f} px away)")
    checks = 0
    for bone, rot in (poses or {}).items():
        if bone not in by:
            errors.append(f"pose references unknown bone {bone!r}")
            continue
        if not _finite3(list(rot)):
            errors.append(f"pose for {bone!r} must be 3 finite numbers")
            continue
        lim = (limits or {}).get(bone) or (default_limits(bone) if use_default_limits else None)
        if lim is None:
            continue
        for ax, a in enumerate("xyz"):
            checks += 1
            if not lim["min"][ax] <= rot[ax] <= lim["max"][ax]:
                errors.append(f"{bone}: {a} rotation {rot[ax]} outside [{lim['min'][ax]}, {lim['max'][ax]}]")
        sw, tw = swing_twist(euler_to_quat(rot))
        if "swing_max" in lim and sw > lim["swing_max"]:
            errors.append(f"{bone}: swing {sw:.1f} exceeds {lim['swing_max']}")
        if "twist_max" in lim and abs(tw) > lim["twist_max"]:
            errors.append(f"{bone}: twist {tw:.1f} exceeds {lim['twist_max']}")
    return {"ok": not errors, "errors": errors, "bones": len(by), "pose_checks": checks}


# ------------------------------------------------------------------ residual invariance

def _canon(v: Any, nd: int = 6) -> Any:
    if isinstance(v, float):
        return round(v, nd) + 0.0
    if isinstance(v, dict):
        return {k: _canon(x, nd) for k, x in sorted(v.items())}
    if isinstance(v, (list, tuple)):
        return [_canon(x, nd) for x in v]
    return v


def snapshot_rig(rig: rigmod.CanonicalRig) -> Dict[str, Any]:
    d = rigmod.dump_rig(rig)
    entries: Dict[str, Any] = {f"part:{p['id']}": _canon(p) for p in d["parts"]}
    entries.update({f"mp:{m['name']}": _canon(m) for m in d["motion_points"]})
    entries["meta"] = {"mesh_mode": d["mesh_mode"], "animations": _canon(d["animations"])}
    digest = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()
    return {"kind": "rig", "schema": 1, "entries": entries, "digest": digest}


def _num_diff(a: Any, b: Any) -> float:
    if isinstance(a, bool) or isinstance(b, bool) or not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
        if isinstance(a, dict) and isinstance(b, dict):
            keys = set(a) | set(b)
            return max([_num_diff(a.get(k), b.get(k)) for k in keys] or [0.0])
        if isinstance(a, list) and isinstance(b, list):
            return float("inf") if len(a) != len(b) else max([_num_diff(x, y) for x, y in zip(a, b)] or [0.0])
        return 0.0 if a == b else float("inf")
    return abs(a - b)


def residual_invariance_guard(before: Dict[str, Any], after: Dict[str, Any], modified: Optional[Iterable[str]] = None,
                              tolerance: float = 1e-6, allow_added: Optional[Iterable[str]] = None,
                              allow_removed: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Residual is zero when only entries named in `modified` differ (beyond tolerance); additions/removals outside
    the domain must be allowed explicitly. Snapshots must share kind and schema."""
    for s in (before, after):
        if not isinstance(s, dict) or "entries" not in s or "kind" not in s or "schema" not in s:
            raise ValueError("invalid snapshot")
    if before["kind"] != after["kind"] or before["schema"] != after["schema"]:
        raise ValueError(f"snapshot kinds differ: {before['kind']!r}/{before['schema']} vs {after['kind']!r}/{after['schema']}")
    dom, add_ok, rem_ok = set(modified or []), set(allow_added or []), set(allow_removed or [])
    b, a = before["entries"], after["entries"]
    drift, added, removed = [], [], []
    for k in sorted(set(a) - set(b)):
        if k not in add_ok and k not in dom:
            added.append(k)
    for k in sorted(set(b) - set(a)):
        if k not in rem_ok and k not in dom:
            removed.append(k)
    for k in sorted(set(a) & set(b)):
        if k not in dom and _num_diff(b[k], a[k]) > tolerance:
            drift.append(k)
    return {"ok": not (drift or added or removed), "residual": len(drift) + len(added) + len(removed),
            "drift": drift, "unexpected_added": added, "unexpected_removed": removed, "domain": sorted(dom)}
