"""Comprehensive pytest suite for tools/bp_contract_audit_alpha.py and upgraded rung0_gate_runner.py."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
BP_SCRIPT = TOOLS_DIR / "bp_contract_audit_alpha.py"
RUNNER_SCRIPT = TOOLS_DIR / "rung0_gate_runner.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import bp_contract_audit_alpha as bca  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402


def _codes(report: Dict[str, Any]) -> List[str]:
    return [f["code"] for f in report["findings"]]


def _make_clean_pair(root: Path) -> Path:
    r0._create_clean_fixture(root)
    return root


# ---------------------------------------------------------------------------
# Clean BP/RP pair
# ---------------------------------------------------------------------------

def test_clean_bp_rp_pair_passes(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    report = bca.audit_bp_contracts(root)
    assert report["schema"] == "bp_contract_audit_alpha/v1"
    assert report["status"] == "CLEAN"
    assert report["findings"] == []
    assert report["summary"]["manifests_scanned"] == 2
    assert report["summary"]["entities_scanned"] == 1
    assert report["summary"]["bp_entities_scanned"] == 1
    assert report["summary"]["animations_scanned"] == 1
    assert report["summary"]["controllers_scanned"] == 1
    assert report["summary"]["render_controllers_scanned"] == 1


# ---------------------------------------------------------------------------
# Manifest integrity
# ---------------------------------------------------------------------------

def test_broken_manifest_dependency_uuid_and_version(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    bp_mf = root / "BP" / "manifest.json"
    doc = json.loads(bp_mf.read_text(encoding="utf-8"))
    doc["dependencies"][0]["uuid"] = "99999999-9999-4999-8999-999999999999"
    bp_mf.write_text(json.dumps(doc), encoding="utf-8")
    assert "BROKEN_PACK_DEPENDENCY" in _codes(bca.audit_bp_contracts(root))

    doc["dependencies"][0]["uuid"] = "33333333-3333-4333-8333-333333333333"
    doc["dependencies"][0]["version"] = [2, 0, 0]
    bp_mf.write_text(json.dumps(doc), encoding="utf-8")
    assert "BROKEN_PACK_DEPENDENCY" in _codes(bca.audit_bp_contracts(root))


def test_duplicate_uuid_invalid_v4_and_beta_script_module(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    bp_mf = root / "BP" / "manifest.json"
    doc = json.loads(bp_mf.read_text(encoding="utf-8"))
    # Duplicate BP header UUID inside module[0]
    doc["modules"][0]["uuid"] = doc["header"]["uuid"]
    # Invalid UUID v4 (version nibble '1' instead of '4') in RP dep
    doc["dependencies"][0]["uuid"] = "33333333-3333-1333-8333-333333333333"
    # Unstable -beta script API version
    doc["dependencies"][1]["version"] = "1.14.0-beta"
    # Invalid semver header version
    doc["header"]["version"] = [1, 0]
    bp_mf.write_text(json.dumps(doc), encoding="utf-8")

    codes = set(_codes(bca.audit_bp_contracts(root)))
    assert "DUPLICATE_MANIFEST_UUID" in codes
    assert "INVALID_MANIFEST_UUID" in codes
    assert "UNSTABLE_SCRIPT_MODULE" in codes
    assert "INVALID_SEMVER" in codes


# ---------------------------------------------------------------------------
# Entity, animation, animation_controller & render_controller cross-links
# ---------------------------------------------------------------------------

def test_dangling_entity_refs_detected(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    ent_p = root / "RP" / "entity" / "bot.entity.json"
    ent = json.loads(ent_p.read_text(encoding="utf-8"))
    desc = ent["minecraft:client_entity"]["description"]
    desc["geometry"]["default"] = "geometry.missing"
    desc["textures"]["default"] = "textures/entity/missing"
    desc["render_controllers"] = ["controller.render.missing"]
    desc["animations"]["ghost_anim"] = "animation.missing.idle"
    desc["animations"]["ghost_ctrl"] = "controller.animation.missing"
    desc["scripts"]["animate"] = ["not_declared"]
    ent_p.write_text(json.dumps(ent), encoding="utf-8")

    codes = set(_codes(bca.audit_bp_contracts(root)))
    assert "DANGLING_GEOMETRY_REF" in codes
    assert "MISSING_ENTITY_TEXTURE" in codes
    assert "DANGLING_RENDER_CONTROLLER_REF" in codes
    assert "DANGLING_ANIMATION_REF" in codes
    assert "DANGLING_ANIMATION_CONTROLLER_REF" in codes
    assert "DANGLING_SCRIPT_ANIMATE_KEY" in codes


def test_empty_controller_state_and_dead_transition(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    ctrl_p = root / "RP" / "animation_controllers" / "bot.animation_controllers.json"
    ctrl = {
        "format_version": "1.10.0",
        "animation_controllers": {
            "controller.animation.bench_bot.main": {
                "initial_state": "ghost_start",
                "states": {
                    "idle": {"transitions": [{"nonexistent": "q.is_first_person"}]},
                    "empty_state": {},
                },
            },
            "controller.animation.empty_ctrl": {"states": {}},
        },
    }
    ctrl_p.write_text(json.dumps(ctrl), encoding="utf-8")

    report = bca.audit_bp_contracts(root)
    codes = set(_codes(report))
    assert report["status"] == "FAIL"
    assert "EMPTY_ANIMATION_CONTROLLER" in codes
    assert "EMPTY_CONTROLLER_STATE" in codes
    assert "DEAD_CONTROLLER_TRANSITION" in codes
    assert "DEPRECATED_MOLANG_QUERY" in codes


def test_reuses_rig_audit_render_controller_molang_check(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    rc_p = root / "RP" / "render_controllers" / "bot.render_controllers.json"
    rc = json.loads(rc_p.read_text(encoding="utf-8"))
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [{"*": "!q.is_first_person"}]
    rc_p.write_text(json.dumps(rc), encoding="utf-8")

    report = bca.audit_bp_contracts(root)
    assert report["status"] == "WARN"
    assert _codes(report) == ["DEPRECATED_MOLANG_QUERY"]


# ---------------------------------------------------------------------------
# Lang & identifier hygiene
# ---------------------------------------------------------------------------

def test_missing_duplicate_lang_keys_and_bad_identifier(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    (root / "BP" / "blocks").mkdir(parents=True)
    (root / "BP" / "blocks" / "bad.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:block": {"description": {"identifier": "Bad:Name"}}}),
        encoding="utf-8",
    )
    (root / "BP" / "items").mkdir(parents=True)
    (root / "BP" / "items" / "orb.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:orb"}}}),
        encoding="utf-8",
    )
    # Duplicate key + missing orb & spawn_egg keys
    (root / "RP" / "texts" / "en_US.lang").write_text(
        "entity.bench:bot.name=Bot\nentity.bench:bot.name=Bot Dup\n",
        encoding="utf-8",
    )

    report = bca.audit_bp_contracts(root)
    codes = set(_codes(report))
    assert report["status"] == "FAIL"
    assert "INVALID_IDENTIFIER" in codes
    assert "DUPLICATE_LANG_KEY" in codes
    assert "MISSING_LANG_KEY" in codes


# ---------------------------------------------------------------------------
# Full 3-stage rung0_gate_runner & --self-bench determinism
# ---------------------------------------------------------------------------

def test_full_three_stage_runner_exit_codes_and_skips(tmp_path: Path):
    root = _make_clean_pair(tmp_path)

    p_clean = subprocess.run([sys.executable, str(RUNNER_SCRIPT), str(root)], capture_output=True, text=True)
    assert p_clean.returncode == 0
    verdict = json.loads(p_clean.stdout)
    assert verdict["status"] == "CLEAN"
    assert set(verdict["routing_verdicts"]) == {
        "model_validate",
        "render_rig_views",
        "studio_build.paint_pbr",
        "package_pack",
        "project_init",
    }
    assert all(v["rung"] == 0 and v["pass"] is True for v in verdict["routing_verdicts"].values())

    # Break BP manifest dependency -> FAIL, verify --skip-bp returns CLEAN (0)
    bp_mf = root / "BP" / "manifest.json"
    doc = json.loads(bp_mf.read_text(encoding="utf-8"))
    doc["dependencies"][0]["version"] = [9, 0, 0]
    bp_mf.write_text(json.dumps(doc), encoding="utf-8")

    p_fail = subprocess.run([sys.executable, str(RUNNER_SCRIPT), str(root)], capture_output=True, text=True)
    assert p_fail.returncode == 2
    f_verdict = json.loads(p_fail.stdout)
    assert f_verdict["routing_verdicts"]["project_init"]["pass"] is False
    assert f_verdict["routing_verdicts"]["package_pack"]["pass"] is False
    assert f_verdict["routing_verdicts"]["model_validate"]["pass"] is True
    assert f_verdict["routing_verdicts"]["studio_build.paint_pbr"]["pass"] is True

    p_skip = subprocess.run(
        [sys.executable, str(RUNNER_SCRIPT), str(root), "--skip-bp"],
        capture_output=True,
        text=True,
    )
    assert p_skip.returncode == 0
    assert json.loads(p_skip.stdout)["bp_contract_audit"]["status"] == "SKIPPED"

    # CLI error code 3 for missing path on bp_contract_audit_alpha
    p_err = subprocess.run([sys.executable, str(BP_SCRIPT), str(tmp_path / "nope")], capture_output=True, text=True)
    assert p_err.returncode == 3


def test_runner_determinism_hash_and_self_bench(tmp_path: Path):
    root = _make_clean_pair(tmp_path)
    r1 = r0.run_rung0_gate(root)
    r2 = r0.run_rung0_gate(root)
    h1 = hashlib.sha256(json.dumps(r1, sort_keys=True).encode("utf-8")).hexdigest()
    h2 = hashlib.sha256(json.dumps(r2, sort_keys=True).encode("utf-8")).hexdigest()
    assert h1 == h2

    p_bench = subprocess.run([sys.executable, str(RUNNER_SCRIPT), "--self-bench"], capture_output=True, text=True)
    assert p_bench.returncode == 0
    bench = json.loads(p_bench.stdout)
    assert bench["schema"] == "rung0_self_bench/v1"
    assert bench["status"] == "PASS"
    assert bench["all_matched"] is True
    assert bench["all_deterministic"] is True
    assert len(bench["cases"]) == 5
    for case in bench["cases"]:
        assert case["matched"] is True
        assert case["deterministic"] is True
        assert case["hash_run1"] == case["hash_run2"]
        assert case["timings_ms"]["total_ms"] >= 0.0
