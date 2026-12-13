"""Auto-generated Pure Steel validator stub for issue_hunter (UNCOMMITTED_EXPORT)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-cbdf4bf20a60f64d'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'UNCOMMITTED_EXPORT'
ROOT_CAUSE_RULE = 'Fix UNCOMMITTED_EXPORT in RP/models/entity/mob.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
