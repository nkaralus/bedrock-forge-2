"""End-to-end showcase build for showcase_output/forge_sentinel (R&D Stage 2A).

Pipeline:
  compile_geo_archetype -> compile_geo_part -> mesh_extrude_taper -> mesh_mirror -> mesh_auto_uv
  -> paint_pbr (pbr_compiler) -> anim_procedural_cycle -> anim_controller_graph -> compile_entity
  -> collect_telemetry (emit_reporter=True) -> model_validate
  -> render_rig_views (views + turntable + anim_strip + held_pose) -> export_model
  -> visual_gate_check (views + anim_strip) -> package_pack
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

REPO = Path(__file__).resolve().parent.parent
SHOW = REPO / "showcase_output"
NAME = "forge_sentinel"
SRC_MODEL = f"src/models/{NAME}.geo.json"


def build(root_dir: Path = SHOW) -> Dict[str, Any]:
    os.environ["FORGE2_PROJECTS"] = str(root_dir)
    os.environ.setdefault("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    if str(REPO / "src") not in sys.path:
        sys.path.insert(0, str(REPO / "src"))
    from bedrock_forge_2 import server  # noqa: E402

    proj = root_dir / NAME
    if proj.exists():
        shutil.rmtree(proj)
    server.project_init(NAME)

    # Enable PBR capability + 1.21.120 min_engine_version on RP/BP manifests (Vibrant Visuals)
    rp_mf = proj / "RP" / "manifest.json"
    rp_doc = json.loads(rp_mf.read_text(encoding="utf-8"))
    rp_doc["capabilities"] = ["pbr"]
    rp_doc["header"]["min_engine_version"] = [1, 21, 120]
    rp_mf.write_text(json.dumps(rp_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

    def sb(op: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        return json.loads(server.studio_build(op, spec, NAME))

    log: Dict[str, Any] = {}
    log["archetype"] = sb("compile_geo_archetype", {"name": NAME, "archetype": "biped", "kind": "entity"})
    # Articulated crest + 4-deep left wing/arm chain + pauldron, mirrored to right (>= 14 bones, >= 4 chain depth)
    log["part_crest"] = sb("compile_geo_part", {
        "model": NAME, "bone": "crest", "parent": "head",
        "origin": [-1.0, 31.5, -2.0], "size": [2.0, 3.0, 4.0], "pivot": [0.0, 31.5, 0.0],
    })
    log["part_pauldron"] = sb("compile_geo_part", {
        "model": NAME, "bone": "pauldron_left", "parent": "torso",
        "origin": [4.0, 20.0, -3.0], "size": [4.0, 4.0, 6.0], "pivot": [4.0, 22.0, 0.0],
    })
    log["taper_wing"] = sb("mesh_extrude_taper", {
        "model": NAME, "bone": "fin_left", "parent": "pauldron_left",
        "start": [8.0, 22.0, 0.0], "axis": "+x", "length": 10.0, "segments": 4,
        "start_size": [2.0, 3.0], "end_size": [1.0, 1.5], "bend_deg": -20.0,
    })
    log["mirror"] = sb("mesh_mirror", {"model": NAME, "side": "left"})
    log["auto_uv"] = sb("mesh_auto_uv", {"model": NAME, "texture_width": 128, "texture_height": 128})

    # Held-pose blade sub-model positioned at z <= -2.5 for first_person eye-relief check
    log["held_part"] = sb("compile_geo_part", {
        "model": f"{NAME}_blade", "bone": "blade",
        "origin": [-0.5, 0.0, -10.0], "size": [1.0, 2.0, 7.0], "pivot": [0.0, 1.0, -6.5],
    })

    # Phase 3 deterministic PBR (1.16.100 + _mer + _normal)
    log["paint_pbr"] = sb("paint_pbr", {
        "rig": NAME, "name": NAME, "seed": 11, "backend": "pbr_compiler",
        "materials": {"torso": "iron", "head": "brass", "crest": "glow", "pauldron_*": "copper", "fin_*": "brass"},
    })

    # Animations & controller
    log["anim_idle"] = sb("anim_procedural_cycle", {
        "entity": NAME, "animation": "idle", "intent": "oscillate",
        "bones": ["fin_left_1", "fin_right_1"], "axis": "z", "amplitude_deg": 12.0, "duration": 2.0,
    })
    log["anim_walk"] = sb("anim_procedural_cycle", {
        "entity": NAME, "animation": "walk", "intent": "oscillate",
        "bones": ["leg_l", "leg_r"], "axis": "x", "amplitude_deg": 24.0, "duration": 1.0,
    })
    log["controller"] = sb("anim_controller_graph", {
        "entity": NAME, "initial_state": "idle", "wire_entity": False,
        "states": {
            "idle": {"animations": ["idle"], "transitions": [{"walk": "q.modified_move_speed > 0.1"}]},
            "walk": {"animations": ["walk"], "transitions": [{"idle": "q.modified_move_speed <= 0.1"}]},
        },
    })
    log["compile_entity"] = sb("compile_entity", {
        "rig": NAME, "identifier": f"forge:{NAME}", "display_name": "Forge Sentinel",
    })
    log["telemetry_reporter"] = sb("collect_telemetry", {"emit_reporter": True})

    bp_mf = proj / "BP" / "manifest.json"
    bp_doc = json.loads(bp_mf.read_text(encoding="utf-8"))
    bp_doc["header"]["min_engine_version"] = [1, 21, 120]
    for dep in bp_doc.get("dependencies") or []:
        if dep.get("module_name") == "@minecraft/server":
            dep["version"] = "2.8.0"
        elif dep.get("module_name") == "@minecraft/server-ui":
            dep["version"] = "2.1.0"
    bp_mf.write_text(json.dumps(bp_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

    # Fingerprint-keyed gate sequence
    log["model_validate"] = json.loads(server.model_validate(NAME, SRC_MODEL, "entity"))
    log["render_views"] = json.loads(server.render_rig_views(NAME, SRC_MODEL, kind="entity", mode="views"))
    log["render_turntable"] = json.loads(server.render_rig_views(NAME, SRC_MODEL, kind="entity", mode="turntable", frames=4))
    log["render_anim_strip"] = json.loads(server.render_rig_views(
        NAME, SRC_MODEL, kind="entity", mode="anim_strip",
        anim_file=f"RP/animations/{NAME}.animation.json", anim_name="idle",
    ))
    log["render_held_pose"] = json.loads(server.render_rig_views(
        NAME, f"src/models/{NAME}_blade.geo.json", kind="entity", mode="held_pose",
        hand="main_hand", view="first_person",
    ))
    log["export_model"] = json.loads(server.export_model(NAME, SRC_MODEL, NAME))
    log["visual_gate_views"] = json.loads(server.visual_gate_check(NAME, SRC_MODEL, kind="entity", mode="views"))
    log["visual_gate_strip"] = json.loads(server.visual_gate_check(NAME, SRC_MODEL, kind="entity", mode="anim_strip"))
    log["package_pack"] = json.loads(server.package_pack(NAME, "1.0.0"))
    return log


if __name__ == "__main__":
    out = build()
    print(json.dumps({
        "fingerprint": out["model_validate"]["fingerprint"],
        "cubes": out["model_validate"]["cubes"],
        "render_turntable_views": out["render_turntable"]["views"],
        "render_held_pose": {
            "hand": out["render_held_pose"]["hand"],
            "view": out["render_held_pose"]["view"],
            "eye_relief_z_max": out["render_held_pose"]["eye_relief_z_max"],
        },
        "visual_gate_views": out["visual_gate_views"]["passed"],
        "visual_gate_strip": out["visual_gate_strip"]["passed"],
        "export_issue_hunter_total": out["export_model"]["issue_hunter"]["total_issues"],
        "package_pack": out["package_pack"],
    }, indent=2))
