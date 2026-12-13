"""Auto-generated Pure Steel validator stub for studio_build.compile_geo (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-40e7d571c77b454d'
TOOL_NAME = 'studio_build.compile_geo'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid studio_build.compile_geo (HANDLER) trap: cube UV boxes do not fit a 2048x2048 texture; reduce subdivide or part sizes'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
