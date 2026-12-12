"""Tests for subnetbus v1.1.0 WAL state, scene_sha256 drift detection, 3D Registry.sync_nodes, and rag_remediation."""
import json

from bedrock_forge_2 import server, wal_bridge


def test_wal_revision_and_drift_detection(project):
    r1 = wal_bridge.record_mutation(project, "project_init", "initial")
    assert r1["revision_id"] == 1
    assert (project / ".forge_bus.sqlite").is_file()
    assert wal_bridge.check_drift(project)["drifted"] is False

    # Out-of-band manual edit under BP/ triggers drift
    (project / "BP" / "drift_test.json").write_text('{"manual": true}\n', encoding="utf-8")
    d = wal_bridge.check_drift(project)
    assert d["drifted"] is True and d["expected_sha256"] != d["actual_sha256"]

    # Recording a new mutation resolves drift and increments revision_id
    r2 = wal_bridge.record_mutation(project, "package_pack", "synced")
    assert r2["revision_id"] == 2
    assert wal_bridge.check_drift(project)["drifted"] is False


def test_sync_geo_nodes_and_rag_remediation(project, block):
    rep = wal_bridge.sync_geo_nodes(block)
    assert rep["synced"] == 1 and rep["subnet"] == "10.2.2.0/24"

    rem = wal_bridge.build_rag_remediation("model_validate", "floating parts: cubes do not form one connected body")
    assert rem["gate"] == "model_validate"
    assert "overlap" in rem["rule"]
    assert rem["computed_valid_patch"]["action"] == "overlap_parent"


def test_visual_gate_remediation_and_package_release_checkpoint(project, monkeypatch):
    from bedrock_forge_2 import eyes
    m = "src/models/ship.geo.json"
    server.render_rig_views("demo_ship", m)
    monkeypatch.setattr(server, "get_reviewer", lambda: (lambda sheet, q: eyes.Verdict(False, "flat or unshaded albedo")))
    import pytest
    with pytest.raises(ValueError, match="rag_remediation"):
        server.visual_gate_check("demo_ship", m)

    monkeypatch.setattr(server, "get_reviewer", lambda: (lambda sheet, q: eyes.Verdict(True, "ok")))
    res = json.loads(server.visual_gate_check("demo_ship", m))
    assert res["passed"] is True
    server.export_model("demo_ship", m, "ship")
    pkg = json.loads(server.package_pack("demo_ship", "0.1.0"))
    assert pkg["revision_id"] >= 3 and pkg["scene_sha256"]
    assert wal_bridge.check_drift(project)["drifted"] is False


def test_visual_gate_deterministic_without_eyes_and_per_face_uv(project):
    from bedrock_forge_2 import quality
    m = "src/models/ship.geo.json"
    server.render_rig_views("demo_ship", m)
    res = json.loads(server.visual_gate_check("demo_ship", m))
    assert res["passed"] is True
    assert "deterministic" in res["reason"]
    # Verify per-face UV dict does not raise KeyError
    rects = quality._face_rects({"minecraft:geometry": [{"bones": [{"name": "b", "cubes": [{"size": [2, 2, 2], "uv": {"north": {"uv": [0, 0], "uv_size": [2, 2]}}}]}]}]})
    assert rects == [("b", "north", (0, 0, 2, 2))]
