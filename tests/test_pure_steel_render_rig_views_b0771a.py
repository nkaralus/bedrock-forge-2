"""Auto-generated Pure Steel validator stub for render_rig_views (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-0657601340b0771a'
TOOL_NAME = 'render_rig_views'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = "Avoid render_rig_views (HANDLER) trap: model is invalid, fix model_validate errors first: bounds [34, 52, 17.0] exceed 30.0 px for kind 'block'"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
