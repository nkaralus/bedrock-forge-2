"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-op-paint_pbr (H_PARAM)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-ead3546cd23830da'
TOOL_NAME = 'mcp_tool_contracts:forge2-op-paint_pbr'
ERROR_CODE = 'H_PARAM'
ROOT_CAUSE_RULE = "Do not retry unchanged (3x): H_PARAM: materials/head: 'teal_glow' is not one of ['iron', 'brass', 'copper', 'wood', 'stone', 'cloth', 'skin', 'rope', 'glow']"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
