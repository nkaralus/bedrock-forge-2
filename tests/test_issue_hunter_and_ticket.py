"""Tests for L3_VISUAL ShopTicket, Issue Hunter Battery A & C, and 10-tool MCP cap."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from bedrock_forge_2 import server


def _load_issue_hunter():
    p = Path(__file__).resolve().parent.parent / "scripts" / "issue_hunter.py"
    spec = importlib.util.spec_from_file_location("issue_hunter", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mcp_tool_cap_preserved() -> None:
    tools = server.mcp._tool_manager.list_tools()
    assert len(tools) <= 10


def test_model_validate_rejection_emits_l3_visual_shop_ticket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")

    server.project_init("bad_proj")
    proj = tmp_path / "projects" / "bad_proj"
    # Invalid block geometry (cube > 30px bound)
    bad_geo = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.bad", "texture_width": 16, "texture_height": 16},
            "bones": [{"name": "body", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [64, 64, 64], "uv": [0, 0]}]}],
        }],
    }
    (proj / "src" / "models" / "bad.geo.json").write_text(json.dumps(bad_geo), encoding="utf-8")
    out = json.loads(server.model_validate("bad_proj", "src/models/bad.geo.json", "block"))
    assert out["ok"] is False
    tkt = out["shop_ticket"]
    assert tkt["schema"] == "mule.shop_ticket/v1"
    assert tkt["fault"]["layer"] == "L3_VISUAL"
    assert tkt["fault"]["code"] == "MODEL_VALIDATE_FAIL"


def test_issue_hunter_battery_a_and_c_and_forge_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")

    proj = tmp_path / "projects" / "hunt_proj"
    ent_dir = proj / "RP" / "models" / "entity"
    ent_dir.mkdir(parents=True)
    (proj / "BP").mkdir(parents=True)
    # Coplanar z-fighting (< 0.001 px) on x axis between two overlapping cubes
    geo = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.zfight", "texture_width": 64, "texture_height": 64},
            "bones": [{
                "name": "head",
                "pivot": [0, 0, 0],
                "cubes": [
                    {"origin": [0.0, 0.0, 0.0], "size": [8.0, 8.0, 8.0], "uv": [0, 0]},
                    {"origin": [0.0005, 0.0, 0.0], "size": [8.0, 8.0, 8.0], "uv": [0, 0]},
                ],
            }],
        }],
    }
    (ent_dir / "zfight.geo.json").write_text(json.dumps(geo), encoding="utf-8")
    # Orphan temp file for Battery C
    (proj / "RP" / "stale.tmp").write_text("leftover", encoding="utf-8")

    ih = _load_issue_hunter()
    res = ih.hunt_project(proj, check_locks=False, emit=True)
    assert res["battery_a_count"] >= 1
    assert res["battery_c_count"] >= 2  # orphan temp + uncommitted export

    # Verify forge_status(hunt=True) invokes issue_hunter
    status = json.loads(server.forge_status(hunt=True))
    assert "issue_hunter" in status
    assert status["issue_hunter"]["total_issues"] >= 3
