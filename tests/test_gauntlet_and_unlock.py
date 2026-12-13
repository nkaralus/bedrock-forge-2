"""Tests for shop_floor --promote-bloom --requeue-traps and gauntlet_bench.py."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

MULE_ROOT = Path(__file__).resolve().parent.parent.parent / "mule-protocol"
if str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bridge.rag2_store import ensure_rag2_db, rag2_write  # noqa: E402


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_shop_floor_promote_bloom_and_requeue_traps(tmp_path: Path) -> None:
    sf = _load_script("shop_floor")
    db_path = tmp_path / "rag2.sqlite"
    sop_path = tmp_path / "SOP.md"
    sop_path.write_text("# SOP\n\n## 5. NEGATIVE RULES\n\n## 6. End\n", encoding="utf-8")

    # Seed 1 pending review_staging trap and 1 previously QUARANTINED bloom_steel ingot
    rag2_write({
        "id": "staging-trap-x",
        "domain": "review_staging",
        "title": "harness trap: visual_gate_check -> HANDLER",
        "do_not_use": "Do not call without render_rig_views",
        "payload": {"code": "HANDLER", "contract": "visual_gate_check", "status": "pending_review"},
    }, db_path=db_path)

    conn = ensure_rag2_db(db_path)
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, repo_path, ai_family, created_at, frequency_count, ticket_status)
           VALUES ('b-quar', 'package_pack', 'H_GATE', 'needs bump', '{}', '{}', 'bump version', 'demo', 'antigravity', '2026-12-13', 7, 'QUARANTINED')"""
    )
    conn.commit()
    conn.close()

    res = sf.run_shop_floor(
        limit=10,
        engine="bedrock",
        promote_bloom=True,
        requeue_traps=True,
        db_path=db_path,
        sop_path=sop_path,
        tests_dir=tmp_path / "tests",
        deterministic_verify_fn=lambda item, chosen: (True, "ok"),
    )
    assert res["requeued_traps"] == 1
    assert res["unlocked_bloom"] == 2
    assert len(res["promoted"]) == 2
    assert res["rag2_sync"]["synced_pure_steel"] == 2
    assert res["rag2_sync"]["resolved_review_staging"] == 1


def test_gauntlet_bench_dry_run_and_branch_routing_thresholds(tmp_path: Path) -> None:
    gb = _load_script("gauntlet_bench")
    db_path = tmp_path / "rag2.sqlite"
    out_dir = tmp_path / "data"

    # Simulate one failing stage (visual_gate_check) and passing stages
    def _stage(stage: str, ctx: dict, dry_run: bool) -> dict:
        if stage == "visual_gate_check":
            return {"ok": False, "error_code": "VISUAL_GATE_FAIL", "detail": "flat texture"}
        return {"ok": True}

    res = gb.run_gauntlet(tier="14b", fixtures=1, dry_run=True, db_path=db_path, out_dir=out_dir, stage_fn=_stage)
    assert res["first_pass_mcaddon_yield"] == 0.0
    assert (out_dir / "gauntlet_baseline.json").is_file()
    routing = json.loads((out_dir / "branch_routing.json").read_text(encoding="utf-8"))
    assert routing["routing"]["project_init"]["route"] == "local"
    assert routing["routing"]["visual_gate_check"]["route"] == "rung_2"
    assert routing["routing"]["visual_gate_check"]["alert"] == "MISSING_JIG_ALERT"
    assert len(routing["alerts"]) >= 1
