"""Auto-generated Pure Steel validator stub for package_pack (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-1646460f3ba00f50'
TOOL_NAME = 'package_pack'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid package_pack (HANDLER) trap: pack preflight failed: lang: entity forge_verify:crystal_golem has no display name in RP/texts/en_US.lang (expected entity.forge_verify:crystal_golem.name); lang: spawn egg forge_v'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
