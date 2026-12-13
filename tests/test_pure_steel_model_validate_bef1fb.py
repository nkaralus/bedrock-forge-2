"""Auto-generated Pure Steel validator stub for model_validate (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-df5a3be738bef1fb'
TOOL_NAME = 'model_validate'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid model_validate (HANDLER) trap: STALE_MCP_SERVER: src/bedrock_forge_2/*.py changed on disk since MCP server boot; restart the MCP server before running build tools.'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
