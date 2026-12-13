"""Auto-generated Pure Steel validator stub for studio_build.generate_concept (H_PARAM)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-3ef334b65c5e622e'
TOOL_NAME = 'studio_build.generate_concept'
ERROR_CODE = 'H_PARAM'
ROOT_CAUSE_RULE = "Avoid studio_build.generate_concept (H_PARAM) trap: H_PARAM: <root>: Additional properties are not allowed ('description' was unexpected)"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
