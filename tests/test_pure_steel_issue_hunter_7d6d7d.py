"""Auto-generated Pure Steel validator stub for issue_hunter (Z_FIGHTING)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-386870c14d7d6d7d'
TOOL_NAME = 'issue_hunter'
ERROR_CODE = 'Z_FIGHTING'
ROOT_CAUSE_RULE = 'Fix Z_FIGHTING in pack_RP/models/entity/steam_arc_gauntlet_fp.geo.json'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
