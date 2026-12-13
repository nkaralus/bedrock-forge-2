"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-tool-model_validate (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-8ea5605c2d374cf8'
TOOL_NAME = 'mcp_tool_contracts:forge2-tool-model_validate'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Do not retry unchanged (6x): STALE_MCP_SERVER: src/bedrock_forge_2/*.py changed on disk since MCP server boot; restart the MCP server before running build tools.'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
