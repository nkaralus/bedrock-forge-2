"""Auto-generated Pure Steel validator stub for issue_hunter (PIVOT_SOCKET_DETACH)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-36a481fcd1dafe51'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'PIVOT_SOCKET_DETACH'
ROOT_CAUSE_RULE = 'Fix PIVOT_SOCKET_DETACH in pack_RP/models/entity/corsair_skiff.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
