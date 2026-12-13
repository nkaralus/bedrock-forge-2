"""Auto-generated Pure Steel validator stub for project_init (GI_2)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-be221657ad28d0c3'
TOOL_NAME = 'project_init'
ERROR_CODE = 'GI_2'
ROOT_CAUSE_RULE = "Avoid project_init (GI_2) trap: PATH_TRAVERSAL '../x'"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
