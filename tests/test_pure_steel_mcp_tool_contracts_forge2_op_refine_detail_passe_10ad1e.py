"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-op-refine_detail_passes (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-4483b3beb810ad1e'
TOOL_NAME = 'mcp_tool_contracts:forge2-op-refine_detail_passes'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = "Do not retry unchanged (8x): compiled model failed kinematic audit: spine_tail_2: joint not attached to parent 'tail_2' (pivot is 0.675 px away); spine_tail_3: joint not attached to parent "


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
