"""Tests for MISSING_PBR_CAPABILITY, VIBRANT_VISUALS_STACK_CONFLICT, and ContentLog*.txt parser."""
from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}_vv", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_missing_pbr_capability_and_rung0_patch(tmp_path):
    ih = _load_script("issue_hunter")
    sf = _load_script("shop_floor")

    bp = tmp_path / "pack_BP"
    rp = tmp_path / "pack_RP"
    bp.mkdir(parents=True, exist_ok=True)
    rp.mkdir(parents=True, exist_ok=True)
    (rp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "RP", "uuid": "00000000-0000-4000-8000-000000000001", "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "resources", "uuid": "11111111-0000-4000-8000-000000000001", "version": [1, 0, 0]}],
    }), encoding="utf-8")

    hits = [f for f in ih.run_battery_f(tmp_path, emit=False) if f["code"] == "MISSING_PBR_CAPABILITY"]
    assert len(hits) == 1
    patch = hits[0]["computed_valid_patch"]
    assert patch["op"] == "add_pbr_capability"

    # Also verify synthesize_forge_patch_from_ticket + Rung 0 apply_computed_valid_patch
    syn = sf.synthesize_forge_patch_from_ticket({
        "fault": {"code": "MISSING_PBR_CAPABILITY"},
        "locus": {"target_file": "pack_RP/manifest.json"},
    })
    assert syn is not None and syn["op"] == "add_pbr_capability"
    assert sf.apply_computed_valid_patch(tmp_path, "pack_RP/manifest.json", syn) is True

    # Re-run Battery F -> 0 MISSING_PBR_CAPABILITY
    post = [f for f in ih.run_battery_f(tmp_path, emit=False) if f["code"] == "MISSING_PBR_CAPABILITY"]
    assert post == []


def test_compat_matrix_detects_vibrant_visuals_stack_conflict(tmp_path):
    cm = _load_script("compat_matrix")
    bdir = tmp_path / "bundles"
    for name, caps in (("pbr_pack", ["pbr"]), ("non_pbr_pack", [])):
        sub = bdir / name
        sub.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(sub / f"{name}.mcaddon", "w") as zf:
            rp_doc = {
                "format_version": 2,
                "header": {"name": name, "uuid": f"00000000-0000-4000-8000-00000000000{1 if caps else 2}", "version": [1, 0, 0], "min_engine_version": [1, 21, 120]},
                "modules": [{"type": "resources", "uuid": f"11111111-0000-4000-8000-00000000000{1 if caps else 2}", "version": [1, 0, 0]}],
            }
            if caps:
                rp_doc["capabilities"] = caps
            zf.writestr("RP/manifest.json", json.dumps(rp_doc))

    res = cm.build_compat_matrix(bundles_dir=bdir, out_matrix_path=tmp_path / "COMPATIBILITY_MATRIX.json")
    assert res["vibrant_visuals_ready"] is False
    assert res["all_compatible"] is False
    assert res["global_collisions"]["vibrant_visuals_stack_conflict"]


def test_parse_content_logs_emits_shop_tickets(tmp_path):
    ih = _load_script("issue_hunter")
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "ContentLog2026-12-14_20-00-00_1.txt").write_text(
        "\n".join([
            "19:33:01[Graphics][warning]-Vibrant Visuals downgraded to Fancy because active resource pack lacks pbr capability",
            "19:33:02[Blocks][error]-block_definitions | blocks/corner.json | -> components -> minecraft:selection_box: expected an object",
            "19:33:03[Recipes][warning]-Recipe \"a:b\" has the same ingredients as a:c's recipe. Adding duplicate crafting_table recipe.",
            "19:33:04[Molang][error]-unhandled request for unknown variable v.custom_var",
        ]) + "\n",
        encoding="utf-8",
    )

    tickets = ih.parse_content_logs(log_dir, project_root=tmp_path, emit=False)
    codes = {t["fault"]["code"] for t in tickets}
    assert codes == {
        "VIBRANT_VISUALS_STACK_CONFLICT",
        "INVALID_SELECTION_BOX_SCHEMA",
        "DUPLICATE_SHAPELESS_RECIPE",
        "MOLANG_QUERY_OR_LINK_BROKEN",
    }
    vv_tkt = [t for t in tickets if t["fault"]["code"] == "VIBRANT_VISUALS_STACK_CONFLICT"][0]
    assert vv_tkt["remediation"]["computed_valid_patch"]["op"] == "add_pbr_capability"
