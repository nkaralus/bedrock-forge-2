"""Auto-generated Pure Steel validator stub for mcp_tool_contracts:forge2-tool-visual_gate_check (H_GATE)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-1a1d8413a0bcacb6'
TOOL_NAME = 'mcp_tool_contracts:forge2-tool-visual_gate_check'
ERROR_CODE = 'H_GATE'
ROOT_CAUSE_RULE = 'Do not retry unchanged (2x): H_GATE: render_rig_views has not passed for this exact model version (c2fa7cbbc9761b3cbc6dd3a0-1284e393fec56790); run it first'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
