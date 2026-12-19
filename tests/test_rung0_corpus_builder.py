"""Comprehensive pytest suite for tools/rung0_corpus_builder.py."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
CORPUS_SCRIPT = TOOLS_DIR / "rung0_corpus_builder.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import rung0_corpus_builder as cb  # noqa: E402


def test_corpus_has_20_specs_and_distinct_ids():
    assert len(cb.CORPUS_SPECS) == 20
    ids = [s[0] for s in cb.CORPUS_SPECS]
    assert len(set(ids)) == 20


def test_build_and_evaluate_100pct_pr_and_determinism(tmp_path: Path):
    corpus_dir = tmp_path / "corpus"
    report_dir = tmp_path / "reports"

    report = cb.build_and_evaluate(corpus_dir=corpus_dir, report_dir=report_dir)

    assert report["schema"] == "rung0_corpus_report/v1"
    assert report["status"] == "PASS"
    assert report["summary"]["pack_count"] == 20
    assert report["summary"]["exact_pack_matches"] == 20
    assert report["summary"]["micro_precision"] == 1.0
    assert report["summary"]["micro_recall"] == 1.0
    assert report["summary"]["micro_f1"] == 1.0
    assert report["summary"]["total_fp"] == 0
    assert report["summary"]["total_fn"] == 0
    assert report["summary"]["defect_classes_covered"] >= 40

    # Every defect class in confusion matrix hits 100% precision and recall
    for row in report["confusion_matrix"]:
        assert row["fp"] == 0, f"Unexpected FP on {row['defect_code']}"
        assert row["fn"] == 0, f"Unexpected FN on {row['defect_code']}"
        assert row["precision"] == 1.0
        assert row["recall"] == 1.0

    # 100% byte-identical determinism across 2 consecutive runs
    det = report["determinism"]
    assert det["corpus_tree_match"] is True
    assert det["eval_report_match"] is True
    assert det["corpus_tree_sha256_run1"] == det["corpus_tree_sha256_run2"]
    assert det["eval_sha256_run1"] == det["eval_sha256_run2"]

    # Clean baselines & flush contacts have zero findings
    by_id = {p["pack_id"]: p for p in report["packs"]}
    for cid in ("01_clean_baseline", "02_clean_flush_contacts", "03_clean_multibone_heightmap"):
        assert by_id[cid]["status"] == "CLEAN"
        assert by_id[cid]["findings_total"] == 0

    # Autofix strictly reduces findings and cleanly isolates manual defects on mixed pack
    assert report["summary"]["autofix_findings_after"] < report["summary"]["autofix_findings_before"]
    af_by_id = {r["pack_id"]: r for r in report["autofix_table"]}
    assert af_by_id["08_rig_molang_deprecated"]["status_after"] == "CLEAN"
    assert af_by_id["20_mixed_multi_defect"]["findings_before"] == 17
    assert af_by_id["20_mixed_multi_defect"]["findings_after"] == 7
    assert af_by_id["20_mixed_multi_defect"]["fixed_count"] == 10

    # Reports and manifest written to disk
    assert (corpus_dir / "corpus_manifest.json").is_file()
    assert (report_dir / "rung0_corpus_report.json").is_file()
    assert (report_dir / "rung0_corpus_report.md").is_file()
    md = (report_dir / "rung0_corpus_report.md").read_text(encoding="utf-8")
    assert "## Confusion Matrix" in md
    assert "## Autofix Before / After Reduction Table" in md


def test_corpus_covers_all_three_auditor_families():
    covered = {code for _pid, _desc, codes, _mut in cb.CORPUS_SPECS for code in codes}
    # Rig codes
    assert {"COPLANAR_Z_FIGHT", "BONE_PARENT_CYCLE", "DEGENERATE_CUBE", "DEPRECATED_MOLANG_QUERY", "MALFORMED_MOLANG_QUERY"} <= covered
    # PBR codes
    assert {"MISSING_TEXTURE_FILE", "NON_POW2_TEXTURE", "MERS_CLIPPED_CHANNEL", "MERS_MATTE_VIOLATION", "MERS_PURE_ZERO_IMAGE", "MERS_ZERO_ROUGHNESS", "MERS_WRONG_MODE", "PBR_DUAL_NORMAL_HEIGHT_CONFLICT"} <= covered
    # BP contract codes
    assert {"BROKEN_PACK_DEPENDENCY", "DUPLICATE_MANIFEST_UUID", "INVALID_MANIFEST_UUID", "DANGLING_GEOMETRY_REF", "EMPTY_ANIMATION_CONTROLLER", "MISSING_LANG_KEY", "DUPLICATE_LANG_KEY"} <= covered


def test_corpus_cli_runs_cleanly(tmp_path: Path):
    corpus_dir = tmp_path / "cli_corpus"
    report_dir = tmp_path / "cli_reports"
    proc = subprocess.run(
        [sys.executable, str(CORPUS_SCRIPT), "--corpus-dir", str(corpus_dir), "--report-dir", str(report_dir)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASS"
    assert payload["summary"]["pack_count"] == 20
    assert payload["determinism"]["corpus_tree_match"] is True
    assert payload["determinism"]["eval_report_match"] is True


def test_corpus_confusion_matrix_latency_and_selective_autofix(tmp_path: Path):
    report = cb.build_and_evaluate(corpus_dir=tmp_path / "c", report_dir=tmp_path / "r")
    assert report["latency_ms"]["p95"] < 150.0
    for row in report["confusion_matrix"]:
        assert row["tp"] >= 1
        assert row["f1"] == 1.0

    af_by_id = {r["pack_id"]: r for r in report["autofix_table"]}
    # Clipped G=255 channel stays while glossy/over-metal MERS violation is cleared.
    assert af_by_id["12_pbr_clipped_and_matte"]["fixed_count"] == 1
    assert af_by_id["12_pbr_clipped_and_matte"]["remaining_count"] == 1
    # Duplicate valid UUIDv4 stays while 4 invalid UUIDv5s are replaced in sync.
    assert af_by_id["16_bp_duplicate_and_invalid_uuids"]["fixed_count"] == 4
    assert af_by_id["16_bp_duplicate_and_invalid_uuids"]["remaining_count"] == 1
    # Duplicate lang key stays while missing block/item lang keys are drafted.
    assert af_by_id["19_bp_lang_defects"]["fixed_count"] == 2
    assert af_by_id["19_bp_lang_defects"]["remaining_count"] == 1


def test_pack_15_covers_manifest_contract_defects(tmp_path: Path):
    cb.build_corpus(tmp_path / "c")
    ev = cb._evaluate_corpus_once(tmp_path / "c")
    by_id = {p["pack_id"]: p for p in ev["packs"]}
    p15 = by_id["15_bp_broken_manifest_links"]
    assert p15["exact_match"] is True
    assert {
        "BROKEN_PACK_DEPENDENCY",
        "INVALID_MANIFEST_FORMAT_VERSION",
        "INVALID_SEMVER",
        "MISSING_RP_DEPENDENCY",
        "MODULE_VERSION_MISMATCH",
        "UNSTABLE_SCRIPT_MODULE",
    } == set(p15["observed_codes"])

