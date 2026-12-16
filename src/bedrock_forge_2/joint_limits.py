"""Explicit joint-limit metadata for articulated rigs.

A bone may carry ``"joint_limits": {"role": ..., "axes": [...], "min": [x, y, z], "max": [x, y, z]}`` in its
``.geo.json`` entry, or a project may list them in ``FORGE_RULES.json`` under ``"joint_limits"`` (bone name or
fnmatch pattern -> the same object). Pose fuzzing (``scripts/issue_hunter.py`` Battery A) sweeps each declared joint
only through its own envelope, so a valid mechanical joint (a hinge, a limited limb, a free rotor) cannot trip
``POSE_FUZZ_FAIL`` for a rotation it was never meant to make.

Roles
- ``hinge``      one axis (default x), -5..150 deg
- ``limb``       all three axes, +-90 / +-45 / +-90 deg
- ``free_rotor`` one axis (default y), -180..180 deg (wheels, rotors, turrets)
- ``fixed``      no rotation at all
"""
from __future__ import annotations

import fnmatch
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROLES = ("hinge", "limb", "free_rotor", "fixed")
AXES = "xyz"
_ROLE_DEFAULT_AXES: Dict[str, List[str]] = {"hinge": ["x"], "limb": ["x", "y", "z"], "free_rotor": ["y"], "fixed": []}
# default per-axis range (degrees) of a declared axis; "limb" differs per axis, the others use one range
_ROLE_RANGE: Dict[str, Dict[str, Tuple[float, float]]] = {
    "hinge": {a: (-5.0, 150.0) for a in AXES},
    "limb": {"x": (-90.0, 90.0), "y": (-45.0, 45.0), "z": (-90.0, 90.0)},
    "free_rotor": {a: (-180.0, 180.0) for a in AXES},
    "fixed": {a: (0.0, 0.0) for a in AXES},
}
_SWEEP_ANGLES = (-180, -135, -90, -45, 0, 45, 90, 135, 180)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def resolve(raw: Any, *, source: str = "explicit") -> Dict[str, Any]:
    """Validate raw joint-limit metadata and return the full envelope ``{role, axes, min, max, explicit}``."""
    if not isinstance(raw, dict):
        raise ValueError("joint_limits must be an object")
    role = raw.get("role", "limb")
    if role not in ROLES:
        raise ValueError(f"joint_limits.role must be one of {list(ROLES)}, got {role!r}")
    axes = raw.get("axes", _ROLE_DEFAULT_AXES[role])
    if not isinstance(axes, list) or any(a not in tuple(AXES) for a in axes) or len(set(axes)) != len(axes):
        raise ValueError("joint_limits.axes must be a list of unique 'x' / 'y' / 'z'")
    if role == "fixed":
        axes = []
    lo = [_ROLE_RANGE[role][a][0] if a in axes else 0.0 for a in AXES]
    hi = [_ROLE_RANGE[role][a][1] if a in axes else 0.0 for a in AXES]
    for key, arr in (("min", lo), ("max", hi)):
        val = raw.get(key)
        if val is None:
            continue
        if not (isinstance(val, list) and len(val) == 3 and all(_is_num(x) for x in val)):
            raise ValueError(f"joint_limits.{key} must be 3 finite numbers [x, y, z]")
        arr[:] = [float(x) for x in val]
    for i, a in enumerate(AXES):
        if a not in axes:
            # an undeclared axis cannot rotate, whatever min/max say
            lo[i] = hi[i] = 0.0
        elif lo[i] > hi[i]:
            raise ValueError(f"joint_limits.min[{a}] {lo[i]} exceeds max[{a}] {hi[i]}")
    return {"role": role, "axes": list(axes), "min": lo, "max": hi, "explicit": source == "explicit", "source": source}


def mirror_x(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Joint limits of the X-mirrored bone: rotation about y and z flips sign (x is unchanged)."""
    out = dict(raw)
    lo = [float(v) for v in raw.get("min", [])] if isinstance(raw.get("min"), list) else None
    hi = [float(v) for v in raw.get("max", [])] if isinstance(raw.get("max"), list) else None
    if lo is not None and hi is not None and len(lo) == 3 and len(hi) == 3:
        out["min"] = [lo[0], -hi[1] + 0.0, -hi[2] + 0.0]
        out["max"] = [hi[0], -lo[1] + 0.0, -lo[2] + 0.0]
    return out


def load_rules(project_root: Path) -> Dict[str, Any]:
    """The ``joint_limits`` map of ``<project>/FORGE_RULES.json`` ({} when absent or malformed)."""
    p = Path(project_root) / "FORGE_RULES.json"
    if not p.is_file():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    jl = doc.get("joint_limits") if isinstance(doc, dict) else None
    return jl if isinstance(jl, dict) else {}


def limits_for_bone(bone: Dict[str, Any], rules: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Explicit limits (bone metadata first, then FORGE_RULES by exact name, then fnmatch pattern), else None."""
    raw = bone.get("joint_limits")
    if raw is None and rules:
        name = str(bone.get("name") or "")
        raw = rules.get(name)
        if raw is None:
            for pat in sorted(rules):
                if any(ch in pat for ch in "*?[") and fnmatch.fnmatchcase(name, pat):
                    raw = rules[pat]
                    break
    if raw is None:
        return None
    try:
        return resolve(raw)
    except ValueError:
        return None


def sweep_rotations(lim: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Poses that stay inside the envelope: each active axis alone at {min, 0, max} plus the standard 45-deg steps in
    range, then the all-axes-at-min and all-axes-at-max corners. Each item: ``{"rotation": [x, y, z], "angle": a}``."""
    out: List[Dict[str, Any]] = []
    seen = set()

    def add(rot: List[float], angle: float) -> None:
        key = tuple(round(v, 6) for v in rot)
        if key not in seen:
            seen.add(key)
            out.append({"rotation": [float(v) + 0.0 for v in rot], "angle": angle})

    for i, a in enumerate(AXES):
        if a not in lim["axes"]:
            continue
        lo, hi = lim["min"][i], lim["max"][i]
        angles = sorted({lo, hi, 0.0} | {float(v) for v in _SWEEP_ANGLES if lo <= v <= hi})
        for ang in angles:
            rot = [0.0, 0.0, 0.0]
            rot[i] = ang
            add(rot, ang)
    active = [i for i, a in enumerate(AXES) if a in lim["axes"]]
    if len(active) > 1:
        for edge in ("min", "max"):
            rot = [0.0, 0.0, 0.0]
            for i in active:
                rot[i] = lim[edge][i]
            add(rot, max(rot, key=abs))
    return out
