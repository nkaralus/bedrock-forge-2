"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-op-generate_concept (H_PARAM)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-fb5b171e66813892'
TOOL_NAME = 'mcp_tool_contracts:forge2-op-generate_concept'
ERROR_CODE = 'H_PARAM'
ROOT_CAUSE_RULE = "Do not retry unchanged (4x): H_PARAM: <root>: Additional properties are not allowed ('description' was unexpected)"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
