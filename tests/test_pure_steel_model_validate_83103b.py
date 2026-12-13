"""Auto-generated Pure Steel validator stub for model_validate (GI_2)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-8ad1b7299e83103b'
TOOL_NAME = 'model_validate'
ERROR_CODE = 'GI_2'
ROOT_CAUSE_RULE = "Avoid model_validate (GI_2) trap: PATH_TRAVERSAL '../outside.json'"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
