"""Tests for canonical render_rig_views defect_code/CODE_ALIASES and scripts/ingest_live_telemetry.py."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from bedrock_forge_2 import render, server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_canonical_defect_codes_and_aliases(tmp_path, monkeypatch):
    assert render.DEFECT_CODES == (
        "CLEAN",
        "AABB_INTERSECTION",
        "COPLANAR_Z_FIGHT",
        "VIEWPORT_BOUNDS_CLIP",
        "DETACHED_HIERARCHY",
        "EYE_RELIEF_VIOLATION",
    )
    assert render.normalize_defect_code(None) == "CLEAN"
    assert render.normalize_defect_code("ok") == "CLEAN"
    assert render.normalize_defect_code("z-fighting") == "COPLANAR_Z_FIGHT"
    assert render.normalize_defect_code("aabb_overlap") == "AABB_INTERSECTION"
    assert render.normalize_defect_code("uv_canvas_overflow") == "VIEWPORT_BOUNDS_CLIP"
    assert render.normalize_defect_code("pivot_socket_detach") == "DETACHED_HIERARCHY"
    assert render.normalize_defect_code("eye_relief") == "EYE_RELIEF_VIOLATION"
    with pytest.raises(ValueError, match="unknown defect_code"):
        render.normalize_defect_code("BOGUS_DEFECT")

    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("alias_demo")
    server.studio_build("compile_geo_archetype", {"name": "bot", "archetype": "biped", "kind": "entity"}, "alias_demo")
    rv = json.loads(server.render_rig_views("alias_demo", "src/models/bot.geo.json", kind="entity", mode="turntable", frames=4))
    assert rv["defect_code"] == "CLEAN"


def test_ingest_live_telemetry_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("tel_proj")

    log_dir = tmp_path / "bedrock_logs"
    log_dir.mkdir(parents=True)
    older = log_dir / "ContentLog2026-12-16_01-00-00_1.txt"
    older.write_text("noise\n", encoding="utf-8")
    newer = log_dir / "ContentLog2026-12-16_02-00-00_1.txt"
    newer.write_text(
        '[Scripting] [FORGE_TELEMETRY]{"v":1,"kind":"tick","tick":20,"tick_ms":2.4,"entities":18,"players":1}\n'
        '[Scripting] [FORGE_TELEMETRY]{"v":1,"kind":"tick","tick":40,"tick_ms":3.1,"entities":22,"players":1}\n'
        '[Scripting] [FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":40,"signal":"stuck","value":1,"player":"HiddenPlayer","uuid":"abcd-1234"}\n',
        encoding="utf-8",
    )

    ing = _load_script("ingest_live_telemetry")
    assert ing.find_latest_content_log(log_dir) == newer
    res = ing.run_ingest("tel_proj", log_dir=log_dir, budget_ms=5.0)
    assert res["ok"] is True
    assert res["frames"] == 3
    assert res["dropped"] == 0
    assert res["bus"] == {"subnet": "10.2.2.0/24", "node": "%TelemetryCollector", "ref": "10.2.2.17"}
    assert res["tick_ms"]["p95"] >= 2.4
    assert res["entities"]["max"] == 22
    assert res["friction"]["stuck"] == 1
    assert res["lod_advice"]
    frames_raw = (tmp_path / "tel_proj" / "telemetry" / "frames.jsonl").read_text(encoding="utf-8")
    assert "HiddenPlayer" not in frames_raw and "abcd-1234" not in frames_raw
