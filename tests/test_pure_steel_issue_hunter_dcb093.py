"""Auto-generated Pure Steel validator stub for issue_hunter (UV_BLEED_OVERLAP)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-bd823e8991dcb093'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'UV_BLEED_OVERLAP'
ROOT_CAUSE_RULE = 'Fix UV_BLEED_OVERLAP in pack_RP/models/entity/corsair_skiff.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
