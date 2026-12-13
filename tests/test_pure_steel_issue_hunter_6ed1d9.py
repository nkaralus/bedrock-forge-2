"""Auto-generated Pure Steel validator stub for issue_hunter (COMPOUND_KINEMATIC_CLIP)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-84b03ec2996ed1d9'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'COMPOUND_KINEMATIC_CLIP'
ROOT_CAUSE_RULE = 'Fix COMPOUND_KINEMATIC_CLIP in pack_RP/animations/aether_mining_tool.animation.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
