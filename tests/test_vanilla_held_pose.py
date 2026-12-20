"""Vanilla player-skeleton held-pose audit (ported from Forge 1): third-person penetration/ground/bound offset, first-person barrel/hipfire/ADS."""
import copy
from pathlib import Path

import pytest

from bedrock_forge_2 import render, vanilla_held_pose as V


def _model(cubes, bound=True, fmt="1.21.0"):
    bone = {"name": "root", "pivot": [0, 0, 0], "cubes": cubes}
    if bound:
        bone["binding"] = "q.item_slot_to_bone_name(c.item_slot)"
    return {"format_version": fmt, "minecraft:geometry": [{"description": {"identifier": "geometry.t"}, "bones": [bone]}]}


GUN = _model([{"origin": [-1, 20, -12], "size": [2, 3, 14], "uv": [0, 0]}])


def test_reference_data_is_the_vanilla_steve_skeleton():
    assert V._box("body") == ([-4.0, 12.0, -2.0], [4.0, 24.0, 2.0]) and V._box("head")[1][1] == 32.0
    assert V.vanilla_fp_arm() == {"position": [13.5, -10.0, 12.0], "rotation": [95.0, -45.0, 115.0]}
    assert Path(V.DATA_DIR, "SOURCE.json").is_file() and ":\\" not in Path(V.DATA_DIR, "SOURCE.json").read_text()


def test_obb_penetration_is_zero_apart_and_the_overlap_depth_when_inside():
    axes = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    assert V.obb_aabb_penetration([10, 18, 0], axes, [1, 1, 1], *V._box("body")) == 0.0
    assert V.obb_aabb_penetration([4, 18, 0], axes, [1, 1, 1], *V._box("body")) == pytest.approx(1.0)


def test_unbound_geometry_is_skipped_not_judged():
    assert V.audit_geo(V.parse_geo_doc(_model(GUN["minecraft:geometry"][0]["bones"][0]["cubes"], bound=False)))["status"] == "SKIPPED"


def test_third_person_ground_drop_names_the_missing_24_offset_and_a_lift_fixes_it():
    low = V.parse_geo_doc(_model([{"origin": [-1, 0, -12], "size": [2, 3, 14], "uv": [0, 0]}]))
    tp = V.audit_third_person(low, {})
    assert tp["bound_offset_applied"] is True and tp["status"] == "FAIL"
    assert any("below the Y 4.0 ground limit" in f and "add position y +24" in f for f in tp["findings"]), tp
    lifted = V.audit_third_person(low, {"root": {"rotation": [0, 0, 0], "position": [0, 24, 0]}})
    assert lifted["min_y"] > tp["min_y"] + 20 and not any("add position y" in f for f in lifted["findings"])
    old_fmt = V.parse_geo_doc(_model([{"origin": [-1, 0, -12], "size": [2, 3, 14], "uv": [0, 0]}], fmt="1.12.0"))
    assert V.audit_third_person(old_fmt, {})["bound_offset_applied"] is False


def test_a_cube_inside_the_torso_is_flagged_as_body_penetration():
    inside = V.parse_geo_doc(_model([{"origin": [-2, 14, -1], "size": [4, 4, 2], "uv": [0, 0]}], bound=False))
    inside["bound"] = False
    tp = V.audit_third_person(inside, {})
    assert tp["status"] == "FAIL" and tp["penetration_px"]["body"] > 0 and any("torso/gut clipping" in f for f in tp["findings"])


def test_first_person_reports_barrel_direction_and_hipfire_quadrant():
    fp = V.audit_first_person(V.parse_geo_doc(GUN), {}, {})
    assert {"hipfire", "ads"} <= set(fp) and fp["status"] in ("PASS", "FAIL")
    assert "quadrant" in fp["hipfire"] and "rear_sight_offset_px" in fp["ads"] or "rear sight is behind the camera" in " ".join(fp["findings"])
    assert all(isinstance(f, str) for f in fp["findings"])


def test_ads_rear_sight_must_sit_within_one_pixel_of_the_crosshair():
    assert V.ADS_TOLERANCE_PX == 1.0
    fp = V.audit_first_person(V.parse_geo_doc(GUN), {}, {})
    assert any(f.startswith("ads:") for f in fp["findings"]), "an unposed model is nowhere near the crosshair"


def test_render_held_pose_now_carries_the_vanilla_audit_and_still_never_adds_a_tool(tmp_path):
    third = render.render_held_pose(copy.deepcopy(GUN), tmp_path / "t.png", view="third_person")
    assert third["vanilla_audit"]["status"] in ("PASS", "FAIL") and "third_person" in third["vanilla_audit"]
    assert third["vanilla_audit"]["first_person"].get("skipped") is True
    plain = render.render_held_pose(copy.deepcopy(_model(GUN["minecraft:geometry"][0]["bones"][0]["cubes"], bound=False)), tmp_path / "u.png", view="third_person")
    assert plain["vanilla_audit"]["status"] == "SKIPPED"
