"""Auto-generated Pure Steel validator stub for project_init (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-3f9a83fd28cfacd9'
TOOL_NAME = 'project_init'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = "Avoid project_init (HANDLER) trap: project 'alpha' already exists"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
