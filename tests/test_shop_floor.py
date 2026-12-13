"""Tests for Autonomous Shop-Floor Loop (OPEN -> PATCHED -> DUAL_VERIFIED -> PURE_STEEL | QUARANTINED)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

MULE_ROOT = Path(__file__).resolve().parent.parent.parent / "mule-protocol"
if str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bridge.rag2_store import ensure_rag2_db  # noqa: E402


def _load_shop_floor():
    p = Path(__file__).resolve().parent.parent / "scripts" / "shop_floor.py"
    spec = importlib.util.spec_from_file_location("shop_floor", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_shop_floor_promotes_valid_and_quarantines_rejected(tmp_path: Path) -> None:
    sf = _load_shop_floor()
    db_path = tmp_path / "rag2.sqlite"
    sop_path = tmp_path / "SOP.md"
    sop_path.write_text("# SOP\n\n## 5. NEGATIVE RULES\n\n## 6. End\n", encoding="utf-8")

    conn = ensure_rag2_db(db_path)
    # 1. Has computed_valid_patch -> should promote to PURE_STEEL
    tkt_ok = {
        "schema": "mule.shop_ticket/v1",
        "ticket_id": "tkt-ok",
        "fault": {"layer": "L3_VISUAL", "gate": "model_validate", "code": "AABB_INTERSECTION", "severity": "ERROR", "message": "overlap"},
        "locus": {"target_file": "ship.geo.json", "entity_or_bone": "wing"},
        "remediation": {"computed_valid_patch": {"action": "overlap_parent", "min_overlap_px": 0.5}},
    }
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, created_at, frequency_count, ticket_status)
           VALUES ('b-ok', 'model_validate', 'AABB_INTERSECTION', 'overlap', ?, '{}', 'snap wing', '2026-12-13', 3, 'OPEN')""",
        (json.dumps(tkt_ok),),
    )
    # 2. No patch & builder fails 3 attempts -> QUARANTINED
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, created_at, frequency_count, ticket_status)
           VALUES ('b-fail', 'model_validate', 'DETACHED_HIERARCHY', 'floating', '{}', '{}', 'attach part', '2026-12-13', 1, 'OPEN')""",
    )
    conn.commit()
    conn.close()

    with pytest.raises(ValueError, match="must differ"):
        sf.run_shop_floor(db_path=db_path, builder_family="antigravity", inspector_family="antigravity")

    res = sf.run_shop_floor(
        limit=10,
        dry_run=False,
        builder_family="antigravity",
        inspector_family="claude_code",
        db_path=db_path,
        sop_path=sop_path,
        tests_dir=tmp_path / "tests",
        deterministic_verify_fn=lambda item, chosen: (True, "ok"),
    )
    assert res["promoted"] == ["b-ok"]
    assert res["quarantined"] == ["b-fail"]

    c = ensure_rag2_db(db_path)
    st_ok = c.execute("SELECT ticket_status, builder_ai_family, inspector_ai_family FROM bloom_steel WHERE id = 'b-ok'").fetchone()
    st_fail = c.execute("SELECT ticket_status FROM bloom_steel WHERE id = 'b-fail'").fetchone()
    rec_cnt = c.execute("SELECT COUNT(*) FROM rag_recipes_fts").fetchone()[0]
    c.close()
    assert st_ok == ("PURE_STEEL", "antigravity", "claude_code")
    assert st_fail == ("QUARANTINED",)
    assert rec_cnt >= 1
