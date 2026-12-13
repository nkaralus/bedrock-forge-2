"""Auto-generated Pure Steel validator stub for env_probe (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-66501f3b2486e5bb'
TOOL_NAME = 'env_probe'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid env_probe (HANDLER) trap: no'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
