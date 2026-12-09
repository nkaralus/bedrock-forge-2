import json

import pytest

from bedrock_forge_2 import eyes, server
from bedrock_forge_2.bus import Rejected
from bedrock_forge_2.fences import FenceViolation
from bedrock_forge_2.gates import GateNotPassed

M = "src/models/ship.geo.json"


def reviewer(passed=True):
    return lambda sheet, q: eyes.Verdict(passed, "looks right" if passed else "floating mast")


def test_export_refused_before_render_then_allowed(project):
    with pytest.raises(GateNotPassed):
        server.export_model("demo_ship", M, "ship")
    assert json.loads(server.model_validate("demo_ship", M))["ok"]
    server.render_rig_views("demo_ship", M)
    assert json.loads(server.export_model("demo_ship", M, "ship"))["exported"] == "RP/models/entity/ship.geo.json"


def test_editing_after_render_invalidates_the_gate(project, block):
    server.render_rig_views("demo_ship", M)
    block["minecraft:geometry"][0]["bones"][0]["cubes"][5]["size"] = [3, 5, 3]
    (project / M).write_text(json.dumps(block))
    with pytest.raises(GateNotPassed):
        server.export_model("demo_ship", M, "ship")


def test_invalid_model_never_records_a_render_gate(project, block):
    block["minecraft:geometry"][0]["bones"][0]["cubes"][0]["size"] = [40, 8, 16]
    (project / M).write_text(json.dumps(block))
    with pytest.raises(ValueError):
        server.render_rig_views("demo_ship", M)
    with pytest.raises(GateNotPassed):
        server.export_model("demo_ship", M, "ship")


def test_package_needs_visual_pass_and_stays_fail_closed(project, monkeypatch):
    server.render_rig_views("demo_ship", M)
    server.export_model("demo_ship", M, "ship")
    with pytest.raises(GateNotPassed):
        server.package_pack("demo_ship", "0.1.0")
    monkeypatch.setattr(server, "get_reviewer", lambda: reviewer(False))
    with pytest.raises(ValueError):
        server.visual_gate_check("demo_ship", M)
    with pytest.raises(GateNotPassed):
        server.package_pack("demo_ship", "0.1.0")

    def down(sheet, q):
        raise eyes.EyesOffline("down")
    monkeypatch.setattr(server, "get_reviewer", lambda: down)
    with pytest.raises(eyes.EyesOffline):
        server.visual_gate_check("demo_ship", M)
    with pytest.raises(GateNotPassed):
        server.package_pack("demo_ship", "0.1.0")

    monkeypatch.setattr(server, "get_reviewer", lambda: reviewer(True))
    server.visual_gate_check("demo_ship", M)
    out = json.loads(server.package_pack("demo_ship", "0.1.0"))
    assert (project / out["package"]).exists()


def test_package_blocks_player_override_dropped_into_pack(project, monkeypatch):
    server.render_rig_views("demo_ship", M)
    server.export_model("demo_ship", M, "ship")
    monkeypatch.setattr(server, "get_reviewer", lambda: reviewer(True))
    server.visual_gate_check("demo_ship", M)
    bad = project / "BP" / "entities"
    bad.mkdir(parents=True)
    (bad / "p.json").write_text('{"minecraft:entity": {"description": {"identifier": "minecraft:player"}}}')
    with pytest.raises(FenceViolation):
        server.package_pack("demo_ship", "0.1.0")


def test_export_cannot_write_a_player_model_or_escape(project):
    server.render_rig_views("demo_ship", M)
    with pytest.raises(Exception):
        server.export_model("demo_ship", M, "../evil")
    with pytest.raises(Rejected):
        server.model_validate("demo_ship", "../outside.json")


def test_project_init_refuses_duplicates_and_bad_names(env):
    server.project_init("alpha")
    with pytest.raises(FileExistsError):
        server.project_init("alpha")
    with pytest.raises(Exception):
        server.project_init("Bad Name")


def test_parse_verdict_is_strict():
    assert eyes.parse_verdict("PASS\nfine").passed
    assert not eyes.parse_verdict("FAIL\nbad").passed
    assert not eyes.parse_verdict("Looks good to me!").passed
