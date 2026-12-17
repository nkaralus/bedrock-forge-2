"""Unit tests for Phase 3.5 privacy-safe friction metrics in telemetry_collector."""
from __future__ import annotations

import json

from bedrock_forge_2 import telemetry_collector as tc


def test_phase35_friction_metrics_and_no_pii() -> None:
    lines = [
        '[FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":100,"signal":"death","value":1,"bucket":"chunk:2,-3","player":"AliceRealName","uuid":"1234-5678"}',
        '[FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":120,"signal":"death","value":1,"bucket":"chunk:2,-3","player":"BobRealName"}',
        '[FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":140,"signal":"death","value":1,"bucket":"chunk:9,1"}',
        '[FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":200,"signal":"stuck","value":4.5,"player":"AliceRealName"}',
        '[FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":240,"signal":"stuck","value":7.25}',
        '[FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":300,"signal":"ui_cancel","value":1,"player":"BobRealName"}',
    ]
    ing = tc.ingest("\n".join(lines))
    assert ing["dropped"] == 0
    frames = ing["frames"]
    assert len(frames) == 6

    # Zero player names or UUIDs stored on [FORGE_TELEMETRY] friction frames
    dumped = json.dumps(frames)
    assert "AliceRealName" not in dumped
    assert "BobRealName" not in dumped
    assert "1234-5678" not in dumped
    assert all("player" not in f and "uuid" not in f for f in frames)

    summary = tc.summarize(frames)
    fm = summary["friction_metrics"]
    assert fm["death_hotspots"]["total_deaths"] == 3
    assert fm["death_hotspots"]["repeated_buckets"] == [{"bucket": "chunk:2,-3", "count": 2}]
    assert fm["stuck_duration"] == {"events": 2, "total": 11.75, "max": 7.25}
    assert fm["ui_abandonment"] == {"events": 1, "total": 1.0}
