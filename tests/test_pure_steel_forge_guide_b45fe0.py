"""Auto-generated Pure Steel validator stub for forge_guide (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-623c3b3e48b45fe0'
TOOL_NAME = 'forge_guide'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid forge_guide (HANDLER) trap: telemetry_optimize needs repo_path of a project with telemetry/frames.jsonl; run studio_build op=collect_telemetry first'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
