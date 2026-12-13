"""Auto-generated Pure Steel validator stub for issue_hunter (MOLANG_QUERY_OR_LINK_BROKEN)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-9dc76999a47f819d'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'MOLANG_QUERY_OR_LINK_BROKEN'
ROOT_CAUSE_RULE = 'Fix MOLANG_QUERY_OR_LINK_BROKEN in pack_RP/entity/cannonball.entity.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
