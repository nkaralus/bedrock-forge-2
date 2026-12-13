"""Auto-generated Pure Steel validator stub for studio_rig_from_reference (HANDLER)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-d5a7ce63671569eb'
TOOL_NAME = 'studio_rig_from_reference'
ERROR_CODE = 'HANDLER'
ROOT_CAUSE_RULE = 'Avoid studio_rig_from_reference (HANDLER) trap: keypoints disagree with the image silhouette (head_top 0.20 vs 0.04, foot 0.90 vs 0.92); refusing a hallucinated reading'


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
