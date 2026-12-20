"""Comprehensive pytest suite for tools/rig_audit_alpha.py."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
SCRIPT_PATH = TOOLS_DIR / "rig_audit_alpha.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import rig_audit_alpha as ra  # noqa: E402


def _make_geo(bones: list[Dict[str, Any]], identifier: str = "geometry.test") -> Dict[str, Any]:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": identifier,
                    "texture_width": 64,
                    "texture_height": 64,
                },
                "bones": bones,
            }
        ],
    }


def _clean_rig() -> Dict[str, Any]:
    """Two-leg + torso rig with clean abutting faces and properly mirrored pivots."""
    return _make_geo(
        [
            {
                "name": "root",
                "pivot": [0, 0, 0],
                "cubes": [
                    # Torso spans x=[-4,4], y=[8,16], z=[0,4] (centred on x=0 so mirrored limbs both stay attached)
                    {"origin": [-4, 8, 0], "size": [8, 8, 4], "uv": [0, 0]},
                ],
            },
            {
                "name": "head",
                "parent": "root",
                "pivot": [0, 16, 2],
                "cubes": [
                    # Flush atop torso at y=16 (opposite normals: torso up +Y vs head down -Y)
                    {"origin": [-2, 16, 0.5], "size": [4, 4, 3], "uv": [0, 16]},
                ],
            },
            {
                "name": "left_leg",
                "parent": "root",
                "pivot": [2, 8, 2],
                "cubes": [
                    # Flush beneath torso at y=8
                    {"origin": [1, 0, 1], "size": [2, 8, 2], "uv": [16, 16]},
                ],
            },
            {
                "name": "right_leg",
                "parent": "root",
                "pivot": [-2, 8, 2],
                "cubes": [
                    # Separate leg, clean gap from left_leg
                    {"origin": [-3, 0, 1], "size": [2, 8, 2], "uv": [24, 16]},
                ],
            },
        ]
    )


def _mining_mech_rc(expr: str = "!q.is_first_person") -> Dict[str, Any]:
    return {
        "format_version": "1.8.0",
        "render_controllers": {
            "controller.render.airship_mining_mech": {
                "geometry": "Geometry.default",
                "materials": [{"canopy": "Material.glass"}, {"*": "Material.default"}],
                "part_visibility": [{"canopy": expr}],
                "textures": ["Texture.default"],
            }
        },
    }


def _codes(report: Dict[str, Any]) -> list[str]:
    return [f["code"] for f in report["findings"]]


# ---------------------------------------------------------------------------
# Clean & flush-but-clean cases
# ---------------------------------------------------------------------------

def test_clean_fixture_with_flush_contacts_and_clean_rc():
    rc = _mining_mech_rc("!variable.is_first_person")
    anim = {
        "format_version": "1.8.0",
        "animations": {
            "animation.test.idle": {
                "loop": True,
                "bones": {"head": {"rotation": ["math.sin(q.anim_time * 90) * 5", 0, 0]}},
            }
        },
    }
    report = ra.audit_documents(
        _clean_rig(),
        render_controllers=[("rc.json", rc)],
        animations=[("anim.json", anim)],
    )
    assert report["status"] == "CLEAN"
    assert report["findings"] == []
    assert report["summary"]["defect_code"] == "CLEAN"
    assert report["summary"]["primary_code"] == "CLEAN"
    assert report["summary"]["coplanar_z_fights"] == 0
    assert report["summary"]["flush_contacts"] >= 2
    assert report["summary"]["molang_expressions_scanned"] >= 2


def test_flush_abutting_side_by_side_cubes_are_clean():
    geo = _make_geo(
        [
            {
                "name": "body",
                "pivot": [0, 0, 0],
                "cubes": [
                    {"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]},
                    # Shares exact plane x=4 with opposite normals (+X vs -X)
                    {"origin": [4, 0, 0], "size": [4, 4, 4], "uv": [16, 0]},
                ],
            }
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "CLEAN"
    assert report["summary"]["coplanar_z_fights"] == 0
    assert report["summary"]["flush_contacts"] == 1
    assert report["summary"]["defect_code"] == "CLEAN"


def test_edge_touching_cubes_are_clean():
    geo = _make_geo(
        [
            {
                "name": "body",
                "pivot": [0, 0, 0],
                "cubes": [
                    {"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]},
                    # Shares only an edge at (x=4, y=4) -> 0 face overlap area
                    {"origin": [4, 4, 0], "size": [4, 4, 4], "uv": [16, 0]},
                ],
            }
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "CLEAN"
    assert report["summary"]["flush_contacts"] == 0
    assert report["summary"]["coplanar_z_fights"] == 0


# ---------------------------------------------------------------------------
# True coplanar Z-fight detection (exact, near-eps, rotated, inflate, scales)
# ---------------------------------------------------------------------------

def test_exact_coplanar_same_facing_overlay_is_z_fight():
    geo = _make_geo(
        [
            {
                "name": "hull",
                "pivot": [0, 0, 0],
                "cubes": [
                    {"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0]},
                    # Overlapping trim whose north/south faces coincide with hull at z=0 and z=8
                    {"origin": [2, 2, 0], "size": [4, 4, 8], "uv": [0, 16]},
                ],
            }
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "FAIL"
    assert report["summary"]["defect_code"] == "COPLANAR_Z_FIGHT"
    assert report["summary"]["coplanar_z_fights"] == 2
    assert all(f["code"] == "COPLANAR_Z_FIGHT" for f in report["findings"])
    assert report["findings"][0]["suggested_fix"]["op"] == "offset_coplanar_face"


def test_near_coplanar_within_epsilon_and_clean_outside():
    def _build(delta: float) -> Dict[str, Any]:
        return _make_geo(
            [
                {
                    "name": "panel",
                    "pivot": [0, 0, 0],
                    "cubes": [
                        {"origin": [0, 0, 0], "size": [8, 8, 4], "uv": [0, 0]},
                        {"origin": [2, 2, 1], "size": [4, 4, 3.0 + delta], "uv": [0, 16]},
                    ],
                }
            ]
        )

    bad = ra.audit_documents(_build(0.0008), plane_eps=0.002)
    assert bad["status"] == "FAIL"
    assert "COPLANAR_Z_FIGHT" in _codes(bad)

    good = ra.audit_documents(_build(0.05), plane_eps=0.002)
    assert good["status"] == "CLEAN"


def test_rotated_cubes_coplanar_z_fight_detected():
    geo = _make_geo(
        [
            {
                "name": "a",
                "pivot": [0, 0, 0],
                "rotation": [0, 45, 0],
                "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]}],
            },
            {
                "name": "b",
                "pivot": [0, 0, 0],
                "rotation": [0, 45, 0],
                "cubes": [{"origin": [1, 1, 0], "size": [2, 2, 4], "uv": [16, 0]}],
            },
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "FAIL"
    assert report["summary"]["defect_code"] == "COPLANAR_Z_FIGHT"
    assert report["summary"]["coplanar_z_fights"] == 2


def test_inflate_induced_coplanar_z_fight():
    geo = _make_geo(
        [
            {
                "name": "shell",
                "pivot": [0, 0, 0],
                "cubes": [
                    {"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]},
                    # After inflate=1.0, max z = 1 + 2 + 1 = 4 -> coplanar with cube 0
                    {"origin": [1, 1, 1], "size": [2, 2, 2], "inflate": 1.0, "uv": [16, 0]},
                ],
            }
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "FAIL"
    assert "COPLANAR_Z_FIGHT" in _codes(report)


def test_multiscale_detects_gap_that_collapses_at_half_scale():
    geo = _make_geo(
        [
            {
                "name": "panel",
                "pivot": [0, 0, 0],
                "cubes": [
                    {"origin": [0, 0, 0], "size": [8, 8, 4], "uv": [0, 0]},
                    {"origin": [2, 2, 1], "size": [4, 4, 3.003], "uv": [0, 16]},
                ],
            }
        ]
    )
    at_one = ra.audit_documents(geo, plane_eps=0.002, scales=(1.0,))
    assert at_one["status"] == "CLEAN"

    at_half = ra.audit_documents(geo, plane_eps=0.002, scales=(0.5, 1.0))
    assert at_half["status"] == "FAIL"
    assert "COPLANAR_Z_FIGHT" in _codes(at_half)


# ---------------------------------------------------------------------------
# Bone hierarchy cycles, orphans, duplicates
# ---------------------------------------------------------------------------

def test_bone_self_cycle_and_three_cycle():
    geo = _make_geo(
        [
            {"name": "solo", "parent": "solo", "pivot": [0, 0, 0], "cubes": []},
            {"name": "a", "parent": "c", "pivot": [0, 0, 0], "cubes": []},
            {"name": "b", "parent": "a", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [2, 2, 2]}]},
            {"name": "c", "parent": "b", "pivot": [0, 0, 0], "cubes": []},
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "FAIL"
    assert report["summary"]["defect_code"] == "DETACHED_HIERARCHY"
    cycles = [f["details"]["cycle"] for f in report["findings"] if f["code"] == "BONE_PARENT_CYCLE"]
    assert len(cycles) == 2
    assert ["solo", "solo"] in cycles
    assert ["a", "c", "b", "a"] in cycles


def test_orphan_parent_and_duplicate_bone_name():
    geo = _make_geo(
        [
            {"name": "arm", "parent": "nonexistent", "pivot": [0, 0, 0], "cubes": []},
            {"name": "arm", "pivot": [0, 0, 0], "cubes": []},
        ]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "FAIL"
    assert "DUPLICATE_BONE_NAME" in _codes(report)
    assert "ORPHAN_BONE_PARENT" in _codes(report)


# ---------------------------------------------------------------------------
# Degenerate cubes & pivot checks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_size, expected_code",
    [
        ([4, 4, 0], "ZERO_VOLUME_CUBE"),
        ([4, 0, 0], "DEGENERATE_CUBE"),
        ([0, 0, 0], "DEGENERATE_CUBE"),
        ([4, -2, 4], "DEGENERATE_CUBE"),
        ([4, float("nan"), 4], "INVALID_CUBE_TRANSFORM"),
    ],
)
def test_degenerate_and_zero_volume_cubes(bad_size, expected_code):
    geo = _make_geo(
        [{"name": "b", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": bad_size}]}]
    )
    report = ra.audit_documents(geo)
    assert report["status"] == "FAIL"
    assert expected_code in _codes(report)


def test_allow_flat_planes_permits_single_zero_axis():
    geo = _make_geo(
        [{"name": "fin", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 0]}]}]
    )
    assert ra.audit_documents(geo)["status"] == "FAIL"
    assert ra.audit_documents(geo, allow_flat_planes=True)["status"] == "CLEAN"


def test_pivot_validations_invalid_negative_y_and_unflipped_mirror():
    geo = _make_geo(
        [
            {"name": "bad_piv", "pivot": [0, float("inf"), 0], "cubes": []},
            {"name": "low_piv", "pivot": [0, -1.5, 0], "cubes": []},
            {"name": "left_arm", "pivot": [4, 10, 0], "cubes": []},
            {"name": "right_arm", "pivot": [4, 10, 0], "cubes": []},
        ]
    )
    report = ra.audit_documents(geo)
    codes = set(_codes(report))
    assert report["status"] == "FAIL"
    assert "INVALID_PIVOT" in codes
    assert "NEGATIVE_Y_PIVOT" in codes
    assert "INVERTED_MIRROR_PIVOT" in codes


# ---------------------------------------------------------------------------
# Molang render_controllers & animation checks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("expr", ["!q.is_first_person", "query.is_first_person"])
def test_deprecated_is_first_person_warns(expr):
    report = ra.audit_documents(_clean_rig(), render_controllers=[("mining_mech.render_controllers.json", _mining_mech_rc(expr))])
    assert report["status"] == "WARN"
    assert report["summary"]["warn_count"] == 1
    assert report["summary"]["fail_count"] == 0
    finding = report["findings"][0]
    assert finding["code"] == "DEPRECATED_MOLANG_QUERY"
    assert finding["suggested_fix"]["new"] == "variable.is_first_person"


@pytest.mark.parametrize(
    "bad_expr",
    [
        "query.",
        "q..is_baby",
        "qry.is_baby",
        "query. is_baby",
        "math.sin(q.anim_time * 90",
        "q.is_owner_identifier_any(1, )",
    ],
)
def test_malformed_molang_query_fails(bad_expr):
    report = ra.audit_documents(_clean_rig(), render_controllers=[("rc.json", _mining_mech_rc(bad_expr))])
    assert report["status"] == "FAIL"
    assert "MALFORMED_MOLANG_QUERY" in _codes(report)


def test_animation_deprecated_query_detected():
    anim = {
        "format_version": "1.8.0",
        "animations": {
            "animation.mech.cockpit": {
                "bones": {"canopy": {"scale": "q.is_first_person ? 0 : 1"}},
            }
        },
    }
    report = ra.audit_documents(_clean_rig(), animations=[("mech.animation.json", anim)])
    assert report["status"] == "WARN"
    assert "DEPRECATED_MOLANG_QUERY" in _codes(report)


# ---------------------------------------------------------------------------
# Determinism, DEFECT_CODES parity & CLI exit codes
# ---------------------------------------------------------------------------

def test_report_is_deterministic_and_matches_render_defect_codes():
    from bedrock_forge_2.render import DEFECT_CODES

    r1 = ra.audit_documents(_clean_rig(), render_controllers=[("rc.json", _mining_mech_rc())])
    r2 = ra.audit_documents(_clean_rig(), render_controllers=[("rc.json", _mining_mech_rc())])
    assert json.dumps(r1, sort_keys=False) == json.dumps(r2, sort_keys=False)
    assert r1["summary"]["defect_code"] in DEFECT_CODES


def test_cli_exit_codes_and_output_file(tmp_path: Path):
    clean_geo = tmp_path / "clean.geo.json"
    clean_geo.write_text(json.dumps(_clean_rig()), encoding="utf-8")

    warn_rc = tmp_path / "warn.render_controllers.json"
    warn_rc.write_text(json.dumps(_mining_mech_rc("!q.is_first_person")), encoding="utf-8")

    fail_geo = tmp_path / "fail.geo.json"
    fail_geo.write_text(
        json.dumps(
            _make_geo(
                [
                    {
                        "name": "hull",
                        "pivot": [0, 0, 0],
                        "cubes": [
                            {"origin": [0, 0, 0], "size": [4, 4, 4]},
                            {"origin": [1, 1, 0], "size": [2, 2, 4]},
                        ],
                    }
                ]
            )
        ),
        encoding="utf-8",
    )

    out_json = tmp_path / "report.json"
    p_clean = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), str(clean_geo), "--output", str(out_json)],
        capture_output=True,
        text=True,
    )
    assert p_clean.returncode == 0
    assert json.loads(out_json.read_text(encoding="utf-8"))["status"] == "CLEAN"

    p_warn = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), str(clean_geo), "--render-controller", str(warn_rc)],
        capture_output=True,
        text=True,
    )
    assert p_warn.returncode == 1
    assert json.loads(p_warn.stdout)["status"] == "WARN"

    p_fail = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), str(fail_geo)],
        capture_output=True,
        text=True,
    )
    assert p_fail.returncode == 2
    assert json.loads(p_fail.stdout)["status"] == "FAIL"

    p_err = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), str(tmp_path / "missing.geo.json")],
        capture_output=True,
        text=True,
    )
    assert p_err.returncode == 3


# ---------------------------------------------------------------------------
# DETACHED_JOINT: child pivot must meet the parent's cubes within 0.5 px (review_staging DETACHED_HIERARCHY trap)
# ---------------------------------------------------------------------------


def _hub_rig(pivot, child_cube) -> Dict[str, Any]:
    return _make_geo(
        [
            {"name": "root", "pivot": [0, 0, 0]},
            {"name": "wheel_hub", "parent": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]}]},
            {"name": "compass_core", "parent": "wheel_hub", "pivot": pivot, "cubes": [child_cube]},
        ]
    )


def test_detached_joint_compass_core_wheel_hub_is_caught():
    # the exact review_staging trap: pivot 1.000 px from wheel_hub, child cubes far away
    report = ra.audit_documents(_hub_rig([2, 5, 2], {"origin": [8, 8, 8], "size": [2, 2, 2], "uv": [16, 0]}))
    assert report["status"] == "FAIL"
    f = next(x for x in report["findings"] if x["code"] == "DETACHED_JOINT")
    assert f["severity"] == "FAIL" and "compass_core" in f["message"] and "wheel_hub" in f["message"] and "1.000 px" in f["message"], f
    assert report["summary"]["defect_code"] == "DETACHED_HIERARCHY"


def test_joint_within_half_a_pixel_or_inside_touching_own_cubes_is_clean():
    near = ra.audit_documents(_hub_rig([2, 4.4, 2], {"origin": [8, 8, 8], "size": [2, 2, 2], "uv": [16, 0]}))   # 0.4 px: inside tolerance
    assert "DETACHED_JOINT" not in _codes(near)
    touching = ra.audit_documents(_hub_rig([2, 6, 2], {"origin": [1, 4, 1], "size": [2, 3, 2], "uv": [16, 0]}))  # pivot in own cube, cube touches parent
    assert "DETACHED_JOINT" not in _codes(touching)
