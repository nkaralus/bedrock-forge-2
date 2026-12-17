"""Phase 3.3 telemetry fence & rolling-window tests (GI_1..GI_3, malformed frames, p50/p95)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bedrock_forge_2 import bus, pack, telemetry_collector as tc


def test_telemetry_rolling_window_and_malformed_drop() -> None:
    raw = "\n".join([
        "[FORGE_TELEMETRY]not-json",
        '[FORGE_TELEMETRY]{"v":1,"kind":"tick","tick":-5,"ms":1.0,"entities":1}',
        *[
            f'[FORGE_TELEMETRY]{{"v":1,"kind":"tick","tick":{100 + i * 20},"ms":{1.0 + i},"script_ms":{0.5 + i * 0.2},"wall_tick_ms":50.0,"entities":{10 + i}}}'
            for i in range(10)
        ],
    ])
    ing = tc.ingest(raw)
    assert ing["dropped"] == 2
    assert len(ing["frames"]) == 10
    s = tc.summarize(ing["frames"], budget_ms=5.0)
    assert s["tick_ms"]["p50"] == 5.0
    assert s["tick_ms"]["p95"] == 10.0


def test_gi_fence_blocks_cross_project_config_push(tmp_path: Path) -> None:
    proj = tmp_path / "demo_proj"
    proj.mkdir()
    outside = tmp_path / "outside.json"

    # GI_2 / PathGuard refuses writes outside the resolved project root
    with pytest.raises(Exception):
        pack.write_text(proj, "../outside.json", "{}")
    assert not outside.exists()

    # GI_1..GI_3 bus frame excludes untyped_variables / relative_paths_up_tree / cross_subnet_queries
    b = bus.Bus()
    frame = b.frame("telemetry_frame", "%TelemetryCollector")
    assert frame.block["subnet"] == "10.2.2.0/24"
    assert "relative_paths_up_tree" in frame.block["exclude"]
    assert "cross_subnet_queries" in frame.block["exclude"]
    assert json.loads(tc.dumps_jsonl([{"kind": "tick", "tick": 1, "ms": 1.0, "entities": 1}]).splitlines()[0])["frame"]["target"] == "%TelemetryCollector"


def test_ingest_real_120929_line_and_split_line() -> None:
    # Real line from ContentLog2026-12-17_12-09-29_1.txt (legacy forge_telemetry.js) vs 51f55d0 telemetry_reporter.js
    raw = "\n".join([
        '12:10:11[Scripting][warning]-FORGE_TEL {"v":1,"kind":"tick","tick":16010,"ms":49.97,"entities":30,"players":1}',
        '12:10:12[Scripting][warning]-[FORGE_TELEMETRY]{"v":1,"kind":"tick","tick":16030,"ms":0.42,"script_ms":0.42,"wall_tick_ms":50.01,"entities":30,"players":1}',
    ])
    ing = tc.ingest(raw)
    assert ing["dropped"] == 0
    assert len(ing["frames"]) == 2
    assert ing["frames"][0]["ms"] == 49.97
    assert ing["frames"][1]["wall_tick_ms"] == 50.01
    assert ing["frames"][1]["script_ms"] == 0.42
