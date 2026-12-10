"""studio_build ops: pure handlers that return a Plan (result + files to write). The server runs them on the bus."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import geometry, organic, rig as rigmod, solver, spatial
from .gates import fingerprint

OPS = ("create_rig", "place_motion_points", "patch_rig", "build_organic_mesh", "triangulate_rig",
       "relax_and_snap_rig", "audit_spatial", "compile_geo")
MUTATING = frozenset(OPS) - {"audit_spatial"}
IDENT_RE = re.compile(r"geometry\.[a-z0-9_.]{1,64}")


@dataclass
class Plan:
    result: Dict[str, Any]
    writes: Dict[str, str] = field(default_factory=dict)


def rig_path(name: str) -> str:
    return f"src/rigs/{_name(name, 'rig')}.rig.json"


def mesh_path(name: str) -> str:
    return f"src/rigs/{_name(name, 'rig')}.mesh.json"


def model_path(name: str) -> str:
    return f"src/models/{_name(name, 'out')}.geo.json"


def _name(v: Any, what: str) -> str:
    if not isinstance(v, str) or not rigmod.NAME_RE.fullmatch(v):
        raise ValueError(f"spec.{what} must be a snake_case ASCII name (1-32 chars), got {v!r}")
    return v


def _spec(spec: Any) -> Dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    return spec


def targets(op: str, spec: Dict[str, Any]) -> List[str]:
    """Project-relative files an op writes (these are PathGuard-checked before the handler runs)."""
    if op not in OPS:
        raise ValueError(f"unknown op {op!r}; use one of {list(OPS)}")
    spec = _spec(spec)
    if op == "audit_spatial":
        return []
    if op == "compile_geo":
        return [model_path(spec.get("out") or spec.get("rig"))]
    name = spec.get("name") if op == "create_rig" else spec.get("rig")
    paths = [rig_path(name)]
    if op == "build_organic_mesh":
        paths.append(mesh_path(name))
    return paths


def read_rig(root: Path, name: str) -> rigmod.CanonicalRig:
    p = Path(root) / rig_path(name)
    if not p.is_file():
        raise FileNotFoundError(f"rig {name!r} does not exist; run studio_build op=create_rig first")
    return rigmod.load_rig(json.loads(p.read_text(encoding="utf-8")))


# ------------------------------------------------------------------ ops

def _create_rig(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = rigmod.create_rig(spec)
    if (Path(root) / rig_path(rig.name)).exists() and not spec.get("overwrite"):
        raise ValueError(f"rig {rig.name!r} already exists; patch it or pass overwrite=true")
    contact = spatial.contact_graph_of_rig(rig)
    return Plan({"rig": rig.name, "file": rig_path(rig.name), "parts": len(rig.parts),
                 "bounds": rigmod.rig_bounds(rig), "contact_ok": contact["ok"], "floating": contact["floating"]},
                {rig_path(rig.name): rigmod.dumps(rig)})


def _place_points(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec.get("rig"))
    out, rep = rigmod.place_motion_points(rig, spec.get("points"), bool(spec.get("auto", True)),
                                          float(spec.get("refine_radius", 2.0)))
    return Plan({"rig": out.name, **rep, "revision": out.revision}, {rig_path(out.name): rigmod.dumps(out)})


def _patch_rig(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec.get("rig"))
    ops = spec.get("ops")
    out = rigmod.apply_patch(rig, ops, spec.get("expected_revision"))
    touched = rigmod.touched_by_ops(rig, ops)
    res = spatial.residual_invariance_guard(spatial.snapshot_rig(rig), spatial.snapshot_rig(out), modified=touched,
                                            tolerance=float(spec.get("tolerance", 1e-6)))
    if not res["ok"]:
        raise ValueError(f"residual invariance violated outside the edited domain: {res}")
    return Plan({"rig": out.name, "revision": out.revision, "touched": touched, "residual": res["residual"]},
                {rig_path(out.name): rigmod.dumps(out)})


def _organic(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec.get("rig"))
    mesh = organic.build_organic_mesh(rig, float(spec.get("cell", 0)), float(spec.get("sigma", 0)),
                                      float(spec.get("level", 0.5)), spec.get("detail_level", 1))
    doc = rigmod.dump_rig(rig)
    doc["mesh_mode"], doc["revision"] = "organic", rig.revision + 1
    doc["organic_mesh"] = {"file": mesh_path(rig.name), "params": mesh["params"], "stats": mesh["stats"]}
    out = rigmod.load_rig(doc)
    return Plan({"rig": out.name, "mesh": mesh_path(rig.name), "stats": mesh["stats"], "params": mesh["params"]},
                {rig_path(out.name): rigmod.dumps(out), mesh_path(out.name): json.dumps(
                    {"vertices": mesh["vertices"], "faces": mesh["faces"]}, separators=(",", ":")) + "\n"})


def _triangulate(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec["rig"]) if spec.get("rig") else None
    bounds = spec.get("bounds") or (list(rigmod.rig_bounds(rig)) if rig else None)
    if bounds is None:
        raise ValueError("spec needs 'bounds' (min, max) or an existing 'rig'")
    pts = solver.triangulate_rig(spec.get("keypoints") or {}, bounds, spec.get("priors"))
    result: Dict[str, Any] = {"positions": pts, "unresolved": sorted(n for n, p in pts.items() if not p["resolved"])}
    if not spec.get("apply"):
        return Plan(result)
    if rig is None:
        raise ValueError("apply=true needs spec.rig")
    wanted = []
    for name, p in pts.items():
        if not p["resolved"]:
            continue
        pos = p["position"]
        bone = (spec.get("bones") or {}).get(name) or min(
            rig.parts, key=lambda q: (spatial.box_gap((pos, pos), rigmod.box_of(q)), q.id)).id
        wanted.append({"name": name, "bone": bone, "position": pos, "kind": (spec.get("kinds") or {}).get(name, "anchor")})
    out, rep = rigmod.place_motion_points(rig, wanted, auto=False, refine_radius=float(spec.get("refine_radius", 2.0)))
    return Plan({**result, **rep, "revision": out.revision}, {rig_path(out.name): rigmod.dumps(out)})


def _relax(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec.get("rig"))
    out, rep = solver.relax_and_snap_rig(
        rig, float(spec.get("clip_tol", 0.05)), float(spec.get("gap_tol", 0.5)), float(spec.get("ground_max", 1.0)),
        spec.get("iterations", 20), str(spec.get("method", "mtv")))
    return Plan({"rig": out.name, "revision": out.revision, **rep}, {rig_path(out.name): rigmod.dumps(out)})


def _audit(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec.get("rig"))
    res: Dict[str, Any] = {"rig": rig.name}
    res["contact"] = spatial.contact_graph_of_rig(
        rig, gap_threshold=float(spec.get("gap_threshold", 0.01)), overlap_tolerance=float(spec.get("overlap_tolerance", 0.01)),
        roots=spec.get("roots"), allow_overlap=spec.get("allow_overlap"))
    ok = res["contact"]["ok"]
    if spec.get("kinematic", True):
        model = build_model(rig, spec, root)
        res["kinematic"] = spatial.rig_kinematic_audit(model, spec.get("limits"), spec.get("poses"),
                                                       float(spec.get("joint_tolerance", 0.5)))
        ok = ok and res["kinematic"]["ok"]
    if spec.get("baseline"):
        base = read_rig(root, spec["baseline"])
        res["residual"] = spatial.residual_invariance_guard(
            spatial.snapshot_rig(base), spatial.snapshot_rig(rig), modified=spec.get("modified") or [],
            tolerance=float(spec.get("tolerance", 1e-6)))
        ok = ok and res["residual"]["ok"]
    res["ok"] = ok
    return Plan(res)


# ------------------------------------------------------------------ compile_geo

def _pow2(n: int, floor: int = 16) -> int:
    p = floor
    while p < n:
        p *= 2
    return p


def _pack_uv(sizes: List[Tuple[int, int]]) -> Tuple[List[Tuple[int, int]], int, int]:
    """Shelf-pack box-UV rectangles without overlap; pick the smallest power-of-two texture (<= 512)."""
    if not sizes:
        return [], 16, 16
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i][1], -sizes[i][0], i))
    best: Optional[Tuple[int, int, int, Dict[int, Tuple[int, int]]]] = None
    for w in (16, 32, 64, 128, 256, 512):
        if any(s[0] > w for s in sizes):
            continue
        x = y = shelf = 0
        pos: Dict[int, Tuple[int, int]] = {}
        for i in order:
            sw, sh = sizes[i]
            if x + sw > w:
                x, y, shelf = 0, y + shelf, 0
            pos[i] = (x, y)
            x += sw
            shelf = max(shelf, sh)
        h = _pow2(y + shelf)
        if h <= 512 and (best is None or w * h < best[0]):
            best = (w * h, w, h, pos)
    if best is None:
        raise ValueError("cube UV boxes do not fit a 512x512 texture; reduce subdivide or part sizes")
    return [best[3][i] for i in range(len(sizes))], best[1], best[2]


def _round(v: float) -> float:
    return round(v, 4) + 0.0


def build_model(rig: rigmod.CanonicalRig, spec: Dict[str, Any], root: Optional[Path] = None) -> Dict[str, Any]:
    ident = spec.get("identifier") or f"geometry.{rig.name}"
    if not isinstance(ident, str) or not IDENT_RE.fullmatch(ident):
        raise ValueError("identifier must look like geometry.<ascii_name>")
    bones: List[Dict[str, Any]] = []
    cube_refs: List[Dict[str, Any]] = []
    organic_cubes: Dict[str, List[Dict[str, List[float]]]] = {}
    if rig.mesh_mode == "organic":
        prm = rig.organic_mesh["params"]
        organic_cubes = organic.field_cubes(rig, prm["cell"], prm["sigma"], prm["level"], int(spec.get("max_cubes", 400)))
    for p in rig.parts:
        bone: Dict[str, Any] = {"name": p.id, "pivot": [_round(x) for x in rigmod.pivot_of(p)], "cubes": []}
        if p.parent:
            bone["parent"] = p.parent
        if any(p.rotation):
            bone["rotation"] = [_round(x) for x in p.rotation]
        if rig.mesh_mode == "organic":
            specs = organic_cubes.get(p.id, [])
        else:
            nx, ny, nz = p.subdivide
            sx, sy, sz = (p.size[0] / nx, p.size[1] / ny, p.size[2] / nz)
            specs = [{"origin": [p.min[0] + i * sx, p.min[1] + j * sy, p.min[2] + k * sz], "size": [sx, sy, sz]}
                     for i in range(nx) for j in range(ny) for k in range(nz)]
        for c in specs:
            cube = {"origin": [_round(x) for x in c["origin"]], "size": [_round(x) for x in c["size"]]}
            if p.inflate:
                cube["inflate"] = p.inflate
            bone["cubes"].append(cube)
            cube_refs.append(cube)
        bones.append(bone)
    sizes = [(2 * (math.ceil(c["size"][0]) + math.ceil(c["size"][2])), math.ceil(c["size"][1]) + math.ceil(c["size"][2]))
             for c in cube_refs]
    uvs, tw, th = _pack_uv(sizes)
    for c, uv in zip(cube_refs, uvs):
        c["uv"] = [uv[0], uv[1]]
    return {"format_version": "1.12.0", "minecraft:geometry": [{
        "description": {"identifier": ident, "texture_width": tw, "texture_height": th}, "bones": bones}]}


def _compile(root: Path, spec: Dict[str, Any]) -> Plan:
    rig = read_rig(root, spec.get("rig"))
    kind = spec.get("kind", "entity")
    if kind not in geometry.KIND_LIMITS:
        raise ValueError(f"kind must be one of {sorted(geometry.KIND_LIMITS)}")
    model = build_model(rig, spec, root)
    rep = geometry.validate(model, kind)
    if not rep.ok:
        raise ValueError("compiled model failed validation: " + "; ".join(rep.errors[:5]))
    kin = spatial.rig_kinematic_audit(model, joint_tolerance=float(spec.get("joint_tolerance", 0.5)))
    if not kin["ok"]:
        raise ValueError("compiled model failed kinematic audit: " + "; ".join(kin["errors"][:5]))
    out = model_path(spec.get("out") or rig.name)
    return Plan({"rig": rig.name, "file": out, "cubes": rep.cubes, "bounds": rep.bounds, "warnings": rep.warnings,
                 "texture": [model["minecraft:geometry"][0]["description"]["texture_width"],
                             model["minecraft:geometry"][0]["description"]["texture_height"]],
                 "fingerprint": fingerprint(model),
                 "next": "model_validate -> render_rig_views -> visual_gate_check -> export_model"},
                {out: json.dumps(model, indent=2) + "\n"})


HANDLERS: Dict[str, Callable[[Path, Dict[str, Any]], Plan]] = {
    "create_rig": _create_rig, "place_motion_points": _place_points, "patch_rig": _patch_rig,
    "build_organic_mesh": _organic, "triangulate_rig": _triangulate, "relax_and_snap_rig": _relax,
    "audit_spatial": _audit, "compile_geo": _compile,
}


def run(op: str, spec: Any, root: Path) -> Plan:
    spec = _spec(spec)
    if op not in HANDLERS:
        raise ValueError(f"unknown op {op!r}; use one of {list(OPS)}")
    return HANDLERS[op](Path(root), spec)
