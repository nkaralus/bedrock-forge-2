"""Auto-generated Pure Steel validator stub for visual_gate (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-d93c1020b15da1db'
TOOL_NAME = 'visual_gate'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = "Avoid visual_gate (HANDLER) trap: visual gate FAILED: failed criteria ['ARTICULATED', 'TEXTURED', 'SHADED']: The mesh is a simple blocky representation lacking distinct anatomical features."


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
