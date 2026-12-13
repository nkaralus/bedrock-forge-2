"""Auto-generated Pure Steel validator stub for visual_gate_check (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-d7b5ba3d194d0e8b'
TOOL_NAME = 'visual_gate_check'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid visual_gate_check (HANDLER) trap: image index out of range'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
