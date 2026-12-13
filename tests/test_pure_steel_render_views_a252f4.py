"""Auto-generated Pure Steel validator stub for render_views (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-cd4fc988a5a252f4'
TOOL_NAME = 'render_views'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = "Avoid render_views (HANDLER) trap: model is invalid, fix model_validate errors first: bounds [40, 12, 16] exceed 30.0 px for kind 'block'; UV boxes 0 and 1 overlap; UV boxes 0 and 2 overlap; UV boxes 0 and 3 overlap"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
