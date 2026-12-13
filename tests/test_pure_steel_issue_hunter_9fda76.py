"""Auto-generated Pure Steel validator stub for issue_hunter (HIERARCHY_CYCLE_OR_ORPHAN)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-c1183636dc9fda76'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'HIERARCHY_CYCLE_OR_ORPHAN'
ROOT_CAUSE_RULE = 'Fix HIERARCHY_CYCLE_OR_ORPHAN in RP/models/entity/mob.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
