"""Tests for Spec B Phase 1: Keyframe & Procedural Animation Compiler, 15 FPS sweep, and anim_strip."""
from __future__ import annotations

import json
from pathlib import Path
from PIL import Image
import pytest

from bedrock_forge_2 import server
import sys
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import issue_hunter  # noqa: E402


def _make_rotor_geo() -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.skiff",
                    "texture_width": 128,
                    "texture_height": 128,
                    "visible_bounds_width": 4,
                    "visible_bounds_height": 4,
                    "visible_bounds_offset": [0, 1, 0],
                },
                "bones": [
                    {
                        "name": "hull",
                        "pivot": [0, 8, 0],
                        "cubes": [
                            {"origin": [-6, 4, -6], "size": [12, 8, 12], "uv": [0, 0]},
                            {"origin": [-4, 1, -4], "size": [8, 3, 8], "uv": [0, 24]},
                            {"origin": [-2, 4, -8], "size": [4, 4, 2], "uv": [48, 0]},
                            {"origin": [-7, 6, -4], "size": [1, 4, 8], "uv": [48, 16]},
                            {"origin": [6, 6, -4], "size": [1, 4, 8], "uv": [48, 32]},
                        ],
                    },
                    {
                        "name": "rotor",
                        "parent": "hull",
                        "pivot": [0, 13, 0],
                        "cubes": [
                            {"origin": [-8, 12, -1], "size": [16, 2, 2], "uv": [0, 48]},
                        ],
                    },
                    {
                        "name": "rudder",
                        "parent": "hull",
                        "pivot": [0, 8, 6],
                        "cubes": [
                            {"origin": [-1, 5, 6], "size": [2, 6, 4], "uv": [48, 48]},
                        ],
                    },
                ],
            }
        ],
    }


def _setup_project(tmp_path: Path, name: str = "skiff_proj") -> Path:
    proj = tmp_path / name
    (proj / "RP" / "models" / "entity").mkdir(parents=True)
    (proj / "RP" / "entity").mkdir(parents=True)
    (proj / "RP" / "textures" / "entity").mkdir(parents=True)
    (proj / "RP" / "models" / "entity" / "skiff.geo.json").write_text(
        json.dumps(_make_rotor_geo(), indent=2), encoding="utf-8"
    )
    (proj / "RP" / "entity" / "skiff.entity.json").write_text(
        json.dumps({
            "format_version": "1.10.0",
            "minecraft:client_entity": {
                "description": {
                    "identifier": "test:skiff",
                    "materials": {"default": "entity_alphatest"},
                    "textures": {"default": "textures/entity/skiff"},
                    "geometry": {"default": "geometry.skiff"},
                    "render_controllers": ["controller.render.default"],
                }
            },
        }, indent=2),
        encoding="utf-8",
    )
    # Minimal textured albedo + mers for visual_gate_check
    albedo = Image.new("RGBA", (128, 128), (110, 130, 150, 255))
    for y in range(128):
        for x in range(128):
            albedo.putpixel((x, y), ((90 + x * 2) % 255, (110 + y * 2) % 255, (130 + x + y) % 255, 255))
    albedo.save(proj / "RP" / "textures" / "entity" / "skiff.png")
    mers = Image.new("RGBA", (128, 128), (40, 0, 180, 255))
    for y in range(128):
        for x in range(128):
            mers.putpixel((x, y), ((x * 3) % 200, 0, (120 + y) % 240, 255))
    mers.save(proj / "RP" / "textures" / "entity" / "skiff_mers.png")
    (proj / "RP" / "textures" / "entity" / "skiff.texture_set.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:texture_set": {"color": "skiff", "metalness_emissive_roughness_subsurface": "skiff_mers"}}),
        encoding="utf-8",
    )
    return proj


def test_mcp_10_tool_cap_preserved() -> None:
    tools = server.mcp._tool_manager.list_tools()
    assert len(tools) <= 10


def test_anim_keyframe_track_rejects_hallucinated_bone_and_clamps_duration(tmp_path: Path, monkeypatch) -> None:
    proj = _setup_project(tmp_path)
    monkeypatch.setattr(server, "_root", lambda p: tmp_path / p)
    # Hallucinated bone must fail closed with zero writes
    with pytest.raises(ValueError, match="unknown bone"):
        server.studio_build(
            op="anim_keyframe_track",
            spec={
                "entity": "skiff",
                "animation": "bad_anim",
                "tracks": {"nonexistent_wing": {"rotation": {"0.0": [0, 0, 0], "1.0": [0, 90, 0]}}},
            },
            project="skiff_proj",
        )
    assert not (proj / "RP" / "animations" / "skiff.animation.json").exists()

    # Valid bone + out-of-range duration gets clamped to 60.0 and format_version 1.10.0
    res = json.loads(server.studio_build(
        op="anim_keyframe_track",
        spec={
            "entity": "skiff",
            "animation": "rudder_turn",
            "duration": 999.0,
            "interpolation": "catmullrom",
            "tracks": {"rudder": {"rotation": {"0.0": [0, 0, 0], "120.0": [0, 25, 0]}}},
        },
        project="skiff_proj",
    ))
    assert res["format_version"] == "1.10.0"
    assert res["animation_length"] == 60.0
    doc = json.loads((proj / "RP" / "animations" / "skiff.animation.json").read_text(encoding="utf-8"))
    assert doc["format_version"] == "1.10.0"
    kf_end = doc["animations"]["animation.skiff.rudder_turn"]["bones"]["rudder"]["rotation"]["60.0"]
    assert kf_end["lerp_mode"] == "catmullrom"


def test_procedural_cycle_and_controller_graph_and_gates(tmp_path: Path, monkeypatch) -> None:
    proj = _setup_project(tmp_path)
    monkeypatch.setattr(server, "_root", lambda p: tmp_path / p)
    # 1. Procedural continuous_spin on rotor
    spin_res = json.loads(server.studio_build(
        op="anim_procedural_cycle",
        spec={"entity": "skiff", "animation": "cruising_spin", "intent": "continuous_spin", "bone": "rotor", "axis": "y", "duration": 1.0},
        project="skiff_proj",
    ))
    assert spin_res["format_version"] == "1.10.0"

    # 2. Procedural hover_bob on hull (ground_safe=True)
    hover_res = json.loads(server.studio_build(
        op="anim_procedural_cycle",
        spec={"entity": "skiff", "animation": "idle_hover", "intent": "hover_bob", "bone": "hull", "amplitude": 1.5, "duration": 2.0},
        project="skiff_proj",
    ))
    assert hover_res["format_version"] == "1.10.0"

    # 3. Controller graph with Molang validation + shortest_path enforcement (> 90 deg rotation)
    with pytest.raises(ValueError, match="unbalanced"):
        server.studio_build(
            op="anim_controller_graph",
            spec={
                "entity": "skiff",
                "initial_state": "idle",
                "states": {
                    "idle": {"animations": ["idle_hover"], "transitions": [{"cruising": "q.modified_move_speed > (0.1"}]},
                    "cruising": {"animations": ["cruising_spin"], "transitions": [{"idle": "q.modified_move_speed <= 0.1"}]},
                },
            },
            project="skiff_proj",
        )

    ac_res = json.loads(server.studio_build(
        op="anim_controller_graph",
        spec={
            "entity": "skiff",
            "initial_state": "idle",
            "states": {
                "idle": {"animations": ["idle_hover"], "transitions": [{"cruising": "q.modified_move_speed > 0.1"}]},
                "cruising": {"animations": ["idle_hover", "cruising_spin"], "transitions": [{"idle": "q.modified_move_speed <= 0.1"}]},
            },
        },
        project="skiff_proj",
    ))
    assert ac_res["format_version"] == "1.10.0"
    assert "idle" in ac_res["shortest_path_states"]
    assert "cruising" in ac_res["shortest_path_states"]
    ac_doc = json.loads((proj / "RP" / "animation_controllers" / "skiff.animation_controllers.json").read_text(encoding="utf-8"))
    assert ac_doc["format_version"] == "1.10.0"
    assert ac_doc["animation_controllers"]["controller.animation.skiff.main"]["states"]["idle"]["blend_via_shortest_path"] is True

    ent_doc = json.loads((proj / "RP" / "entity" / "skiff.entity.json").read_text(encoding="utf-8"))
    desc = ent_doc["minecraft:client_entity"]["description"]
    assert "cruising_spin" in desc["animations"]
    assert "main" in desc["scripts"]["animate"]

    # 4. 15 FPS kinematic sweep passes cleanly on valid animations
    geo = json.loads((proj / "RP" / "models" / "entity" / "skiff.geo.json").read_text(encoding="utf-8"))
    anim_doc = json.loads((proj / "RP" / "animations" / "skiff.animation.json").read_text(encoding="utf-8"))
    hits = issue_hunter.sweep_animation_kinematics(geo, anim_doc, fps=15.0, target_file="RP/models/entity/skiff.geo.json", project_root=proj, emit=False)
    assert hits == []

    # 5. render_rig_views(mode="anim_strip") + visual_gate_check(mode="anim_strip")
    r_res = json.loads(server.render_rig_views(
        project="skiff_proj",
        model_file="RP/models/entity/skiff.geo.json",
        kind="block",
        mode="anim_strip",
        anim_name="cruising_spin",
    ))
    assert r_res["mode"] == "anim_strip"
    assert [f["pct"] for f in r_res["frames"]] == [0, 25, 50, 75]
    assert (proj / r_res["sheet"]).is_file()
    v_res = json.loads(server.visual_gate_check(
        project="skiff_proj",
        model_file="RP/models/entity/skiff.geo.json",
        kind="block",
        mode="anim_strip",
    ))
    assert v_res["passed"] is True


def test_15fps_sweep_catches_ground_clip_and_hull_intersection(tmp_path: Path) -> None:
    proj = _setup_project(tmp_path)
    geo = json.loads((proj / "RP" / "models" / "entity" / "skiff.geo.json").read_text(encoding="utf-8"))
    bad_anim = {
        "format_version": "1.10.0",
        "animations": {
            "animation.skiff.bad_clip": {
                "loop": True,
                "animation_length": 1.0,
                "bones": {
                    # Drops hull down by -6 px so min_y = -2 < 0
                    "hull": {"position": {"0.0": [0, 0, 0], "0.5": [0, -6, 0], "1.0": [0, 0, 0]}},
                    # Rotates rotor 90 deg on Z so it swings down into hull
                    "rotor": {"rotation": {"0.0": [0, 0, 0], "0.5": [0, 0, 90], "1.0": [0, 0, 0]}},
                },
            }
        },
    }
    hits = issue_hunter.sweep_animation_kinematics(geo, bad_anim, fps=15.0, target_file="RP/models/entity/skiff.geo.json", project_root=proj, emit=False)
    codes = {h["code"] for h in hits}
    assert "AABB_INTERSECTION" in codes
    reasons = {h["measured"]["reason"] for h in hits}
    assert "ground_clip_below_y0" in reasons
    assert "hull_clip" in reasons


def test_rd_5_animation_upgrades(tmp_path: Path, monkeypatch) -> None:
    from bedrock_forge_2 import animation_compiler
    proj = _setup_project(tmp_path)
    monkeypatch.setattr(server, "_root", lambda p: tmp_path / p)

    # 1. Official Molang Query Whitelist rejects unofficial queries at L1_SYNTAX
    with pytest.raises(ValueError, match="variable.is_first_person"):
        animation_compiler.validate_molang("query.is_first_person")
    with pytest.raises(ValueError, match="L1_SYNTAX"):
        animation_compiler.validate_molang("query.lateral_speed > 0.1")
    assert animation_compiler.validate_molang("variable.is_first_person && q.ground_speed > 0.1")

    # 2. Frame-rate-independent scripts.pre_animation damping
    sm = animation_compiler.smooth_var("move_speed", "q.ground_speed", 12.0)
    assert "v.smooth_move_speed = math.lerp(v.smooth_move_speed ?? 0.0, q.ground_speed, math.min(1.0, q.delta_time * 12));" == sm

    # 3. Built-in overshoot_envelope & drag_lag
    ov_res = json.loads(server.studio_build(
        op="anim_procedural_cycle",
        spec={"entity": "skiff", "animation": "slash_1", "intent": "overshoot_envelope", "bone": "rotor", "axis": "y", "amplitude_deg": 90.0, "duration": 0.5},
        project="skiff_proj",
    ))
    assert ov_res["intent"] == "overshoot_envelope"
    doc = json.loads((proj / "RP" / "animations" / "skiff.animation.json").read_text(encoding="utf-8"))
    kfs = doc["animations"]["animation.skiff.slash_1"]["bones"]["rotor"]["rotation"]
    assert any(v["lerp_mode"] == "catmullrom" for v in kfs.values())
    assert min(v["post"][1] for v in kfs.values()) < 0.0  # anticipation dip
    assert max(v["post"][1] for v in kfs.values()) > 90.0  # overshoot

    # 4. Bone-channel overlap detection in anim_controller_graph + issue_hunter
    server.studio_build(
        op="anim_procedural_cycle",
        spec={"entity": "skiff", "animation": "slash_2", "intent": "oscillate", "bone": "rotor", "axis": "x", "amplitude_deg": 20.0, "duration": 0.5},
        project="skiff_proj",
    )
    with pytest.raises(ValueError, match="BONE_CHANNEL_OVERLAP"):
        server.studio_build(
            op="anim_controller_graph",
            spec={
                "entity": "skiff",
                "initial_state": "clash",
                "states": {"clash": {"animations": ["slash_1", "slash_2"], "transitions": []}},
            },
            project="skiff_proj",
        )

    # 5. Dev preview script generator
    js = animation_compiler.generate_dev_preview_script("fluid_combat", {"idle": "animation.fluid_combat.tactical_sneak"})
    assert "fluid_combat:preview" in js and "playAnimation" in js


def test_player_rig_torso_detach_and_override_previous_animation(tmp_path: Path, monkeypatch) -> None:
    proj = _setup_project(tmp_path)
    monkeypatch.setattr(server, "_root", lambda p: tmp_path / p)

    # 1. override_previous_animation=True propagates through anim_procedural_cycle
    res = json.loads(server.studio_build(
        op="anim_procedural_cycle",
        spec={
            "entity": "skiff",
            "animation": "override_slash",
            "intent": "overshoot_envelope",
            "bone": "rotor",
            "axis": "x",
            "amplitude_deg": 45.0,
            "duration": 0.4,
            "override_previous_animation": True,
        },
        project="skiff_proj",
    ))
    assert res["format_version"] == "1.10.0"
    adoc = json.loads((proj / "RP" / "animations" / "skiff.animation.json").read_text(encoding="utf-8"))
    assert adoc["animations"]["animation.skiff.override_slash"]["override_previous_animation"] is True

    # 2. PLAYER_RIG_TORSO_DETACH catches non-zero waist/body position in humanoid/player animations
    bad_anim = {
        "format_version": "1.10.0",
        "animations": {
            "animation.player.bad_jump": {
                "loop": False,
                "animation_length": 0.4,
                "bones": {
                    "waist": {"position": {"0.0": [0, 0, 0], "0.2": [0, 10, 0], "0.4": [0, 0, 0]}},
                    "rightArm": {"rotation": {"0.0": [0, 0, 0], "0.4": [-45, 0, 0]}},
                },
            }
        },
    }
    (proj / "RP" / "animations" / "player_bad.animation.json").write_text(json.dumps(bad_anim), encoding="utf-8")
    hits = issue_hunter.run_battery_e(proj, emit=False)
    detach_hits = [h for h in hits if h["code"] == "PLAYER_RIG_TORSO_DETACH"]
    assert len(detach_hits) == 1
    assert detach_hits[0]["bone"] == "waist"
    assert detach_hits[0]["position"] == [0, 10, 0]

    # Clean rotation-only waist produces 0 PLAYER_RIG_TORSO_DETACH hits
    clean_anim = {
        "format_version": "1.10.0",
        "animations": {
            "animation.player.clean_jump": {
                "loop": False,
                "animation_length": 0.4,
                "bones": {
                    "waist": {"rotation": {"0.0": [0, 0, 0], "0.2": [25, 0, 0], "0.4": [0, 0, 0]}},
                    "rightArm": {"rotation": {"0.0": [0, 0, 0], "0.4": [-45, 0, 0]}},
                },
            }
        },
    }
    (proj / "RP" / "animations" / "player_bad.animation.json").write_text(json.dumps(clean_anim), encoding="utf-8")
    hits_clean = [h for h in issue_hunter.run_battery_e(proj, emit=False) if h["code"] == "PLAYER_RIG_TORSO_DETACH"]
    assert hits_clean == []


