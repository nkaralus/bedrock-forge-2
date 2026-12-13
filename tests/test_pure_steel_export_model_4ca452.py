"""Auto-generated Pure Steel validator stub for export_model (GI_2)."""
from __future__ import annotations

PURE_STEEL_ID = 'pure-bbab408f1d4ca452'
TOOL_NAME = 'export_model'
ERROR_CODE = 'GI_2'
ROOT_CAUSE_RULE = "Avoid export_model (GI_2) trap: PATH_TRAVERSAL 'RP/models/entity/../evil.geo.json'"


def test_pure_steel_guard_metadata() -> None:
    assert PURE_STEEL_ID.startswith('pure-')
    assert TOOL_NAME
    assert ROOT_CAUSE_RULE
