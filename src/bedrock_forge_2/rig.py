"""Canonical rig schema, parametric templates, motion points and the atomic patch engine (clean-room).

Contracts come from approved RAG 2 patterns: CanonicalRig, MotionPoint, place_motion_points, apply_patch,
apply_ops/update_part/mirror/translate. Coordinates are Bedrock model-space pixels (+X east, +Y up, +Z south;
a model's FRONT faces -Z). A part is a parametric box (min corner + size), never a raw cube list.
"""
from __future__ import annotations

import copy
import json
import math
import re
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

Vec3 = List[float]
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
MAX_EXTENT = 512.0
POINT_KINDS = ("joint", "anchor", "seat", "grip", "attack")


class RigError(ValueError):
    """The rig violates a CanonicalRig invariant."""


class PatchError(RigError):
    """A patch failed; the input rig is untouched and no output exists."""


def _vec3(v: Any, what: str) -> List[float]:
    if not (isinstance(v, (list, tuple)) and len(v) == 3
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v)):
        raise ValueError(f"{what} must be 3 finite numbers")
    return [float(x) for x in v]


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    parent: Optional[str] = None
    min: Vec3
    size: Vec3
    pivot: Optional[Vec3] = None
    rotation: Vec3 = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    subdivide: List[int] = Field(default_factory=lambda: [1, 1, 1])
    inflate: float = 0.0
    taper: Optional[List[float]] = None  # [top_x, top_z] fraction of the base kept at the top (stepped frustum)
    mirror_of: Optional[str] = None
    taper_to: Literal["top", "bottom"] = "top"  # which end the taper narrows: "top" (default, frustum) or "bottom" (limbs wide at the joint)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not NAME_RE.fullmatch(v):
            raise ValueError(f"part id {v!r} must be snake_case ASCII, 1-32 chars")
        return v

    @field_validator("min", "size", "rotation")
    @classmethod
    def _v3(cls, v: Any) -> List[float]:
        return _vec3(v, "vector")

    @field_validator("pivot")
    @classmethod
    def _piv(cls, v: Any) -> Optional[List[float]]:
        return None if v is None else _vec3(v, "pivot")

    @field_validator("subdivide")
    @classmethod
    def _sub(cls, v: List[int]) -> List[int]:
        if len(v) != 3 or any(not isinstance(x, int) or isinstance(x, bool) or not 1 <= x <= 8 for x in v):
            raise ValueError("subdivide must be 3 ints in 1..8")
        return v

    @field_validator("taper")
    @classmethod
    def _taper(cls, v: Any) -> Optional[List[float]]:
        if v is None:
            return None
        if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) and 0 < x <= 1 for x in v)):
            raise ValueError("taper must be [top_x, top_z], each within (0, 1]")
        return [float(x) for x in v]

    @field_validator("inflate")
    @classmethod
    def _inf(cls, v: float) -> float:
        if not (math.isfinite(v) and 0 <= v <= 2):
            raise ValueError("inflate must be within 0..2")
        return float(v)

    @model_validator(mode="after")
    def _size(self) -> "Part":
        if any(s <= 0 for s in self.size):
            raise ValueError(f"part {self.id!r}: size must be positive on every axis (non-zero bounds)")
        if max(self.size) > MAX_EXTENT:
            raise ValueError(f"part {self.id!r}: size exceeds {MAX_EXTENT} px")
        return self


class MotionPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    bone: str
    position: Vec3
    axis: Vec3 = Field(default_factory=lambda: [1.0, 0.0, 0.0])
    min_deg: float = -90.0
    max_deg: float = 90.0
    kind: Literal["joint", "anchor", "seat", "grip", "attack"] = "joint"

    @field_validator("name", "bone")
    @classmethod
    def _n(cls, v: str) -> str:
        if not NAME_RE.fullmatch(v):
            raise ValueError(f"{v!r} must be snake_case ASCII, 1-32 chars")
        return v

    @field_validator("position", "axis")
    @classmethod
    def _v(cls, v: Any) -> List[float]:
        return _vec3(v, "vector")

    @model_validator(mode="after")
    def _limits(self) -> "MotionPoint":
        if self.min_deg > self.max_deg:
            raise ValueError(f"motion point {self.name!r}: min_deg must be <= max_deg")
        if not any(self.axis):
            raise ValueError(f"motion point {self.name!r}: axis must be non-zero")
        return self


class Key(BaseModel):
    model_config = ConfigDict(extra="forbid")
    t: float
    deg: float

    @model_validator(mode="after")
    def _finite(self) -> "Key":
        if not (math.isfinite(self.t) and math.isfinite(self.deg) and self.t >= 0):
            raise ValueError("keyframe t must be >= 0 and finite, deg finite")
        return self


class Track(BaseModel):
    model_config = ConfigDict(extra="forbid")
    point: str
    keys: List[Key]
    channel: Literal["rotation", "position"] = "rotation"   # position: deg is px of translation along the point's axis

    @model_validator(mode="after")
    def _sorted(self) -> "Track":
        if not self.keys:
            raise ValueError(f"track for {self.point!r} needs at least one key")
        self.keys = sorted(self.keys, key=lambda k: k.t)
        return self


class Animation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    loop: bool = True
    length: float = 1.0
    tracks: List[Track]

    @field_validator("name")
    @classmethod
    def _n(cls, v: str) -> str:
        if not NAME_RE.fullmatch(v):
            raise ValueError(f"animation name {v!r} must be snake_case ASCII, 1-32 chars")
        return v

    @model_validator(mode="after")
    def _length(self) -> "Animation":
        if not (math.isfinite(self.length) and 0 < self.length <= 60):
            raise ValueError(f"animation {self.name!r}: length must be within (0, 60] seconds")
        if not self.tracks:
            raise ValueError(f"animation {self.name!r} needs at least one track")
        for tr in self.tracks:
            if tr.keys[-1].t > self.length + 1e-9:
                raise ValueError(f"animation {self.name!r}: key at t={tr.keys[-1].t} is beyond length {self.length}")
        return self


class CanonicalRig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    revision: int = Field(default=0, ge=0)
    mesh_mode: Literal["voxel", "organic"] = "voxel"
    parts: List[Part]
    motion_points: List[MotionPoint] = Field(default_factory=list)
    animations: List[Animation] = Field(default_factory=list)
    organic_mesh: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def _invariants(self) -> "CanonicalRig":
        if not self.parts:
            raise ValueError("rig needs at least one part")
        ids = [p.id for p in self.parts]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate part ids: {dup}")
        idset = set(ids)
        for p in self.parts:
            if p.parent is not None and p.parent not in idset:
                raise ValueError(f"part {p.id!r} references unknown parent {p.parent!r}")
            if p.mirror_of is not None and p.mirror_of not in idset:
                raise ValueError(f"part {p.id!r} mirror_of unknown part {p.mirror_of!r}")
        parent = {p.id: p.parent for p in self.parts}
        for i in ids:
            seen, cur = set(), i
            while cur is not None:
                if cur in seen:
                    raise ValueError(f"parent cycle through {cur!r}")
                seen.add(cur)
                cur = parent[cur]
        names = [m.name for m in self.motion_points]
        dupn = sorted({n for n in names if names.count(n) > 1})
        if dupn:
            raise ValueError(f"duplicate motion point names: {dupn}")
        for m in self.motion_points:
            if m.bone not in idset:
                raise ValueError(f"motion point {m.name!r} references unknown bone {m.bone!r}")
        for a in self.animations:
            miss = [t.point for t in a.tracks if t.point not in set(names)]
            if miss:
                raise ValueError(f"animation {a.name!r} references missing motion points {miss}")
        if self.mesh_mode == "organic" and not self.organic_mesh:
            raise ValueError("organic mesh_mode requires organic_mesh")
        return self


# ---------------------------------------------------------------- helpers

def load_rig(doc: Dict[str, Any]) -> CanonicalRig:
    try:
        return CanonicalRig.model_validate(doc)
    except ValidationError as e:
        raise RigError("; ".join(f"{'/'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())) from e


def dump_rig(rig: CanonicalRig) -> Dict[str, Any]:
    return rig.model_dump(mode="json", exclude_none=True)


def dump_rig_part(model: BaseModel) -> Dict[str, Any]:
    return model.model_dump(mode="json", exclude_none=True)


def dumps(rig: CanonicalRig) -> str:
    return json.dumps(dump_rig(rig), indent=2, sort_keys=True) + "\n"


def part_layers(p: Part) -> List[Tuple[Vec3, Vec3]]:
    """Boxes a part is made of: one box, or the stepped frustum layers when it has a taper (the shape build_model compiles)."""
    lo, hi = box_of(p)
    if not p.taper:
        return [(lo, hi)]
    ny = max(p.subdivide[1], 2)
    cx, cz = p.min[0] + p.size[0] / 2, p.min[2] + p.size[2] / 2
    out: List[Tuple[Vec3, Vec3]] = []
    for j in range(ny):
        f = (j + 0.5) / ny if p.taper_to == "top" else (ny - j - 0.5) / ny    # 0 at the wide end, 1 at the narrow end
        wx, wz = p.size[0] * (1 - (1 - p.taper[0]) * f), p.size[2] * (1 - (1 - p.taper[1]) * f)
        y0 = p.min[1] + j * p.size[1] / ny
        out.append(([cx - wx / 2, y0, cz - wz / 2], [cx + wx / 2, y0 + p.size[1] / ny, cz + wz / 2]))
    return out


def box_of(p: Part) -> Tuple[Vec3, Vec3]:
    return list(p.min), [p.min[i] + p.size[i] for i in range(3)]


def pivot_of(p: Part) -> Vec3:
    return list(p.pivot) if p.pivot is not None else [p.min[i] + p.size[i] / 2 for i in range(3)]


def rig_bounds(rig: CanonicalRig) -> Tuple[Vec3, Vec3]:
    lo = [min(p.min[i] for p in rig.parts) for i in range(3)]
    hi = [max(p.min[i] + p.size[i] for p in rig.parts) for i in range(3)]
    return lo, hi


def children_of(rig: CanonicalRig) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {p.id: [] for p in rig.parts}
    for p in rig.parts:
        if p.parent:
            out[p.parent].append(p.id)
    return out


def subtree(rig: CanonicalRig, pid: str) -> List[str]:
    kids, out, stack = children_of(rig), [], [pid]
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(kids.get(cur, []))
    return out


def _r(x: float) -> float:
    return round(float(x), 6) + 0.0


def shifted(rig: CanonicalRig, ids: Iterable[str], delta: Sequence[float]) -> CanonicalRig:
    """New rig with the named parts (and the motion points bound to them) moved by delta."""
    d = _vec3(list(delta), "delta")
    moved = set(ids)
    doc = dump_rig(rig)
    for p in doc["parts"]:
        if p["id"] in moved:
            p["min"] = [_r(p["min"][i] + d[i]) for i in range(3)]
            if "pivot" in p:
                p["pivot"] = [_r(p["pivot"][i] + d[i]) for i in range(3)]
    for m in doc["motion_points"]:
        if m["bone"] in moved:
            m["position"] = [_r(m["position"][i] + d[i]) for i in range(3)]
    return load_rig(doc)


# ---------------------------------------------------------------- templates

def _p(pid: str, parent: Optional[str], mn: Sequence[float], size: Sequence[float], pivot: Optional[Sequence[float]] = None,
       **kw: Any) -> Dict[str, Any]:
    d: Dict[str, Any] = {"id": pid, "parent": parent, "min": list(mn), "size": list(size), **kw}
    if pivot is not None:
        d["pivot"] = list(pivot)
    return d


def template_parts(template: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Parametric part layouts. Adjacent parts share faces exactly, so the contact graph is connected by design."""
    prm = dict(params or {})
    s = float(prm.get("scale", 1.0))
    if not (0.1 <= s <= 8):
        raise RigError("scale must be within 0.1..8")
    if template == "biped":
        def g(key: str) -> float:
            v = float(prm.get(key, 1.0))
            if not 0.4 <= v <= 2.5:
                raise RigError(f"{key} must be within 0.4..2.5")
            return v
        hs, ts, ls, as_ = g("head_scale"), g("torso_scale"), g("leg_scale"), g("arm_scale")
        L, T, H, A = 12 * ls, 12 * ts, 8 * hs, 12 * as_
        k = lambda *v: [x * s for x in v]  # noqa: E731
        top = L + T
        return [
            _p("torso", None, k(-4, L, -2), k(8, T, 4), k(0, L, 0)),
            _p("head", "torso", k(-H / 2, top, -H / 2), k(H, H, H), k(0, top, 0)),
            _p("arm_l", "torso", k(4, top - A, -2), k(4, A, 4), k(6, top - 2, 0)),
            _p("arm_r", "torso", k(-8, top - A, -2), k(4, A, 4), k(-6, top - 2, 0), mirror_of="arm_l"),
            _p("leg_l", "torso", k(0, 0, -2), k(4, L, 4), k(2, L, 0)),
            _p("leg_r", "torso", k(-4, 0, -2), k(4, L, 4), k(-2, L, 0), mirror_of="leg_l"),
        ]
    if template == "quadruped":
        k = lambda *v: [x * s for x in v]  # noqa: E731
        return [
            _p("body", None, k(-5, 10, -9), k(10, 8, 18), k(0, 14, 0)),
            _p("head", "body", k(-4, 12, -15), k(8, 8, 6), k(0, 16, -9)),
            _p("leg_fl", "body", k(-5, 0, -9), k(3, 10, 3), k(-3.5, 10, -7.5)),
            _p("leg_fr", "body", k(2, 0, -9), k(3, 10, 3), k(3.5, 10, -7.5)),
            _p("leg_bl", "body", k(-5, 0, 6), k(3, 10, 3), k(-3.5, 10, 7.5)),
            _p("leg_br", "body", k(2, 0, 6), k(3, 10, 3), k(3.5, 10, 7.5)),
        ]
    if template == "hull":
        length = float(prm.get("length", 32)) * s
        beam = float(prm.get("beam", 12)) * s
        h = float(prm.get("height", 8)) * s
        if min(length, beam, h) <= 0:
            raise RigError("hull length/beam/height must be positive")
        mast = max(h * 2, 1.0)
        return [
            _p("keel", None, [-beam / 2, 0, -length / 2], [beam, h / 2, length]),
            _p("deck", "keel", [-beam / 2, h / 2, -length / 2], [beam, h / 2, length]),
            _p("cabin", "deck", [-beam / 4, h, -length / 8], [beam / 2, h / 2, length / 4]),
            _p("mast", "deck", [-beam / 8, h, length / 4], [beam / 4, mast, beam / 4], [0, h, length / 4 + beam / 8]),
        ]
    if template == "humanoid":
        from . import character
        return character.humanoid_parts(prm)
    raise RigError(f"unknown template {template!r}; use humanoid, biped, quadruped, hull or explicit parts")


def expand_arrays(parts: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Parametric repeat: a part with `array: {axis, count, gap?}` becomes count flush (or gap-spaced) copies
    id_1..id_n along the axis, chained parent-to-previous so the contact graph stays connected."""
    out: List[Dict[str, Any]] = []
    for p in parts:
        arr = p.get("array") if isinstance(p, dict) else None
        if arr is None:
            out.append(p)
            continue
        axis, count, gap = arr.get("axis"), arr.get("count"), float(arr.get("gap", 0.0))
        if axis not in ("x", "y", "z") or not (isinstance(count, int) and 1 <= count <= 64):
            raise RigError("array needs axis x|y|z and count 1..64")
        a = "xyz".index(axis)
        for i in range(count):
            q = {k: copy.deepcopy(v) for k, v in p.items() if k != "array"}
            q["id"] = f"{p['id']}_{i + 1}"
            q["min"] = list(p["min"])
            q["min"][a] = p["min"][a] + i * (p["size"][a] + gap)
            if "pivot" in q:
                q["pivot"][a] += i * (p["size"][a] + gap)
            if i:
                q["parent"] = f"{p['id']}_{i}"
            out.append(q)
    return out


def create_rig(spec: Dict[str, Any]) -> CanonicalRig:
    """spec: name, and either template (+params) or an explicit parametric parts list. Never raw cubes."""
    name = spec.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise RigError("spec.name must be snake_case ASCII, 1-32 chars")
    if "parts" in spec:
        if "cubes" in spec or any("cubes" in p for p in spec["parts"] if isinstance(p, dict)):
            raise RigError("raw cubes are not accepted; describe parts as {id, parent, min, size, ...}")
        parts = expand_arrays(spec["parts"])
    elif "template" in spec:
        parts = template_parts(str(spec["template"]), spec.get("params"))
    else:
        raise RigError("spec needs 'template' or 'parts'")
    return load_rig({"name": name, "revision": 0, "parts": parts})


# ---------------------------------------------------------------- motion points

def _nearest_in_box(pt: Vec3, lo: Vec3, hi: Vec3) -> Vec3:
    return [min(max(pt[i], lo[i]), hi[i]) for i in range(3)]


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def place_motion_points(rig: CanonicalRig, points: Optional[Sequence[Dict[str, Any]]] = None, auto: bool = True,
                        refine_radius: float = 2.0) -> Tuple[CanonicalRig, Dict[str, Any]]:
    """Return a NEW validated rig. Auto adds one hinge joint per parented part at its pivot; explicit points are
    refined: a point within refine_radius of its bone's box is pulled onto the box, then every point is clamped
    inside the rig bounds. Requires an existing rig; Gemma keypoint refinement arrives with triangulate_rig."""
    if not (isinstance(refine_radius, (int, float)) and 0 <= refine_radius <= 64):
        raise RigError("refine_radius must be within 0..64")
    doc = dump_rig(rig)
    lo, hi = rig_bounds(rig)
    by_id = {p.id: p for p in rig.parts}
    existing = {m["name"]: m for m in doc["motion_points"]}
    wanted: List[Dict[str, Any]] = []
    if auto:
        for p in rig.parts:
            if p.parent:
                wanted.append({"name": f"{p.id}_joint", "bone": p.id, "position": pivot_of(p), "kind": "joint"})
    if auto:
        from . import character
        if character.is_character(rig):   # multi-axis points (yaw, roll, flare, bob) with joint-specific limits override the generic hinges
            wanted += character.motion_points(rig)
    for spec in points or []:
        if not isinstance(spec, dict) or "name" not in spec or "bone" not in spec or "position" not in spec:
            raise RigError("each point needs name, bone, position")
        if spec["bone"] not in by_id:
            raise RigError(f"point {spec['name']!r} references unknown bone {spec['bone']!r}")
        wanted.append(dict(spec))
    refined = clamped = 0
    for w in wanted:
        pos = _vec3(w["position"], f"point {w['name']!r} position")
        blo, bhi = box_of(by_id[w["bone"]])
        near = _nearest_in_box(pos, blo, bhi)
        if 0 < _dist(pos, near) <= refine_radius:
            pos, refined = near, refined + 1
        inside = _nearest_in_box(pos, lo, hi)
        if inside != pos:
            pos, clamped = inside, clamped + 1
        w["position"] = [_r(x) for x in pos]
        existing[w["name"]] = {**existing.get(w["name"], {}), **w}
    doc["motion_points"] = list(existing.values())
    doc["revision"] = rig.revision + 1
    out = load_rig(doc)
    return out, {"points": len(out.motion_points), "processed": len(wanted), "refined": refined, "clamped": clamped}


def require_points(rig: CanonicalRig) -> None:
    if not rig.motion_points:
        raise RigError("rig has no motion points; run place_motion_points first")


# ---------------------------------------------------------------- patching

def _pointer(path: str) -> List[str]:
    if not isinstance(path, str) or not path.startswith("/"):
        raise PatchError(f"bad pointer {path!r}")
    return [t.replace("~1", "/").replace("~0", "~") for t in path[1:].split("/")]


def _walk(doc: Any, toks: List[str]) -> Tuple[Any, str]:
    cur = doc
    for t in toks[:-1]:
        cur = cur[int(t)] if isinstance(cur, list) else cur[t]
    return cur, toks[-1]


def _json_op(doc: Dict[str, Any], op: Dict[str, Any]) -> None:
    kind, toks = op["op"], _pointer(op.get("path"))
    parent, last = _walk(doc, toks)
    if kind == "test":
        got = parent[int(last)] if isinstance(parent, list) else parent[last]
        if got != op.get("value"):
            raise PatchError(f"test failed at {op['path']}: {got!r} != {op.get('value')!r}")
    elif isinstance(parent, list):
        i = len(parent) if last == "-" else int(last)
        if kind == "add":
            parent.insert(i, op["value"])
        elif kind == "replace":
            parent[i] = op["value"]
        else:
            del parent[i]
    else:
        if kind != "add" and last not in parent:
            raise PatchError(f"{op['path']} does not exist")
        if kind == "remove":
            del parent[last]
        else:
            parent[last] = op["value"]


def _high_op(rig: CanonicalRig, op: Dict[str, Any]) -> CanonicalRig:
    kind = op["op"]
    ids = op.get("ids", [op["id"]] if "id" in op else [])
    known = {p.id for p in rig.parts}
    missing = [i for i in ids if i not in known] if kind != "add_part" else []
    if missing:
        raise PatchError(f"unknown part ids {missing}")
    if kind == "translate":
        return shifted(rig, ids, op.get("delta", []))
    if kind == "remove_part":
        gone = set(subtree(rig, ids[0])) if op.get("cascade") else {ids[0]}
        doc = dump_rig(rig)
        orphans = [p["id"] for p in doc["parts"] if p.get("parent") in gone and p["id"] not in gone]
        if orphans:
            raise PatchError(f"cannot remove {ids[0]!r}: it still has children {orphans} (use cascade=true)")
        doc["parts"] = [p for p in doc["parts"] if p["id"] not in gone]
        doc["motion_points"] = [m for m in doc["motion_points"] if m["bone"] not in gone]
        live = {m["name"] for m in doc["motion_points"]}
        for a in doc["animations"]:
            a["tracks"] = [t for t in a["tracks"] if t["point"] in live]
        doc["animations"] = [a for a in doc["animations"] if a["tracks"]]
        for p in doc["parts"]:
            if p.get("mirror_of") in gone:
                p.pop("mirror_of")
        return load_rig(doc)
    if kind == "rename_part":
        new = op.get("to")
        if not isinstance(new, str) or not NAME_RE.fullmatch(new):
            raise PatchError("rename_part needs 'to' as a snake_case id")
        if new in known:
            raise PatchError(f"rename_part would duplicate id {new!r}")
        doc = dump_rig(rig)
        for p in doc["parts"]:
            if p["id"] == ids[0]:
                p["id"] = new
            if p.get("parent") == ids[0]:
                p["parent"] = new
            if p.get("mirror_of") == ids[0]:
                p["mirror_of"] = new
        for m in doc["motion_points"]:
            if m["bone"] == ids[0]:
                m["bone"] = new
        return load_rig(doc)
    if kind == "add_part":
        part = op.get("part")
        if not isinstance(part, dict) or "cubes" in part:
            raise PatchError("add_part needs a parametric 'part' object (raw cubes are refused)")
        doc = dump_rig(rig)
        doc["parts"] += expand_arrays([part])
        return load_rig(doc)
    if kind == "update_part":
        patch = op.get("set")
        if not isinstance(patch, dict) or not patch:
            raise PatchError("update_part needs a non-empty 'set'")
        if "id" in patch:
            raise PatchError("part ids cannot change via update_part")
        doc = dump_rig(rig)
        for p in doc["parts"]:
            if p["id"] == ids[0]:
                for k, v in patch.items():
                    p.pop(k, None) if v is None else p.__setitem__(k, v)
        return load_rig(doc)
    if kind == "mirror":
        axis = op.get("axis", "x")
        if axis not in ("x", "y", "z"):
            raise PatchError(f"invalid axis {axis!r}")
        a, about, suffix = "xyz".index(axis), float(op.get("about", 0.0)), str(op.get("suffix", "_m"))
        doc = dump_rig(rig)
        new_ids = {i: i + suffix for i in ids}
        clash = [n for n in new_ids.values() if n in known]
        if clash:
            raise PatchError(f"mirror would duplicate ids {clash}")
        by = {p["id"]: p for p in doc["parts"]}
        for i in ids:
            src = copy.deepcopy(by[i])
            src["id"], src["mirror_of"] = new_ids[i], i
            src["parent"] = new_ids.get(src.get("parent"), src.get("parent"))
            src["min"][a] = _r(2 * about - (by[i]["min"][a] + by[i]["size"][a]))
            if "pivot" in src:
                src["pivot"][a] = _r(2 * about - src["pivot"][a])
            src["rotation"] = [(-r if k != a else r) for k, r in enumerate(src.get("rotation", [0, 0, 0]))]
            doc["parts"].append(src)
        return load_rig(doc)
    raise PatchError(f"unknown op {kind!r}")


def apply_patch(rig: CanonicalRig, ops: List[Dict[str, Any]], expected_revision: Optional[int] = None) -> CanonicalRig:
    """Apply ops in order to a copy. Any failure raises PatchError and yields no output; the input is never touched.
    JSON ops: add/replace/remove/test with a pointer into the rig document. Part ops: translate, mirror, update_part."""
    if not isinstance(ops, list) or not ops:
        raise PatchError("ops must be a non-empty list")
    if expected_revision is not None and expected_revision != rig.revision:
        raise PatchError(f"stale edit: expected revision {expected_revision}, rig is at {rig.revision}")
    cur = rig
    for n, op in enumerate(ops):
        try:
            if not isinstance(op, dict) or "op" not in op:
                raise PatchError("op must be an object with 'op'")
            if op["op"] in ("add", "replace", "remove", "test"):
                doc = dump_rig(cur)
                _json_op(doc, op)
                cur = load_rig(doc)
            else:
                cur = _high_op(cur, op)
        except PatchError as e:
            raise PatchError(f"op {n}: {e}") from e
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise PatchError(f"op {n} ({op.get('op') if isinstance(op, dict) else '?'}): {type(e).__name__}: {e}") from e
    doc = dump_rig(cur)
    doc["revision"] = rig.revision + 1
    return load_rig(doc)


def touched_by_ops(rig: CanonicalRig, ops: Sequence[Dict[str, Any]]) -> List[str]:
    """Residual-domain keys ('part:<id>', 'mp:<name>', 'meta') an op list may legitimately change."""
    keys: List[str] = []
    parts, mps = [p.id for p in rig.parts], [m.name for m in rig.motion_points]
    for op in ops:
        if op.get("op") in ("add", "replace", "remove", "test"):
            toks = _pointer(op.get("path"))
            if toks[0] == "parts" and len(toks) > 1 and toks[1].isdigit() and int(toks[1]) < len(parts):
                keys.append(f"part:{parts[int(toks[1])]}")
            elif toks[0] == "motion_points" and len(toks) > 1 and toks[1].isdigit() and int(toks[1]) < len(mps):
                keys.append(f"mp:{mps[int(toks[1])]}")
            else:
                keys.append("meta")
            val = op.get("value")
            if op["op"] == "add" and toks[0] == "parts" and isinstance(val, dict) and "id" in val:
                keys.append(f"part:{val['id']}")
            if op["op"] == "add" and toks[0] == "motion_points" and isinstance(val, dict) and "name" in val:
                keys.append(f"mp:{val['name']}")
        else:
            ids = op.get("ids", [op["id"]] if "id" in op else [])
            keys += [f"part:{i}" for i in ids]
            if op.get("op") == "mirror":
                keys += [f"part:{i}{op.get('suffix', '_m')}" for i in ids]
            if op.get("op") in ("rename_part", "remove_part"):
                keys.append("meta")  # animations / motion-point bindings may change with the part
                keys += [f"mp:{m.name}" for m in rig.motion_points if m.bone in (subtree(rig, ids[0]) if op.get("cascade") else ids)]
            if op.get("op") == "rename_part":
                keys.append(f"part:{op.get('to')}")
                keys += [f"part:{p.id}" for p in rig.parts if p.parent in ids or p.mirror_of in ids]
            if op.get("op") == "remove_part":
                keys += [f"part:{i}" for i in (subtree(rig, ids[0]) if op.get("cascade") else ids)]
            if op.get("op") == "add_part" and isinstance(op.get("part"), dict):
                keys += [f"part:{q['id']}" for q in expand_arrays([op["part"]]) if "id" in q]
            keys += [f"mp:{m.name}" for m in rig.motion_points if m.bone in ids]
    return sorted(set(keys))
