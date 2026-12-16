"""Proving-ground rig: showcase_output/clockwork_wyvern, built only from the Phase 2 parametric mesh ops.

mesh_bevel_chamfer (hull, head, armour plates, gear)  +  mesh_extrude_taper (neck, tail, wing fingers, legs)
+ mesh_mirror (left -> right)  +  mesh_auto_uv (atlas)  +  anim_procedural_cycle  +  anim_controller_graph,
then model_validate -> render_rig_views (static 2x2 and anim_strip 2x2) -> visual_gate_check.

Pure CPU (no GPU, no model server). Deterministic: the project folder is rebuilt from scratch on every run, so a re-run
leaves every committed file byte-identical.   Usage:  python scripts/build_clockwork_wyvern.py [--check]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parent.parent
SHOW = REPO / "showcase_output"
NAME = "clockwork_wyvern"
MODEL = f"RP/models/entity/{NAME}.geo.json"
SRC_MODEL = f"src/models/{NAME}.geo.json"
OUT_STATIC = SHOW / f"{NAME}_static_2x2.png"
OUT_STRIP = SHOW / f"{NAME}_anim_strip_2x2.png"

HINGE_LEG = {"role": "hinge", "axes": ["x"], "min": [-30, 0, 0], "max": [60, 0, 0]}
FREE_ROTOR = {"role": "free_rotor", "axes": ["y"]}
WING_JOINT = {"role": "limb", "axes": ["z", "y"], "min": [0, -20, -60], "max": [0, 20, 60]}

MESH_STEPS: List[Dict[str, Any]] = [
    # hull: stepped chamfers on every edge, the base of everything else
    {"op": "mesh_bevel_chamfer", "spec": {"model": NAME, "bone": "body", "origin": [-5, 8, -11], "width": 10, "height": 8, "depth": 22,
                                          "chamfer_size": 2, "chamfer_steps": 2, "edges": "all", "pivot": [0, 12, 0]}},
    # neck rises from the front (model front faces -Z), bent up, then a chamfered head
    {"op": "mesh_extrude_taper", "spec": {"model": NAME, "bone": "neck", "parent": "body", "start": [0, 13, -11], "axis": "-z", "length": 9,
                                          "segments": 3, "start_size": 5, "end_size": 3, "taper_curve": "ease_out", "bend_deg": -30}},
    {"op": "mesh_bevel_chamfer", "spec": {"model": NAME, "bone": "head", "parent": "neck_3", "origin": [-2.5, 11, -27], "width": 5, "height": 4,
                                          "depth": 8, "chamfer_size": 1, "chamfer_steps": 1, "pivot": [0, 13, -20]}},
    # tail: five tapering, curling segments
    {"op": "mesh_extrude_taper", "spec": {"model": NAME, "bone": "tail", "parent": "body", "start": [0, 11, 11], "axis": "+z", "length": 18,
                                          "segments": 5, "start_size": 5, "end_size": 1, "taper_curve": "smooth", "bend_deg": 35}},
    # left side: wing finger, armour plate, hinged leg  (mirrored below)
    {"op": "mesh_extrude_taper", "spec": {"model": NAME, "bone": "wing_left", "parent": "body", "start": [5, 14, -3], "axis": "+x", "length": 16,
                                          "segments": 4, "start_size": [2, 5], "end_size": [1, 2], "bend_deg": -25, "joint_limits": WING_JOINT}},
    {"op": "mesh_bevel_chamfer", "spec": {"model": NAME, "bone": "plate_left", "parent": "body", "origin": [5, 9, -7], "width": 1.5, "height": 6,
                                          "depth": 10, "chamfer_size": 0.5, "chamfer_steps": 1, "pivot": [5, 12, -2]}},
    {"op": "mesh_extrude_taper", "spec": {"model": NAME, "bone": "leg_left", "parent": "body", "start": [3.5, 9, 5], "axis": "-y", "length": 9,
                                          "segments": 3, "start_size": 4, "end_size": 2, "joint_limits": HINGE_LEG}},
    # clockwork gear on the back (a free rotor: spins about y, nothing else)
    {"op": "mesh_bevel_chamfer", "spec": {"model": NAME, "bone": "gear", "parent": "body", "origin": [-3, 16, -3], "width": 6, "height": 2,
                                          "depth": 6, "chamfer_size": 1, "chamfer_steps": 1, "pivot": [0, 16, 0], "joint_limits": FREE_ROTOR}},
    {"op": "mesh_mirror", "spec": {"model": NAME, "side": "left"}},
    {"op": "mesh_auto_uv", "spec": {"model": NAME, "texture_width": 256, "texture_height": 128}},
]

ANIMS: List[Dict[str, Any]] = [
    {"op": "anim_procedural_cycle", "spec": {"entity": NAME, "animation": "gear_spin", "intent": "continuous_spin", "bone": "gear", "axis": "y",
                                             "duration": 2.0}},
    {"op": "anim_procedural_cycle", "spec": {"entity": NAME, "animation": "tail_sway", "intent": "drag_lag",
                                             "bones": [f"tail_{i}" for i in range(1, 6)], "axis": "y", "amplitude_deg": 14.0, "duration": 2.0}},
    {"op": "anim_procedural_cycle", "spec": {"entity": NAME, "animation": "wing_flap_left", "intent": "oscillate", "bones": ["wing_left_1"],
                                             "axis": "z", "amplitude_deg": 30.0, "duration": 1.0}},
    {"op": "anim_procedural_cycle", "spec": {"entity": NAME, "animation": "wing_flap_right", "intent": "oscillate", "bones": ["wing_right_1"],
                                             "axis": "z", "amplitude_deg": -30.0, "duration": 1.0}},
]
CONTROLLER = {"entity": NAME, "initial_state": "idle", "wire_entity": False, "states": {
    "idle": {"animations": ["gear_spin", "tail_sway"], "transitions": [{"fly": "q.modified_move_speed > 0.1"}]},
    "fly": {"animations": ["gear_spin", "tail_sway", "wing_flap_left", "wing_flap_right"], "transitions": [{"idle": "q.modified_move_speed <= 0.1"}]}}}


def _sha(root: Path) -> Dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and ".forge2" not in p.parts and p.name != ".forge_bus.sqlite":
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def build(root_dir: Path = SHOW, publish: bool = True) -> Dict[str, Any]:
    os.environ["FORGE2_PROJECTS"] = str(root_dir)
    os.environ.setdefault("BEDROCK_FORGE_AI_FAMILY", "claude_code")
    sys.path.insert(0, str(REPO / "src"))
    from bedrock_forge_2 import server  # noqa: E402  (after the env is set)

    proj = root_dir / NAME
    if proj.exists():
        shutil.rmtree(proj)
    server.project_init(NAME)
    # Spec A: a PBR pack declares the capability and a 1.21.120+ engine (MISSING_PBR_CAPABILITY)
    mf = proj / "RP/manifest.json"
    doc = json.loads(mf.read_text(encoding="utf-8"))
    doc["capabilities"] = ["pbr"]
    doc["header"]["min_engine_version"] = [1, 21, 120]
    mf.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")

    def sb(op: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        return json.loads(server.studio_build(op, spec, NAME))

    log: Dict[str, Any] = {"mesh": [], "anim": []}
    for st in MESH_STEPS:
        r = sb(st["op"], st["spec"])
        log["mesh"].append({k: r[k] for k in ("op", "bones_added", "cubes_added", "texture") if k in r})
    for st in ANIMS:
        log["anim"].append(sb(st["op"], st["spec"])["animation"])

    log["controller"] = sb("anim_controller_graph", CONTROLLER)["controller_id"]
    sb("paint_pbr", {"rig": NAME, "name": NAME, "seed": 7, "backend": "pbr_compiler", "materials": {
        "body": "brass", "plate_*": "iron", "gear": "copper", "neck_*": "brass", "head": "iron", "tail_*": "brass",
        "wing_*": "cloth", "leg_*": "iron"}})
    log["validate"] = json.loads(server.model_validate(NAME, SRC_MODEL, "entity"))
    log["static"] = json.loads(server.render_rig_views(project=NAME, model_file=SRC_MODEL, kind="entity"))
    log["strip"] = json.loads(server.render_rig_views(project=NAME, model_file=SRC_MODEL, kind="entity", mode="anim_strip",
                                                       anim_file=f"RP/animations/{NAME}.animation.json", anim_name="wing_flap_left"))
    log["gate_static"] = json.loads(server.visual_gate_check(project=NAME, model_file=SRC_MODEL, kind="entity"))
    log["export"] = json.loads(server.export_model(NAME, SRC_MODEL, NAME))
    if publish:
        shutil.copyfile(proj / log["static"]["sheet"], OUT_STATIC)
        shutil.copyfile(proj / log["strip"]["sheet"], OUT_STRIP)
    log["files"] = len(_sha(proj))
    return log


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="rebuild into a scratch folder and fail unless every file matches the committed project")
    args = ap.parse_args(argv)
    if args.check:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            scratch = Path(td)
            build(scratch, publish=False)
            a, b = _sha(scratch / NAME), _sha(SHOW / NAME)
            diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        print("up to date" if not diff else f"STALE: {diff[:10]}")
        return 0 if not diff else 1
    log = build()
    print(json.dumps({k: v for k, v in log.items() if k not in ("validate", "static", "strip", "gate_static")}, indent=2))
    for k in ("validate", "gate_static"):
        print(k, json.dumps({x: log[k].get(x) for x in ("ok", "passed", "errors", "cubes", "bounds", "criteria", "failed_criteria") if x in log[k]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
