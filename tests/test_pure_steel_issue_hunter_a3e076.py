"""Auto-generated Pure Steel validator stub for issue_hunter (SCALE_BOUND_FAIL)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-7e2beadf00a3e076'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'SCALE_BOUND_FAIL'
ROOT_CAUSE_RULE = 'Fix SCALE_BOUND_FAIL in pack_RP/models/entity/airship_part.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
