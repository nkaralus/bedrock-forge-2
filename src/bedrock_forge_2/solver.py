"""Relax-and-snap rig solver and multi-view triangulation (clean-room, pure Python)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import rig as rigmod
from . import spatial

METHODS = ("mtv", "xpbd")


def _boxes(rig: rigmod.CanonicalRig) -> Dict[str, spatial.Box]:
    return {p.id: rigmod.box_of(p) for p in rig.parts}


def _related(rig: rigmod.CanonicalRig, a: str, b: str) -> bool:
    parent = {p.id: p.parent for p in rig.parts}
    return b in spatial._ancestors(parent, a) or a in spatial._ancestors(parent, b)


def _depth(rig: rigmod.CanonicalRig, pid: str) -> int:
    parent = {p.id: p.parent for p in rig.parts}
    return len(spatial._ancestors(parent, pid))


def _mass(p: rigmod.Part) -> float:
    return p.size[0] * p.size[1] * p.size[2]


def _overlaps(rig: rigmod.CanonicalRig, clip_tol: float) -> List[Tuple[str, str, int, float]]:
    """Unrelated interpenetrations as (a, b, axis, signed push of b relative to a)."""
    boxes, out = _boxes(rig), []
    ids = [p.id for p in rig.parts]
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            if _related(rig, a, b):
                continue
            d = spatial.overlap_depths(boxes[a], boxes[b])
            if d is None or min(d) <= clip_tol:
                continue
            ax = d.index(min(d))
            ca, cb = (boxes[a][0][ax] + boxes[a][1][ax]) / 2, (boxes[b][0][ax] + boxes[b][1][ax]) / 2
            out.append((a, b, ax, min(d) * (1 if cb >= ca else -1)))
    return out


def relax_and_snap_rig(rig: rigmod.CanonicalRig, clip_tol: float = 0.05, gap_tol: float = 0.5, ground_max: float = 1.0,
                       iterations: int = 20, method: str = "mtv", compliance: float = 1e-3) -> Tuple[rigmod.CanonicalRig, Dict[str, Any]]:
    """Return (new rig, report); the input is never modified. 1) resolve interpenetration between unrelated parts
    (mtv: minimum translation vector on the shallowest axis; xpbd: mass-weighted position correction damped by
    compliance), moving the deeper-in-hierarchy part and its subtree and never a root that has a non-root partner;
    2) close small gaps (<= gap_tol) between a part and its parent; 3) snap the lowest point to y=0 when within
    ground_max. Iterations are bounded, so invalid input cannot loop forever."""
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}")
    if not (isinstance(iterations, int) and 1 <= iterations <= 200):
        raise ValueError("iterations must be an int within 1..200")
    for name, v in (("clip_tol", clip_tol), ("gap_tol", gap_tol), ("ground_max", ground_max)):
        if not (isinstance(v, (int, float)) and math.isfinite(v) and v >= 0):
            raise ValueError(f"{name} must be a finite number >= 0")
    cur = rig
    before = len(_overlaps(cur, clip_tol))
    used = 0
    for used in range(1, iterations + 1):
        hits = _overlaps(cur, clip_tol)
        if not hits:
            used -= 1
            break
        a, b, ax, push = hits[0]
        da, db = _depth(cur, a), _depth(cur, b)
        mover, sign = (b, 1) if db >= da else (a, -1)
        if method == "mtv":
            amount = abs(push) + 1e-6
        else:
            parts = {p.id: p for p in cur.parts}
            wa, wb = (0.0 if da == 0 else 1 / _mass(parts[a])), (0.0 if db == 0 else 1 / _mass(parts[b]))
            w_m = wb if mover == b else wa
            denom = wa + wb + compliance
            amount = abs(push) * (w_m / denom if denom else 1.0) + 1e-6
        delta = [0.0, 0.0, 0.0]
        delta[ax] = amount * sign * (1 if push >= 0 else -1)
        cur = rigmod.shifted(cur, rigmod.subtree(cur, mover), delta)
    after = len(_overlaps(cur, clip_tol))
    snapped = 0
    for p in list(cur.parts):
        if p.parent is None:
            continue
        pb, cb = rigmod.box_of(next(x for x in cur.parts if x.id == p.parent)), rigmod.box_of(p)
        gap = spatial.box_gap(pb, cb)
        if 0 < gap <= gap_tol:
            move = [0.0, 0.0, 0.0]
            for i in range(3):
                move[i] = (pb[1][i] - cb[0][i]) if cb[0][i] > pb[1][i] else ((pb[0][i] - cb[1][i]) if cb[1][i] < pb[0][i] else 0.0)
            cur = rigmod.shifted(cur, rigmod.subtree(cur, p.id), move)
            snapped += 1
    ground = 0.0
    low = min(p.min[1] for p in cur.parts)
    if 0 < abs(low) <= ground_max:
        ground = -low
        cur = rigmod.shifted(cur, [p.id for p in cur.parts], [0.0, ground, 0.0])
    doc = rigmod.dump_rig(cur)
    doc["revision"] = rig.revision + 1
    out = rigmod.load_rig(doc)
    return out, {"method": method, "iterations_used": used, "overlaps_before": before, "overlaps_after": after,
                 "converged": after == 0, "gaps_snapped": snapped, "ground_shift": round(ground, 6)}


# ------------------------------------------------------------------ triangulation

VIEWS = ("front", "right", "top")


def _axis_estimates(view: str, u: float, v: float, lo: Sequence[float], hi: Sequence[float]) -> Dict[str, float]:
    """Image (u right, v down, both 0..1) to world axes. Cameras: front sits at -Z looking +Z (image right = -X);
    right sits at +X looking -X (image right = -Z); top looks down with the model front at the image top."""
    if view == "front":
        return {"x": hi[0] - u * (hi[0] - lo[0]), "y": hi[1] - v * (hi[1] - lo[1])}
    if view == "right":
        return {"z": hi[2] - u * (hi[2] - lo[2]), "y": hi[1] - v * (hi[1] - lo[1])}
    return {"x": lo[0] + u * (hi[0] - lo[0]), "z": lo[2] + v * (hi[2] - lo[2])}


def triangulate_rig(keypoints: Mapping[str, Mapping[str, Sequence[float]]], bounds: Sequence[Sequence[float]],
                    priors: Optional[Mapping[str, Sequence[float]]] = None) -> Dict[str, Dict[str, Any]]:
    """keypoints[name][view] = (u, v, visibility 0..1) with view in front/right/top; bounds = (min, max) world box.
    Each axis is the visibility-weighted mean of the views that observe it; an axis nobody observes falls back to
    priors[name]. A point with neither views nor priors for some axis is unresolved (fail closed, no guessing)."""
    if not (isinstance(bounds, (list, tuple)) and len(bounds) == 2):
        raise ValueError("bounds must be (min, max)")
    lo, hi = rigmod._vec3(list(bounds[0]), "bounds min"), rigmod._vec3(list(bounds[1]), "bounds max")
    if any(hi[i] <= lo[i] for i in range(3)):
        raise ValueError("bounds must have positive extent on every axis")
    out: Dict[str, Dict[str, Any]] = {}
    for name, views in keypoints.items():
        if not isinstance(views, Mapping):
            raise ValueError(f"keypoints[{name!r}] must map view -> (u, v, visibility)")
        prior = priors.get(name) if priors else None
        if prior is not None:
            prior = rigmod._vec3(list(prior), f"prior for {name!r}")
        acc: Dict[str, List[Tuple[float, float]]] = {"x": [], "y": [], "z": []}
        used: List[str] = []
        for view, data in views.items():
            if view not in VIEWS:
                raise ValueError(f"unknown view {view!r}; use {VIEWS}")
            if not (isinstance(data, (list, tuple)) and len(data) == 3 and all(isinstance(x, (int, float)) for x in data)):
                continue  # missing/invalid view data is skipped, never guessed
            u, v, vis = (float(x) for x in data)
            if not (0 <= u <= 1 and 0 <= v <= 1) or vis <= 0:
                continue
            used.append(view)
            for axis, value in _axis_estimates(view, u, v, lo, hi).items():
                acc[axis].append((value, min(vis, 1.0)))
        pos, conf, from_prior = [], [], []
        for i, axis in enumerate("xyz"):
            if acc[axis]:
                wsum = sum(w for _, w in acc[axis])
                pos.append(sum(x * w for x, w in acc[axis]) / wsum)
                conf.append(min(1.0, wsum))
            elif prior is not None:
                pos.append(prior[i])
                conf.append(0.0)
                from_prior.append(axis)
            else:
                pos = []
                break
        if not pos:
            out[name] = {"resolved": False, "views_used": used}
            continue
        out[name] = {"resolved": True, "position": [rigmod._r(p) for p in pos],
                     "confidence": round(sum(conf) / 3, 6), "views_used": used, "axes_from_prior": from_prior}
    return out
