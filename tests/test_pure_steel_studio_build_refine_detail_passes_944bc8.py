"""Auto-generated Pure Steel validator stub for studio_build.refine_detail_passes (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-1ffb8b887a944bc8'
TOOL_NAME = 'studio_build.refine_detail_passes'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = "Avoid studio_build.refine_detail_passes (HANDLER) trap: compiled model failed kinematic audit: spine_tail_2: joint not attached to parent 'tail_2' (pivot is 0.675 px away); spine_tail_3: joint not attached to parent 'tail_3' (pivot is 0"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
