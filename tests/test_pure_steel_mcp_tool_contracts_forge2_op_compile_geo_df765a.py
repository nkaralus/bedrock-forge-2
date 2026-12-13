"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-op-compile_geo (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-f67a918ef6df765a'
TOOL_NAME = 'mcp_tool_contracts:forge2-op-compile_geo'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Do not retry unchanged (2x): cube UV boxes do not fit a 2048x2048 texture; reduce subdivide or part sizes'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
