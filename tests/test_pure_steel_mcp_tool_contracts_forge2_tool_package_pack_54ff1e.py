"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-tool-package_pack (H_GATE)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-d094d4ff3654ff1e'
TOOL_NAME = 'mcp_tool_contracts:forge2-tool-package_pack'
ERROR_CODE = 'H_GATE'
ROOT_CAUSE_RULE = 'Do not retry unchanged (7x): H_GATE: visual_gate_check has not passed for this exact model version (ff06f241fa77223d3a72fba4-95eceb6852d6631b); run it first'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
