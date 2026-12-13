"""Auto-generated Pure Steel validator stub for issue_hunter (DANGLING_RESOURCE_REF)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-33862a1fc18839aa'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'DANGLING_RESOURCE_REF'
ROOT_CAUSE_RULE = 'Fix DANGLING_RESOURCE_REF in pack_RP/entity/cannonball.entity.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
