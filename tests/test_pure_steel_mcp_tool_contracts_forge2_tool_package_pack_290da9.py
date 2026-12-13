"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-tool-package_pack (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-509d43176d290da9'
TOOL_NAME = 'mcp_tool_contracts:forge2-tool-package_pack'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Do not retry unchanged (4x): pack preflight failed: lang: entity forge_verify:crystal_golem has no display name in RP/texts/en_US.lang (expected entity.forge_verify:crystal_golem.name); lan'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
