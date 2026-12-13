"""Auto-generated Pure Steel validator stub for visual_gate_check (H_GATE)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-2e2aedbe65f4ca77'
TOOL_NAME = 'visual_gate_check'
ERROR_CODE = 'H_GATE'
ROOT_CAUSE_RULE = 'Avoid visual_gate_check (H_GATE) trap: H_GATE: render_rig_views has not passed for this exact model version (c2fa7cbbc9761b3cbc6dd3a0-1284e393fec56790); run it first'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
