"""Unit tests for GDK duplicate-UUID shadowing, compile_geo joint_tolerance, and deterministic defect classifier."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bedrock_forge_2 import os_profile, preflight, render, server


def test_gdk_duplicate_uuid_shadowing_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    appdata = tmp_path / "AppData" / "Roaming"
    shared_bp = appdata / "Minecraft Bedrock" / "Users" / "Shared" / "games" / "com.mojang" / "development_behavior_packs" / "sentinel_bp"
    user_bp = appdata / "Minecraft Bedrock" / "Users" / "999999" / "games" / "com.mojang" / "development_behavior_packs" / "sentinel_bp"
    shared_bp.mkdir(parents=True)
    user_bp.mkdir(parents=True)

    uid = "74bc1048-b730-544b-a069-3f536732e5ee"
    (shared_bp / "manifest.json").write_text(json.dumps({"format_version": 2, "header": {"uuid": uid, "version": [0, 1, 1]}}), encoding="utf-8")
    (user_bp / "manifest.json").write_text(json.dumps({"format_version": 2, "header": {"uuid": uid, "version": [0, 2, 1]}}), encoding="utf-8")

    monkeypatch.setenv("APPDATA", str(appdata))
    roots = os_profile.gdk_com_mojang_roots()
    assert len(roots) == 2

    dups = os_profile.find_duplicate_pack_uuids(roots=roots)
    assert len(dups) == 1
    assert dups[0]["uuid"] == uid
    assert [e["version"] for e in dups[0]["entries"]] == [[0, 1, 1], [0, 2, 1]]

    proj = tmp_path / "proj"
    (proj / "BP").mkdir(parents=True)
    (proj / "BP" / "manifest.json").write_text(json.dumps({"format_version": 2, "header": {"uuid": uid, "version": [0, 2, 1]}}), encoding="utf-8")
    errs = preflight.check_duplicate_pack_uuids(proj, roots=roots)
    assert len(errs) == 1
    assert "shadowing: duplicate pack uuid" in errs[0]


def test_compile_geo_joint_tolerance_and_rejection_messages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    server.project_init("cg_test")
    server.studio_build("create_rig", {"name": "bot", "template": "biped"}, "cg_test")

    out = json.loads(server.studio_build("compile_geo", {"rig": "bot", "kind": "entity", "joint_tolerance": 0.5}, "cg_test"))
    assert out["rig"] == "bot"

    with pytest.raises(ValueError, match="H_PARAM"):
        server.studio_build("compile_geo", {"name": "bot", "template": "biped"}, "cg_test")


def test_classify_model_defects_all_five_labels() -> None:
    def _doc(bones, vb=(2.0, 2.0)):
        return {
            "format_version": "1.12.0",
            "minecraft:geometry": [{
                "description": {
                    "identifier": "geometry.defect_test",
                    "texture_width": 64,
                    "texture_height": 64,
                    "visible_bounds_width": vb[0],
                    "visible_bounds_height": vb[1],
                    "visible_bounds_offset": [0, 1.0, 0],
                },
                "bones": bones,
            }],
        }

    # 1. CLEAN
    clean = _doc([{"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 4, 4], "uv": [0, 0]}]}])
    r_clean = render.classify_model_defects(clean)
    assert r_clean["defect_code"] == "CLEAN"
    assert r_clean["needs_vision_review"] is False

    # 2. AABB_INTERSECTION
    aabb = _doc([
        {"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]}]},
        {"name": "arm", "parent": "root", "pivot": [2, 2, 2], "cubes": [{"origin": [2, 0, 0], "size": [4, 4, 4], "uv": [16, 0]}]},
    ])
    assert "AABB_INTERSECTION" in render.classify_model_defects(aabb)["codes"]

    # 3. COPLANAR_Z_FIGHT
    zfight = _doc([
        {"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]}]},
        {"name": "arm", "parent": "root", "pivot": [4, 2, 2], "cubes": [{"origin": [4.001, 0, 0], "size": [4, 4, 4], "uv": [16, 0]}]},
    ])
    assert "COPLANAR_Z_FIGHT" in render.classify_model_defects(zfight)["codes"]

    # 4. VIEWPORT_BOUNDS_CLIP
    clip = _doc([{"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 40, 4], "uv": [0, 0]}]}], vb=(1.0, 1.0))
    assert "VIEWPORT_BOUNDS_CLIP" in render.classify_model_defects(clip)["codes"]

    # 5. DETACHED_HIERARCHY
    detached = _doc([
        {"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 4, 4], "uv": [0, 0]}]},
        {"name": "arm", "parent": "root", "pivot": [10, 10, 10], "cubes": [{"origin": [10, 10, 10], "size": [2, 4, 2], "uv": [16, 0]}]},
    ])
    assert "DETACHED_HIERARCHY" in render.classify_model_defects(detached)["codes"]


def test_visual_gate_check_surfaces_defect_classification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    server.project_init("vgc_test")
    server.studio_build("create_rig", {"name": "bot", "template": "humanoid"}, "vgc_test")
    server.studio_build("compile_geo", {"rig": "bot", "kind": "entity"}, "vgc_test")
    server.studio_build("paint_pbr", {"rig": "bot", "name": "bot"}, "vgc_test")
    server.render_rig_views("vgc_test", "src/models/bot.geo.json", kind="entity", mode="views")
    out = json.loads(server.visual_gate_check("vgc_test", "src/models/bot.geo.json", kind="entity", mode="views"))
    assert out["passed"] is True
    dc = out["defect_classification"]
    assert dc["defect_code"] in ("CLEAN", "AABB_INTERSECTION")
    assert isinstance(dc["needs_vision_review"], bool)
