"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-tool-forge_guide (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-a8206e2139ce1d21'
TOOL_NAME = 'mcp_tool_contracts:forge2-tool-forge_guide'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Do not retry unchanged (5x): telemetry_optimize needs repo_path of a project with telemetry/frames.jsonl; run studio_build op=collect_telemetry first'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
