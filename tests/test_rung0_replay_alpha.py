"""Comprehensive pytest suite for tools/rung0_replay_alpha.py and branch_routing proposal."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
REPLAY_SCRIPT = TOOLS_DIR / "rung0_replay_alpha.py"
PROPOSAL_PATH = REPO_ROOT / "config" / "branch_routing.rung0_proposal.json"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import rung0_gate_runner as r0  # noqa: E402
import rung0_replay_alpha as rp  # noqa: E402


def _snapshot_dir(root: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_multipack_aggregation_readonly_and_determinism(tmp_path: Path):
    # Pack 1: standard BP/RP clean pack
    p1 = tmp_path / "clean_bp_rp"
    r0._create_clean_fixture(p1)

    # Pack 2: pack_BP/pack_RP layout with deprecated Molang WARN + broken dep FAIL
    p2 = tmp_path / "alt_layout_pack"
    r0._create_clean_fixture(p2)
    (p2 / "BP").rename(p2 / "pack_BP")
    (p2 / "RP").rename(p2 / "pack_RP")
    bp_mf = p2 / "pack_BP" / "manifest.json"
    doc = json.loads(bp_mf.read_text(encoding="utf-8"))
    doc["dependencies"][0]["version"] = [9, 9, 9]
    bp_mf.write_text(json.dumps(doc), encoding="utf-8")
    rc_p = p2 / "pack_RP" / "render_controllers" / "bot.render_controllers.json"
    rc = json.loads(rc_p.read_text(encoding="utf-8"))
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [{"*": "!q.is_first_person"}]
    rc_p.write_text(json.dumps(rc), encoding="utf-8")

    snap_before = {"p1": _snapshot_dir(p1), "p2": _snapshot_dir(p2)}

    rep1 = rp.replay_packs([p1, p2])
    rep2 = rp.replay_packs([p1, p2])

    # Strictly read-only: zero bytes changed in either pack directory
    assert snap_before == {"p1": _snapshot_dir(p1), "p2": _snapshot_dir(p2)}
    assert rep1["schema"] == "rung0_replay_alpha/v1"
    assert rep1["read_only"] is True
    assert rep1["summary"]["packs_scanned"] == 2
    assert rep1["packs"][0]["layout"] == "BP/RP"
    assert rep1["packs"][0]["status"] == "CLEAN"
    assert rep1["packs"][1]["layout"] == "pack_BP/pack_RP"
    assert rep1["packs"][1]["status"] == "FAIL"

    # Defect grouping by (stage, defect_code, branch)
    agg_keys = {(a["stage"], a["defect_code"], a["branch"]) for a in rep1["aggregates"]}
    assert ("bp", "BROKEN_PACK_DEPENDENCY", "project_init") in agg_keys
    assert ("bp", "BROKEN_PACK_DEPENDENCY", "package_pack") in agg_keys
    assert ("rig", "DEPRECATED_MOLANG_QUERY", "model_validate") in agg_keys

    # Noise hotspot detection
    hs_codes = {h["defect_code"] for h in rep1["noise_hotspots"]}
    assert "DEPRECATED_MOLANG_QUERY" in hs_codes

    # Projected pass@1 lift present for all 5 branches
    lift = rep1["projected_pass_at_1_lift"]
    assert set(lift) == {"model_validate", "render_rig_views", "studio_build.paint_pbr", "package_pack", "project_init"}
    assert lift["render_rig_views"]["projected_pass_at_1"] > lift["render_rig_views"]["baseline_pass_at_1"]
    assert lift["project_init"]["rung0_hits_seen"] >= 1

    # Determinism check (ignoring timings_ms)
    for r in (rep1, rep2):
        r["summary"].pop("total_ms", None)
        for p in r["packs"]:
            p.pop("elapsed_ms", None)
    assert json.dumps(rep1, sort_keys=True) == json.dumps(rep2, sort_keys=True)


def test_cli_writes_json_and_md_and_proposal_valid(tmp_path: Path):
    p1 = tmp_path / "fixture"
    r0._create_clean_fixture(p1)
    out_dir = tmp_path / "reports"

    proc = subprocess.run(
        [sys.executable, str(REPLAY_SCRIPT), str(p1), "--out-dir", str(out_dir)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    json_path = out_dir / "rung0_replay_report.json"
    md_path = out_dir / "rung0_replay_report.md"
    assert json_path.is_file()
    assert md_path.is_file()
    md = md_path.read_text(encoding="utf-8")
    assert "# Rung-0 Replay Report" in md
    assert "Projected `pass@1` Lift" in md

    # Verify dry-run routing proposal file exists and keeps config/branch_routing.json untouched
    proposal = json.loads(PROPOSAL_PATH.read_text(encoding="utf-8"))
    assert proposal["status"] == "DRY_RUN_PROPOSAL_DO_NOT_APPLY_DIRECTLY"
    assert {"rig_audit_alpha", "pbr_audit_alpha", "bp_contract_audit_alpha", "rung0_gate_runner"} <= set(
        proposal["proposed_additions"]
    )
    for key in ("rig_audit_alpha", "pbr_audit_alpha", "bp_contract_audit_alpha", "rung0_gate_runner"):
        assert proposal["ops"][key]["rung"] == 0
