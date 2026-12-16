"""branch_telemetry rows from the bus / run_branch, and the POSE_FUZZ_FAIL joint_limits clamp in issue_hunter Battery A."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from bedrock_forge_2 import branch_telemetry as BT, joint_limits as JL, server

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import issue_hunter  # noqa: E402

COLUMNS = ["branch_id", "ai_family", "model_tag", "rung", "attempt_num", "latency_ms", "outcome", "fault_code"]


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def rows(project, where="1=1"):
    conn = sqlite3.connect(str(project / ".forge_bus.sqlite"))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(f"SELECT * FROM branch_telemetry WHERE {where} ORDER BY id")]
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _family(monkeypatch):
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "claude_code")
    monkeypatch.delenv("BEDROCK_FORGE_MODEL_TAG", raising=False)


# ------------------------------------------------------------------ branch_telemetry

def test_every_studio_call_logs_a_full_row(project):
    sb("demo_ship", "mesh_bevel_chamfer", {"model": "w", "bone": "body", "width": 8, "height": 4, "depth": 8})
    (r,) = rows(project, "op = 'studio_mesh_bevel_chamfer'")
    assert set(COLUMNS) <= set(r)
    assert (r["ai_family"], r["rung"], r["attempt_num"], r["outcome"], r["fault_code"]) == ("claude_code", 0, 1, "PASS", "")
    assert r["model_tag"] == "claude-sonnet-5-5" and r["latency_ms"] >= 0 and r["branch_id"].count(":") == 2


def test_failures_count_attempts_until_the_next_pass_and_carry_the_fault_code(project):
    bad = {"model": "missing", "side": "left"}
    for _ in range(2):
        with pytest.raises(Exception, match="H_PARAM"):
            sb("demo_ship", "mesh_mirror", bad)
    first, second = rows(project, "op = 'studio_mesh_mirror'")
    assert (first["outcome"], first["fault_code"], first["attempt_num"]) == ("ROLLBACK", "H_PARAM", 1)
    assert second["attempt_num"] == 2
    sb("demo_ship", "mesh_bevel_chamfer", {"model": "w", "bone": "fin_left", "width": 4, "height": 4, "depth": 4})
    sb("demo_ship", "mesh_mirror", {"model": "w", "bones": ["fin_left"]})
    with pytest.raises(Exception, match="MIRROR_TARGET_EXISTS"):
        sb("demo_ship", "mesh_mirror", {"model": "w", "bones": ["fin_left"]})
    last = rows(project, "op = 'studio_mesh_mirror'")[-1]
    assert (last["attempt_num"], last["fault_code"]) == (1, "MIRROR_TARGET_EXISTS")     # the pass in between reset the count


def test_run_branch_logs_one_row_per_step_under_the_branch_id(project):
    with pytest.raises(Exception, match="branch step 1"):
        sb("demo_ship", "run_branch", {"steps": [
            {"op": "mesh_bevel_chamfer", "spec": {"model": "w", "bone": "body", "width": 8, "height": 4, "depth": 8}},
            {"op": "mesh_mirror", "spec": {"model": "w", "bones": ["body"]}}]})
    outer = rows(project, "op = 'studio_run_branch'")[0]
    steps = rows(project, "branch_id LIKE '%#%'")
    assert [s["op"] for s in steps] == ["studio_mesh_bevel_chamfer", "studio_mesh_mirror"]
    assert [s["outcome"] for s in steps] == ["PASS", "FAIL"] and steps[1]["fault_code"] == "H_PARAM"
    assert all(s["branch_id"].startswith(outer["branch_id"] + "#") for s in steps)
    assert outer["outcome"] == "ROLLBACK"


def test_routing_policy_assigns_rung_and_model_tag(monkeypatch):
    assert BT.resolve_route("studio_mesh_mirror", "claude_code") == {"rung": 0, "model_tag": "claude-sonnet-5-5"}
    assert BT.resolve_route("studio_generate_concept", "antigravity") == {"rung": 1, "model_tag": "antigravity"}
    assert BT.resolve_route("something_new", "nobody") == {"rung": 0, "model_tag": "deterministic"}
    monkeypatch.setenv("BEDROCK_FORGE_MODEL_TAG", "claude-opus-5-5")
    assert BT.resolve_route("studio_mesh_mirror", "claude_code")["model_tag"] == "claude-opus-5-5"
    cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "branch_routing.json").read_text())
    assert cfg["schema"] == 1 and cfg["ops"]["studio_mesh_*"]["rung"] == 0


def test_telemetry_never_breaks_a_build(tmp_path):
    assert BT.record(tmp_path / "does_not_exist", "studio_x", ok=True, latency_ms=1.0) is None
    assert BT.record(None, "studio_x", ok=True, latency_ms=1.0) is None
    (tmp_path / ".forge_bus.sqlite").write_bytes(b"not a database")
    assert BT.record(tmp_path, "studio_x", ok=True, latency_ms=1.0) is None


def test_issue_hunter_batteries_log_when_the_project_has_a_bus_db(project):
    sb("demo_ship", "mesh_bevel_chamfer", {"model": "w", "bone": "body", "width": 8, "height": 4, "depth": 8})
    issue_hunter.hunt_project(project, emit=False)
    hunter = rows(project, "ai_family = 'issue_hunter'")
    assert {r["op"] for r in hunter} == {f"issue_hunter_battery_{x}" for x in "acdef"}
    assert all(r["rung"] == 0 and r["branch_id"] == f"issue_hunter:{project.name}" for r in hunter)


def test_issue_hunter_does_not_create_a_bus_db_in_a_foreign_repo(tmp_path):
    issue_hunter.hunt_project(tmp_path, emit=False)
    assert not (tmp_path / ".forge_bus.sqlite").exists()


# ------------------------------------------------------------------ joint_limits

def test_joint_limit_resolution_and_validation():
    hinge = JL.resolve({"role": "hinge"})
    assert hinge["axes"] == ["x"] and hinge["min"] == [-5.0, 0.0, 0.0] and hinge["max"] == [150.0, 0.0, 0.0]
    rotor = JL.resolve({"role": "free_rotor", "axes": ["z"]})
    assert rotor["min"][2] == -180.0 and rotor["max"][2] == 180.0 and rotor["min"][1] == rotor["max"][1] == 0.0
    assert JL.resolve({"role": "fixed"})["axes"] == []
    for bad in ({"role": "wobble"}, {"axes": ["w"]}, {"min": [0, 0]}, {"role": "limb", "min": [10, 0, 0], "max": [0, 0, 0]}, "hinge"):
        with pytest.raises(ValueError):
            JL.resolve(bad)


def test_sweep_stays_inside_the_envelope():
    lim = JL.resolve({"role": "hinge", "min": [-5, 0, 0], "max": [60, 0, 0]})
    poses = JL.sweep_rotations(lim)
    xs = sorted(p["rotation"][0] for p in poses)
    assert xs[0] == -5.0 and xs[-1] == 60.0 and all(p["rotation"][1:] == [0.0, 0.0] for p in poses)
    assert 45.0 in xs and 90.0 not in xs
    assert JL.sweep_rotations(JL.resolve({"role": "fixed"})) == []


def _arm_model(arm_extra=None, root_uv=(0, 0)):
    arm = {"name": "arm", "parent": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 700, 4], "uv": [0, 20]}]}
    arm.update(arm_extra or {})
    return {"format_version": "1.12.0", "minecraft:geometry": [{
        "description": {"identifier": "geometry.long_arm", "texture_width": 2048, "texture_height": 2048},
        "bones": [{"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [-380, 0, -4], "size": [760, 8, 8], "uv": list(root_uv)}]}, arm]}]}


def _hunt(tmp_path, model, rules=None):
    ent = tmp_path / "RP" / "models" / "entity"
    ent.mkdir(parents=True, exist_ok=True)
    (ent / "long_arm.geo.json").write_text(json.dumps(model), encoding="utf-8")
    if rules is not None:
        (tmp_path / "FORGE_RULES.json").write_text(json.dumps({"joint_limits": rules}), encoding="utf-8")
    return [f for f in issue_hunter.run_battery_a(tmp_path, emit=False) if f["code"] == "POSE_FUZZ_FAIL"]


def test_unannotated_joint_still_trips_and_asks_for_joint_limits(tmp_path):
    (hit,) = [h for h in _hunt(tmp_path, _arm_model()) if h["bone"] == "arm"]
    assert hit["measured"]["joint_limits_source"] == "none" and hit["measured"]["joint_limits_required"] is True
    assert "declare" in hit["expected_bound"]


def test_explicit_hinge_limits_in_the_geo_stop_the_false_positive(tmp_path):
    model = _arm_model({"joint_limits": {"role": "hinge", "axes": ["x"], "min": [-5, 0, 0], "max": [60, 0, 0]}})
    assert [h for h in _hunt(tmp_path, model) if h["bone"] == "arm"] == []


def test_forge_rules_joint_limits_support_name_patterns(tmp_path):
    rules = {"ar*": {"role": "hinge", "axes": ["x"], "min": [-5, 0, 0], "max": [60, 0, 0]}}
    assert [h for h in _hunt(tmp_path, _arm_model(), rules) if h["bone"] == "arm"] == []


def test_a_genuine_failure_inside_an_explicit_envelope_is_still_reported(tmp_path):
    model = _arm_model({"joint_limits": {"role": "free_rotor", "axes": ["z"]}})        # z +-180 swings the arm out to x = -700
    (hit,) = [h for h in _hunt(tmp_path, model) if h["bone"] == "arm"]
    assert hit["measured"]["joint_limits_source"] == "explicit" and hit["measured"]["joint_limits_required"] is False
    assert abs(hit["measured"]["angle_deg"]) >= 90 and hit["expected_bound"]["joint_limits"]["axes"] == ["z"]


def test_a_fault_present_at_rest_is_not_blamed_on_every_joint(tmp_path):
    clash = _arm_model(root_uv=(0, 20))                  # root and arm share a UV rectangle: UV overlap at every pose, rest included
    clash["minecraft:geometry"][0]["bones"][0]["cubes"][0]["size"] = [8, 8, 8]
    clash["minecraft:geometry"][0]["bones"][0]["cubes"][0]["origin"] = [-4, 0, -4]
    assert _hunt(tmp_path, clash) == []


def test_gate_calls_are_logged_too(project):
    server.model_validate("demo_ship", "src/models/ship.geo.json", "block")
    (r,) = rows(project, "op = 'model_validate'")
    assert (r["rung"], r["outcome"], r["ai_family"]) == (0, "PASS", "claude_code")
