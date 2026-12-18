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


PACK_VERSION = [0, 2, 5]  # pre-package base: package_pack bumps the patch, so this build ships as 0.2.6 (manifests, dist/*.mcaddon, GDK staging)
MIN_ENGINE = [1, 26, 30]  # @minecraft/server 2.8.0 / server-ui 2.1.0 need >= 1.26.30 (preflight)
LEG_GAP_HALF = 0.4  # px each side of x = 0: a 0.8 px inner-thigh gap (the biped template butts the legs together at x = 0)


def open_leg_gap(proj: Path, half: float = LEG_GAP_HALF) -> None:
    """Move leg_l to x >= half and leg_r to x <= -half, in both the rig and the compiled model, keeping the 4 px outer edges."""
    rig_p = proj / "src" / "rigs" / f"{NAME}.rig.json"
    rig = json.loads(rig_p.read_text(encoding="utf-8"))
    for part in rig["parts"]:
        if part.get("id") in ("leg_l", "leg_r"):
            left = part["id"] == "leg_l"
            width = 4.0 - half
            part["size"][0] = width
            part["min"][0] = half if left else -4.0
            part["pivot"][0] = round((half + width / 2.0) * (1 if left else -1), 4)
    rig_p.write_text(json.dumps(rig, indent=2) + "\n", encoding="utf-8", newline="\n")
    geo_p = proj / "src" / "models" / f"{NAME}.geo.json"
    geo = json.loads(geo_p.read_text(encoding="utf-8"))
    for bone in geo["minecraft:geometry"][0]["bones"]:
        if bone.get("name") in ("leg_l", "leg_r"):
            left = bone["name"] == "leg_l"
            width = 4.0 - half
            for cube in bone.get("cubes", []):
                cube["size"][0] = width
                cube["origin"][0] = half if left else -4.0
            bone["pivot"][0] = round((half + width / 2.0) * (1 if left else -1), 4)
    geo_p.write_text(json.dumps(geo, indent=2) + "\n", encoding="utf-8", newline="\n")


def suppress_forge_tel_tick(proj: Path) -> None:
    """telemetry_reporter.js ([FORGE_TELEMETRY], ms = script_ms) is the single tick emitter for forge_sentinel: start the
    legacy forge_telemetry.js emitter with emitTick:false so only its death/damage_taken/lag_report/ai_state events and
    emitHeartbeat() remain (the template default, emitTick:true, is unchanged for every other pack)."""
    js_p = proj / "BP" / "scripts" / "forge_telemetry.js"
    text = js_p.read_text(encoding="utf-8")
    default_start, tick_off_start = "\nstartForgeTelemetry();", "\nstartForgeTelemetry({ emitTick: false });"
    if tick_off_start not in text:
        assert text.count(default_start) == 1, "forge_telemetry.js auto-start line not found"
        text = text.replace(default_start, tick_off_start)
    js_p.write_text(text, encoding="utf-8", newline="\n")


def stage_gdk(proj: Path) -> Dict[str, Any]:
    """Re-stage the packaged (post-bump) BP/RP into every GDK development root that already holds forge_sentinel, so the
    staged version always equals dist/*.mcaddon. package_pack deploys BEFORE it bumps the patch; this closes that gap.
    Skipped while Minecraft.Windows.exe is running."""
    import shutil
    import subprocess
    if str(REPO / "src") not in sys.path:
        sys.path.insert(0, str(REPO / "src"))
    from bedrock_forge_2 import os_profile  # noqa: E402
    res = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Minecraft.Windows.exe", "/NH"], capture_output=True, text=True, timeout=10)
    if "Minecraft.Windows.exe" in res.stdout:
        return {"staged": [], "skipped": "Minecraft.Windows.exe is running"}
    staged = []
    for com in os_profile.gdk_com_mojang_roots():
        for sub, folder in (("BP", "development_behavior_packs"), ("RP", "development_resource_packs")):
            dst = com / folder / f"{NAME}_{sub.lower()}"
            if dst.is_dir():
                shutil.rmtree(dst)                  # no stale files (e.g. a removed sound_definitions.json) survive
                shutil.copytree(proj / sub, dst)
                staged.append(str(dst))
    return {"staged": staged, "version": json.loads((proj / "RP" / "manifest.json").read_text(encoding="utf-8"))["header"]["version"]}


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

    # Enable PBR capability + 1.21.120 min_engine_version + 0.2.0 base on RP/BP manifests (Vibrant Visuals)
    rp_mf = proj / "RP" / "manifest.json"
    rp_doc = json.loads(rp_mf.read_text(encoding="utf-8"))
    rp_doc["capabilities"] = ["pbr"]
    rp_doc["header"]["min_engine_version"] = MIN_ENGINE
    rp_doc["header"]["version"] = PACK_VERSION
    for mod in rp_doc.get("modules") or []:
        mod["version"] = PACK_VERSION
    rp_mf.write_text(json.dumps(rp_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

    def sb(op: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        return json.loads(server.studio_build(op, spec, NAME))

    log: Dict[str, Any] = {}
    log["archetype"] = sb("compile_geo_archetype", {"name": NAME, "archetype": "biped", "kind": "entity"})
    # Separate leg_l and leg_r at x=0 with a 0.7 px inner-thigh gap
    log["leg_l_gap"] = sb("compile_geo_part", {
        "model": NAME, "bone": "leg_l", "parent": "torso",
        "origin": [0.35, 0.0, -2.0], "size": [3.65, 12.0, 4.0], "pivot": [2.175, 12.0, 0.0],
    })
    log["leg_r_gap"] = sb("compile_geo_part", {
        "model": NAME, "bone": "leg_r", "parent": "torso",
        "origin": [-4.0, 0.0, -2.0], "size": [3.65, 12.0, 4.0], "pivot": [-2.175, 12.0, 0.0],
    })
    open_leg_gap(proj)
    # Articulated crest + beveled chest reactor + 4-deep left wing/arm chain + pauldron, mirrored to right
    log["part_crest"] = sb("compile_geo_part", {
        "model": NAME, "bone": "crest", "parent": "head",
        "origin": [-1.0, 31.5, -2.0], "size": [2.0, 3.0, 4.0], "pivot": [0.0, 31.5, 0.0],
    })
    log["chest_core"] = sb("mesh_bevel_chamfer", {
        "model": NAME, "bone": "chest_core", "parent": "torso",
        "origin": [-2.0, 16.0, -3.5], "width": 4.0, "height": 4.0, "depth": 1.5,
        "chamfer_size": 0.5, "chamfer_steps": 1, "pivot": [0.0, 18.0, -2.0],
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
    # Combat upgrade: beveled tower shield on arm_l + heavy greatsword on arm_r
    log["tower_shield"] = sb("mesh_bevel_chamfer", {
        "model": NAME, "bone": "tower_shield", "parent": "arm_l",
        "origin": [7.5, 11.0, -4.0], "width": 1.5, "height": 12.0, "depth": 8.0,
        "chamfer_size": 0.4, "chamfer_steps": 1, "pivot": [6.0, 17.0, 0.0],
    })
    log["greatsword_hilt"] = sb("compile_geo_part", {
        "model": NAME, "bone": "greatsword_hilt", "parent": "arm_r",
        "origin": [-7.0, 10.5, -4.0], "size": [2.0, 2.0, 6.0], "pivot": [-6.0, 11.5, -1.0],
    })
    log["greatsword_blade"] = sb("mesh_bevel_chamfer", {
        "model": NAME, "bone": "greatsword_blade", "parent": "greatsword_hilt",
        "origin": [-6.5, 10.0, -18.0], "width": 1.0, "height": 3.0, "depth": 14.0,
        "chamfer_size": 0.3, "chamfer_steps": 1, "pivot": [-6.0, 11.5, -4.0],
    })
    # Strictly side XOR bones per 51f55d0 oneOf lock
    log["mirror"] = sb("mesh_mirror", {"model": NAME, "side": "left"})
    log["auto_uv"] = sb("mesh_auto_uv", {"model": NAME, "texture_width": 128, "texture_height": 128})

    # Held-pose blade sub-model positioned at z <= -2.5 for first_person eye-relief check
    log["held_part"] = sb("compile_geo_part", {
        "model": f"{NAME}_blade", "bone": "blade",
        "origin": [-0.5, 0.0, -10.0], "size": [1.0, 2.0, 7.0], "pivot": [0.0, 1.0, -6.5],
    })

    # Deterministic PBR (*_mers.png + _normal.png + 1.21.30 texture_set.json) with distinct metal/emissive zones
    log["paint_pbr"] = sb("paint_pbr", {
        "rig": NAME, "name": NAME, "seed": 11, "backend": "procedural",
        "materials": {
            "torso": "iron",
            "chest_core": "glow",
            "head": "brass",
            "crest": "glow",
            "pauldron_*": "copper",
            "fin_*": "brass",
            "tower_shield": "iron",
            "greatsword_hilt": "copper",
            "greatsword_blade": "brass",
            "arm_*": "iron",
            "leg_*": "iron",
        },
    })

    # Combat animations & controller graph (idle -> walk -> windup -> cleave -> hurt)
    log["anim_idle"] = sb("anim_procedural_cycle", {
        "entity": NAME, "animation": "idle", "intent": "oscillate",
        "bones": ["fin_left_1", "fin_right_1"], "axis": "z", "amplitude_deg": 12.0, "duration": 2.0,
    })
    log["anim_walk"] = sb("anim_procedural_cycle", {
        "entity": NAME, "animation": "walk", "intent": "oscillate",
        "bones": ["leg_l", "leg_r"], "axis": "x", "amplitude_deg": 24.0, "duration": 1.0,
        "phase_lag": 0.5,  # leg_r half a cycle behind leg_l: opposite-phase stride (+24 / -24 at 0.25 s, mirrored at 0.75 s)
    })
    log["anim_windup"] = sb("anim_keyframe_track", {
        "entity": NAME, "animation": "windup", "loop": False, "duration": 0.45,
        "interpolation": "catmullrom",
        "tracks": {
            "torso": {"rotation": {"0.0": [0, 0, 0], "0.45": [-8, -22, 0]}},
            "arm_l": {"rotation": {"0.0": [0, 0, 0], "0.45": [-35, 18, 12]}},
            "arm_r": {"rotation": {"0.0": [0, 0, 0], "0.45": [-115, -15, 20]}},
            "greatsword_hilt": {"rotation": {"0.0": [0, 0, 0], "0.45": [-25, 0, 0]}},
        },
    })
    log["anim_cleave"] = sb("anim_keyframe_track", {
        "entity": NAME, "animation": "cleave", "loop": False, "duration": 0.5,
        "interpolation": "catmullrom",
        "tracks": {
            "torso": {"rotation": {"0.0": [-8, -22, 0], "0.25": [14, 28, 0], "0.5": [0, 0, 0]}},
            "arm_l": {"rotation": {"0.0": [-35, 18, 12], "0.25": [-15, 30, 20], "0.5": [0, 0, 0]}},
            "arm_r": {"rotation": {"0.0": [-115, -15, 20], "0.25": [35, 25, -15], "0.5": [0, 0, 0]}},
            "greatsword_hilt": {"rotation": {"0.0": [-25, 0, 0], "0.25": [30, 0, 0], "0.5": [0, 0, 0]}},
        },
    })
    log["anim_hurt"] = sb("anim_keyframe_track", {
        "entity": NAME, "animation": "hurt", "loop": False, "duration": 0.4,
        "interpolation": "linear",
        "tracks": {
            "torso": {"rotation": {"0.0": [0, 0, 0], "0.15": [18, 0, -6], "0.4": [0, 0, 0]}},
            "head": {"rotation": {"0.0": [0, 0, 0], "0.15": [-20, 12, 0], "0.4": [0, 0, 0]}},
            "arm_l": {"rotation": {"0.0": [0, 0, 0], "0.15": [-25, 10, 15], "0.4": [0, 0, 0]}},
        },
    })
    log["compile_entity"] = sb("compile_entity", {
        "rig": NAME, "identifier": f"forge:{NAME}", "display_name": "Forge Sentinel",
    })
    log["controller"] = sb("anim_controller_graph", {
        "entity": NAME, "initial_state": "idle", "wire_entity": True,
        "states": {
            "idle": {
                "animations": ["idle"],
                "blend_via_shortest_path": True,
                "transitions": [
                    {"hurt": "q.hurt_time > 0"},
                    {"windup": "q.has_target && q.is_charging"},
                    {"walk": "q.modified_move_speed > 0.1"},
                ],
            },
            "walk": {
                "animations": ["walk"],
                "blend_via_shortest_path": True,
                "transitions": [
                    {"hurt": "q.hurt_time > 0"},
                    {"windup": "q.has_target && q.is_charging"},
                    {"idle": "q.modified_move_speed <= 0.1"},
                ],
            },
            "windup": {
                "animations": ["windup"],
                "blend_via_shortest_path": True,
                "transitions": [
                    {"hurt": "q.hurt_time > 0"},
                    {"cleave": "q.all_animations_finished"},
                ],
            },
            "cleave": {
                "animations": ["cleave"],
                "blend_via_shortest_path": True,
                "transitions": [
                    {"hurt": "q.hurt_time > 0"},
                    {"idle": "q.all_animations_finished"},
                ],
            },
            "hurt": {
                "animations": ["hurt"],
                "blend_via_shortest_path": True,
                "transitions": [
                    {"idle": "q.all_animations_finished"},
                ],
            },
        },
        "pre_animation_smooth": [
            {"name": "move_speed", "expr": "q.modified_move_speed", "rate": 10.0},
            {"name": "hurt_blend", "expr": "q.hurt_time > 0 ? 1.0 : 0.0", "rate": 14.0},
        ],
    })
    log["telemetry_reporter"] = sb("collect_telemetry", {"emit_reporter": True})
    spark_names = [
        f"{NAME}_spark_{i:02d}" for i in range(1, 13)
    ]
    log["particle_vfx"] = [
        sb("particle_vfx", {
            "name": sname,
            "identifier": f"forge:{sname}",
            "emissive": 0.9,
            "max_particles": 24,
            "lifetime": 0.45,
            "pbr_global": (idx == 0),
        })
        for idx, sname in enumerate(spark_names)
    ]
    main_js = proj / "BP" / "scripts" / "main.js"
    main_js.write_text('import "./telemetry_reporter.js";\nimport "./forge_manual.js";\n', encoding="utf-8", newline="\n")
    suppress_forge_tel_tick(proj)

    bp_mf = proj / "BP" / "manifest.json"
    bp_doc = json.loads(bp_mf.read_text(encoding="utf-8"))
    bp_doc["header"]["min_engine_version"] = MIN_ENGINE
    bp_doc["header"]["version"] = PACK_VERSION
    for mod in bp_doc.get("modules") or []:
        mod["version"] = PACK_VERSION
    for dep in bp_doc.get("dependencies") or []:
        if dep.get("module_name") == "@minecraft/server":
            dep["version"] = "2.8.0"
        elif dep.get("module_name") == "@minecraft/server-ui":
            dep["version"] = "2.1.0"
        elif dep.get("uuid") == rp_doc["header"]["uuid"]:
            dep["version"] = PACK_VERSION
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
    print(json.dumps({"gdk_stage": stage_gdk(SHOW / NAME)}))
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
