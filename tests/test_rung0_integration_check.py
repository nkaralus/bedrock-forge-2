"""Comprehensive pytest suite for tools/rung0_integration_check.py."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
CHECK_SCRIPT = TOOLS_DIR / "rung0_integration_check.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import rung0_integration_check as ic  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_repo_proposal_passes_schema_diff_and_latency_readonly():
    watched = [
        REPO_ROOT / "config" / "branch_routing.json",
        REPO_ROOT / "config" / "branch_routing.rung0_proposal.json",
        REPO_ROOT / "data" / "branch_routing.json",
        REPO_ROOT / "server.py",
    ]
    hashes_before = {p: _sha256(p) for p in watched if p.is_file()}

    report = ic.run_integration_check(iterations=5, budget_ms=150.0)

    assert report["schema"] == "rung0_integration_check/v1"
    assert report["read_only"] is True
    assert report["status"] == "PASS"
    assert report["errors"] == []
    assert report["latency"]["within_budget"] is True
    assert report["latency"]["p95_ms"] < 150.0
    expected_ops = {
        "bp_contract_audit_alpha",
        "pbr_audit_alpha",
        "rig_audit_alpha",
        "rung0_gate_runner",
    }
    # Live state: all 4 rung-0 ops are already merged, so nothing is left to add and the diff is empty.
    assert report["schema_check"]["new_ops"] == []
    assert report["schema_check"]["live_ops_count"] == report["schema_check"]["proposal_ops_count"]
    live_cfg = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    assert expected_ops <= set(live_cfg.get("ops", {}))
    assert report["diff_preview"].strip() == ""
    assert len(report["wiring_checklist"]) == 8

    # Strictly read-only
    assert hashes_before == {p: _sha256(p) for p in watched if p.is_file()}


def test_validation_catches_dropped_and_altered_ops(tmp_path: Path):
    live = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    prop = json.loads((REPO_ROOT / "config" / "branch_routing.rung0_proposal.json").read_text(encoding="utf-8"))

    prop["ops"].pop("package_pack")
    prop["ops"]["model_validate"] = {"rung": 2}
    prop["ops"]["undocumented_op"] = {"rung": 0}
    prop["proposed_additions"]["rig_audit_alpha"]["rung"] = 1
    prop["proposed_additions"]["rig_audit_alpha"]["model_tag"] = "llm"

    errors, _warnings, _stats = ic._validate_proposal(live, prop, None, REPO_ROOT)
    joined = "\n".join(errors)
    assert "dropped existing ops key 'package_pack'" in joined
    assert "altered existing ops['model_validate']" in joined
    assert "undocumented op 'undocumented_op'" in joined
    assert "rung must be 0" in joined
    assert "model_tag must be 'deterministic'" in joined


def test_validation_catches_missing_and_syntax_error_source_module(tmp_path: Path):
    live = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    prop = json.loads((REPO_ROOT / "config" / "branch_routing.rung0_proposal.json").read_text(encoding="utf-8"))

    bad_mod = tmp_path / "tools" / "broken.py"
    bad_mod.parent.mkdir(parents=True, exist_ok=True)
    bad_mod.write_text("def oops(:\n", encoding="utf-8")
    prop["proposed_additions"]["rig_audit_alpha"]["source_module"] = "tools/missing.py"
    prop["proposed_additions"]["pbr_audit_alpha"]["source_module"] = "tools/broken.py"

    errors, _warnings, _stats = ic._validate_proposal(live, prop, None, tmp_path)
    joined = "\n".join(errors)
    assert "source_module not found: tools/missing.py" in joined
    assert "syntax error" in joined


def test_validation_flags_baseline_drift_warning():
    live = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    prop = json.loads((REPO_ROOT / "config" / "branch_routing.rung0_proposal.json").read_text(encoding="utf-8"))
    gauntlet = {"routing": {"render_rig_views": {"mode": "hybrid", "rung": 1, "pass_at_1": 0.99}}}

    _errors, warnings, stats = ic._validate_proposal(live, prop, gauntlet, REPO_ROOT)
    assert any("baseline drift on 'render_rig_views" in w for w in warnings)
    assert len(stats["baseline_drift"]) >= 1


def test_cli_json_outputs_and_tight_latency_failure(tmp_path: Path):
    out_json = tmp_path / "check.json"
    out_md = tmp_path / "check.md"
    ok_proc = subprocess.run(
        [
            sys.executable,
            str(CHECK_SCRIPT),
            "--iterations",
            "3",
            "--json",
            "--output-json",
            str(out_json),
            "--output-md",
            str(out_md),
        ],
        capture_output=True,
        text=True,
    )
    assert ok_proc.returncode == 0
    data = json.loads(ok_proc.stdout)
    assert data["status"] == "PASS"
    assert out_json.is_file() and out_md.is_file()
    assert "=== Rung-0 Integration Check (READ-ONLY) ===" in out_md.read_text(encoding="utf-8")

    fail_proc = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--iterations", "2", "--budget-ms", "0.0001", "--json"],
        capture_output=True,
        text=True,
    )
    assert fail_proc.returncode == 2
    fail_data = json.loads(fail_proc.stdout)
    assert fail_data["status"] == "FAIL"
    assert fail_data["latency"]["within_budget"] is False


def test_validation_catches_schema_default_and_family_mutations():
    live = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    prop = json.loads((REPO_ROOT / "config" / "branch_routing.rung0_proposal.json").read_text(encoding="utf-8"))
    prop["schema"] = 99
    prop["default"] = {"rung": 1, "model_tag": "llm"}
    prop["ai_families"].pop("antigravity")

    errors, _warnings, _stats = ic._validate_proposal(live, prop, None, REPO_ROOT)
    joined = "\n".join(errors)
    assert "schema mismatch" in joined
    assert "default mismatch" in joined
    assert "dropped existing ai_families key 'antigravity'" in joined


def test_validation_catches_invalid_addition_metadata_and_pre_gate():
    live = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    prop = json.loads((REPO_ROOT / "config" / "branch_routing.rung0_proposal.json").read_text(encoding="utf-8"))
    prop["proposed_additions"]["rig_audit_alpha"]["short_circuit_on"] = ["PANIC"]
    prop["proposed_additions"]["pbr_audit_alpha"]["gates_branches"] = []
    prop["ops"].pop("bp_contract_audit_alpha")
    prop["ops"]["rung0_gate_runner"] = {"rung": 1}
    prop["baseline_targets"]["render_rig_views"]["pre_gate"] = "nonexistent_gate"

    errors, _warnings, _stats = ic._validate_proposal(live, prop, None, REPO_ROOT)
    joined = "\n".join(errors)
    assert "short_circuit_on must be a non-empty list of FAIL/WARN" in joined
    assert "gates_branches must be a non-empty list" in joined
    assert "missing matching entry in proposal.ops" in joined
    assert "proposal.ops['rung0_gate_runner'] must be {'rung': 0}" in joined
    assert "pre_gate 'nonexistent_gate' is not in proposed_additions" in joined


def test_validation_warns_on_missing_branch_in_gauntlet_data():
    live = json.loads((REPO_ROOT / "config" / "branch_routing.json").read_text(encoding="utf-8"))
    prop = json.loads((REPO_ROOT / "config" / "branch_routing.rung0_proposal.json").read_text(encoding="utf-8"))
    gauntlet = {"routing": {"model_validate": {"mode": "rung2_escalate", "rung": 2, "pass_at_1": 0.6}}}
    _errors, warnings, _stats = ic._validate_proposal(live, prop, gauntlet, REPO_ROOT)
    assert any("absent from data/branch_routing.json" in w for w in warnings)
    assert any("missing from data/branch_routing.json" in w for w in warnings)

