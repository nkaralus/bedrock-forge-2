"""Tests for COPLANAR_EPSILON (0.005) auto-nudge and 1 px UV / render-box margin clamps."""
from __future__ import annotations

import json

from bedrock_forge_2 import geometry, mesh_compiler as M, server


def test_coplanar_epsilon_is_0_005_and_nudges_near_coplanar_cubes():
    assert M.COPLANAR_EPSILON == 0.005
    # Base hull + a plate whose inner face is 0.003 px (< 0.005) from the hull's +X face
    doc = M.run("mesh_bevel_chamfer", None, {
        "model": "m", "bone": "body", "origin": [-4, 0, -4], "width": 8, "height": 8, "depth": 8,
        "chamfer_size": 1, "chamfer_steps": 1,
    }, "m")[0]
    out, summary = M.run("mesh_bevel_chamfer", doc, {
        "model": "m", "bone": "plate", "parent": "body", "origin": [4.003, 1, -2], "width": 2, "height": 4, "depth": 4,
        "chamfer_size": 0.5, "chamfer_steps": 1, "pivot": [4, 3, 0],
    }, "m")
    assert summary["coplanar_nudges"] >= 1
    assert len(summary["coplanar_clamps"]) >= 1
    assert summary["coplanar_clamps"][0]["nudge"] == 0.005
    assert geometry.inspect_coplanar_z_fight(out) is None
    assert geometry.inspect_coplanar_z_fight(out, scales=(1.0,), eps=0.005) is None


def test_compile_geo_auto_nudges_coplanar_parts(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("coplanar_demo")
    server.studio_build("create_rig", {
        "name": "bot",
        "parts": [
            {"id": "body", "parent": None, "min": [-4, 0, -4], "size": [8, 8, 8], "pivot": [0, 4, 0]},
            {"id": "arm", "parent": "body", "min": [4.002, 2, -2], "size": [4, 4, 4], "pivot": [4, 4, 0]},
        ],
        "overwrite": True,
    }, "coplanar_demo")
    res = json.loads(server.studio_build("compile_geo", {"rig": "bot", "kind": "entity"}, "coplanar_demo"))
    assert res["coplanar_nudges"] >= 1
    assert res["coplanar_clamps"][0]["nudge"] == 0.005
    geo = json.loads((tmp_path / "coplanar_demo" / "src" / "models" / "bot.geo.json").read_text(encoding="utf-8"))
    assert geometry.inspect_coplanar_z_fight(geo) is None
    assert geometry.inspect_coplanar_z_fight(geo, scales=(1.0,), eps=0.005) is None


def test_mesh_auto_uv_enforces_1px_margin_and_render_box_clamp():
    doc = M.run("mesh_bevel_chamfer", None, {
        "model": "w", "bone": "body", "origin": [-20, 0, -20], "width": 40, "height": 40, "depth": 40,
        "chamfer_size": 2, "chamfer_steps": 1,
    }, "w")[0]
    # Deliberately shrink visible_bounds so it clips, then run mesh_auto_uv
    doc["minecraft:geometry"][0]["description"]["visible_bounds_width"] = 1.0
    doc["minecraft:geometry"][0]["description"]["visible_bounds_height"] = 1.0
    assert geometry.inspect_viewport_bounds_clip(doc) is not None

    out, summary = M.run("mesh_auto_uv", doc, {"model": "w"}, "w")
    assert summary["uv_margin_px"] == 1
    assert summary["render_box_clamped"] is True
    assert geometry.inspect_viewport_bounds_clip(out) is None

    tw, th = summary["texture"]
    for _b, c in geometry.cubes_of(out["minecraft:geometry"][0]):
        r = geometry._uv_rect(c)
        assert r[0] >= 1 and r[1] >= 1 and r[2] <= tw - 1 and r[3] <= th - 1
