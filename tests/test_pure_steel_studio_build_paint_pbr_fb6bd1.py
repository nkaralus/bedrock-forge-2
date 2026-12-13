"""Auto-generated Pure Steel validator stub for studio_build.paint_pbr (H_PARAM)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-c31d6fc790fb6bd1'
TOOL_NAME = 'studio_build.paint_pbr'
ERROR_CODE = 'H_PARAM'
ROOT_CAUSE_RULE = "Avoid studio_build.paint_pbr (H_PARAM) trap: H_PARAM: materials/head: 'teal_glow' is not one of ['iron', 'brass', 'copper', 'wood', 'stone', 'cloth', 'skin', 'rope', 'glow']"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
