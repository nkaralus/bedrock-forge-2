"""Comprehensive pytest suite for tools/rung0_edge_corpus_alpha.py."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
EDGE_SCRIPT = TOOLS_DIR / "rung0_edge_corpus_alpha.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import rung0_edge_corpus_alpha as ec  # noqa: E402


def test_edge_specs_cover_all_16_missing_codes():
    assert len(ec.EDGE_SPECS) == 11
    covered = set()
    for _pid, _desc, exp_f, exp_s, _mut in ec.EDGE_SPECS:
        covered.update(exp_f)
        covered.update(exp_s)
    assert set(ec.EDGE_CODES) <= covered
    assert len(ec.EDGE_CODES) == 16


def test_build_and_evaluate_65_of_65_and_determinism(tmp_path: Path):
    edge_dir = tmp_path / "edge_corpus"
    report_dir = tmp_path / "reports"

    report = ec.build_and_evaluate(edge_corpus_dir=edge_dir, report_dir=report_dir)

    assert report["schema"] == "rung0_edge_corpus_report/v1"
    assert report["status"] == "PASS"

    s = report["summary"]
    assert s["base_pack_count"] == 20
    assert s["edge_pack_count"] == 11
    assert s["total_pack_count"] == 31
    assert s["total_exact_matches"] == 31
    assert s["audit_literals_total"] == 65
    assert s["audit_literals_covered"] == 65
    assert s["audit_literals_missing"] == []
    assert s["base_codes_covered"] == 48
    assert s["edge_codes_covered"] == 16
    assert s["total_codes_covered"] == 65
    assert s["micro_precision"] == 1.0
    assert s["micro_recall"] == 1.0
    assert s["micro_f1"] == 1.0
    assert s["total_fp"] == 0
    assert s["total_fn"] == 0
    assert s["edge_micro_precision"] == 1.0
    assert s["edge_micro_recall"] == 1.0
    assert s["edge_micro_f1"] == 1.0

    for row in report["confusion_matrix"]:
        assert row["tp"] >= 1, f"Missing TP for {row['defect_code']}"
        assert row["fp"] == 0, f"Unexpected FP for {row['defect_code']}"
        assert row["fn"] == 0, f"Unexpected FN for {row['defect_code']}"
        assert row["f1"] == 1.0

    det = report["determinism"]
    assert det["corpus_tree_match"] is True
    assert det["eval_report_match"] is True
    assert det["corpus_tree_sha256_run1"] == det["corpus_tree_sha256_run2"]
    assert det["eval_sha256_run1"] == det["eval_sha256_run2"]

    assert (edge_dir / "corpus_manifest.json").is_file()
    assert (report_dir / "rung0_edge_corpus_report.json").is_file()
    md = (report_dir / "rung0_edge_corpus_report.md").read_text(encoding="utf-8")
    assert "65/65" in md
    assert "## Edge-Case Closure Matrix" in md
    assert "## Combined Confusion Matrix" in md


def test_detached_hierarchy_tagged_as_rig_summary_defect_code(tmp_path: Path):
    report = ec.build_and_evaluate(edge_corpus_dir=tmp_path / "e", report_dir=tmp_path / "r")
    by_id = {p["pack_id"]: p for p in report["packs"]}
    p1 = by_id["edge_01_rig_detached_hierarchy"]
    assert p1["exact_match"] is True
    assert p1["observed_finding_codes"] == ["DETACHED_JOINT", "ORPHAN_BONE_PARENT"]
    assert p1["observed_summary_codes"] == ["DETACHED_HIERARCHY"]

    ec_by_code = {r["defect_code"]: r for r in report["edge_confusion_matrix"]}
    assert ec_by_code["DETACHED_HIERARCHY"]["kind"] == "rig_summary_defect_code"
    assert ec_by_code["DETACHED_HIERARCHY"]["tp"] >= 1


def test_edge_corpus_cli_and_wiring_guide_present(tmp_path: Path):
    edge_dir = tmp_path / "cli_edge"
    report_dir = tmp_path / "cli_reports"
    proc = subprocess.run(
        [sys.executable, str(EDGE_SCRIPT), "--edge-corpus-dir", str(edge_dir), "--report-dir", str(report_dir)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASS"
    assert payload["summary"]["audit_literals_covered"] == 65
    assert payload["summary"]["audit_literals_total"] == 65
    assert payload["determinism"]["corpus_tree_match"] is True
    assert payload["determinism"]["eval_report_match"] is True

    guide = REPO_ROOT / "docs" / "RUNG0_WIRING_GUIDE.md"
    assert guide.is_file()
    guide_text = guide.read_text(encoding="utf-8")
    for token in ("config/branch_routing.json", "src/bedrock_forge_2/server.py", "Rollback"):
        assert token in guide_text
