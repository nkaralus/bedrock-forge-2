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
           VALUES ('b-fail', 'model_validate', 'CUSTOM_UNSYNTHESIZABLE_TRAP', 'unknown trap', '{}', '{}', 'manual fix', '2026-12-13', 1, 'OPEN')""",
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


def test_shop_floor_bedrock_scoping_rungs_and_dedup(tmp_path: Path) -> None:
    sf = _load_shop_floor()
    db_path = tmp_path / "rag2.sqlite"
    sop_path = tmp_path / "SOP.md"
    sop_path.write_text("# SOP\n\n## 5. NEGATIVE RULES\n\n## 6. End\n", encoding="utf-8")
    conn = ensure_rag2_db(db_path)

    # 1. cascade-godot ticket should be ignored when engine="bedrock"
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, repo_path, created_at, frequency_count, ticket_status)
           VALUES ('b-cg', 'cascade_hunt:BATTERY_B', 'AABB_INTERSECTION', 'godot', '{}', '{}', 'fix', 'C:/Users/Nkara/cascade-godot', '2026-12-13', 9, 'OPEN')"""
    )
    # 2. Rung 1 local specialist ticket (GI_3)
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, repo_path, created_at, frequency_count, ticket_status)
           VALUES ('b-r1', 'model_validate', 'GI_3', 'path error', '{}', '{}', 'fix path', 'demo_bedrock', '2026-12-13', 5, 'OPEN')"""
    )
    # 3. Sibling duplicate of b-r1 (same tool, bone, code) -> skipped by dedup
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, repo_path, created_at, frequency_count, ticket_status)
           VALUES ('b-r1-dup', 'model_validate', 'GI_3', 'path error 2', '{}', '{}', 'fix path', 'demo_bedrock', '2026-12-13', 2, 'OPEN')"""
    )
    conn.commit()
    conn.close()

    res = sf.run_shop_floor(
        limit=15,
        engine="bedrock",
        dry_run=False,
        db_path=db_path,
        sop_path=sop_path,
        tests_dir=tmp_path / "tests",
        rung1_fn=lambda tkt, attempt: (True, '{"fixed": true}'),
        deterministic_verify_fn=lambda item, chosen: (True, "ok"),
    )
    assert res["promoted"] == ["b-r1"]
    assert res["dedup_skipped"] == ["b-r1-dup"]
    assert res["rung_counts"]["rung_1"] == 1
    assert "b-cg" not in res["promoted"] and "b-cg" not in res["quarantined"]


def test_shop_floor_execute_live_graceful_offline_escalation_and_patch_synthesis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sf = _load_shop_floor()
    db_path = tmp_path / "rag2.sqlite"
    sop_path = tmp_path / "SOP.md"
    sop_path.write_text("# SOP\n\n## 5. NEGATIVE RULES\n\n## 6. End\n", encoding="utf-8")
    conn = ensure_rag2_db(db_path)
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, repo_path, ai_family, created_at, frequency_count, ticket_status)
           VALUES ('b-live', 'model_validate', 'GI_3', 'offline test', '{}', '{}', 'fix gi3', 'demo_bedrock', 'antigravity', '2026-12-13', 4, 'OPEN')"""
    )
    conn.commit()
    conn.close()

    # Point local LLM to a closed port so Rung 1 gracefully escalates to Rung 2
    monkeypatch.setenv("FORGE2_LOCAL_LLM_URL", "http://127.0.0.1:59999")
    res = sf.run_shop_floor(
        limit=5,
        engine="bedrock",
        execute_live=True,
        db_path=db_path,
        sop_path=sop_path,
        tests_dir=tmp_path / "tests",
        builder_fn=lambda tkt, attempt: (True, '{"action":"patch_rig","fixed":true}'),
        deterministic_verify_fn=lambda item, chosen: (True, "ok"),
    )
    assert res["execute_live"] is True
    assert res["promoted"] == ["b-live"]
    assert res["rung_counts"]["rung_2"] >= 1

    c = ensure_rag2_db(db_path)
    golden = c.execute("SELECT golden_packet_json FROM rag_recipes_fts WHERE error_code = 'GI_3'").fetchone()[0]
    bt_cnt = c.execute("SELECT COUNT(*) FROM branch_telemetry WHERE tool_branch = 'model_validate'").fetchone()[0]
    c.close()
    assert json.loads(golden)["fixed"] is True
    assert bt_cnt >= 1


def test_shop_floor_rung0_synthesizer_and_ephemeral_llama_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sf = _load_shop_floor()
    db_path = tmp_path / "rag2.sqlite"
    sop_path = tmp_path / "SOP.md"
    sop_path.write_text("# SOP\n\n## 5. NEGATIVE RULES\n\n## 6. End\n", encoding="utf-8")

    conn = ensure_rag2_db(db_path)
    tkt = {
        "schema": "mule.shop_ticket/v1",
        "fault": {"layer": "L3_VISUAL", "gate": "model_validate", "code": "COPLANAR_Z_FIGHT", "severity": "ERROR", "message": "coplanar"},
        "locus": {"target_file": "ship.geo.json", "entity_or_bone": "wing", "measured": {"delta_px": 0.0001, "axis": "x"}},
        "remediation": {},
    }
    conn.execute(
        """INSERT INTO bloom_steel
           (id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
            root_cause_rule, repo_path, ai_family, created_at, frequency_count, ticket_status)
           VALUES ('b-syn', 'model_validate', 'COPLANAR_Z_FIGHT', 'coplanar', ?, '{}', 'offset wing', 'demo_bedrock', 'antigravity', '2026-12-13', 3, 'OPEN')""",
        (json.dumps(tkt),),
    )
    conn.commit()
    conn.close()

    res = sf.run_shop_floor(
        limit=5,
        engine="bedrock",
        db_path=db_path,
        sop_path=sop_path,
        tests_dir=tmp_path / "tests",
        deterministic_verify_fn=lambda item, chosen: (True, "ok"),
    )
    assert res["promoted"] == ["b-syn"]
    assert res["rung_counts"]["rung_0"] == 1
    assert res["rung_0_hit_rate"] == 1.0

    # Test _EphemeralLlamaServer start & terminate cleanup
    fake_llama = tmp_path / "llama-server.exe"
    fake_llama.write_text("exe", encoding="utf-8")
    fake_gguf = tmp_path / "qwen-2.5-coder.gguf"
    fake_gguf.write_bytes(b"gguf")
    monkeypatch.setenv("FORGE2_LLAMA_SERVER", str(fake_llama))
    monkeypatch.setenv("FORGE2_MODELS_DIR", str(tmp_path))

    events = []

    class _FakeProc:
        returncode = None
        def poll(self):
            return None
        def terminate(self):
            events.append("terminated")
        def wait(self, timeout=5):
            events.append("waited")
        def kill(self):
            events.append("killed")

    def _fake_popen(cmd, **kw):
        events.append(cmd)
        return _FakeProc()

    srv = sf._EphemeralLlamaServer("http://127.0.0.1:59998", popen_fn=_fake_popen, wait_timeout=0.05)
    with srv:
        pass
    assert any("--ctx-size" in e and "4096" in e and "-ngl" in e and "99" in e for e in events if isinstance(e, list))
    assert "terminated" in events
