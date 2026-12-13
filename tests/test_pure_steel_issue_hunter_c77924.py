"""Auto-generated Pure Steel validator stub for issue_hunter (POSE_FUZZ_FAIL)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-9757ec384dc77924'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'POSE_FUZZ_FAIL'
ROOT_CAUSE_RULE = 'Fix POSE_FUZZ_FAIL in RP/models/entity/mob.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
