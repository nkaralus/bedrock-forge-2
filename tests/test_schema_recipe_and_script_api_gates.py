"""Tests for INVALID_SELECTION_BOX_SCHEMA, DUPLICATE_SHAPELESS_RECIPE, and SCRIPT_API_MISMATCH gates."""
from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}_gates", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_invalid_selection_box_schema_and_duplicate_shapeless_recipe(tmp_path):
    ih = _load_script("issue_hunter")
    bp = tmp_path / "pack_BP"
    rp = tmp_path / "pack_RP"
    (bp / "blocks").mkdir(parents=True, exist_ok=True)
    (bp / "recipes").mkdir(parents=True, exist_ok=True)
    rp.mkdir(parents=True, exist_ok=True)

    (bp / "blocks" / "bad_corner.json").write_text(
        json.dumps({
            "format_version": "1.21.60",
            "minecraft:block": {
                "description": {"identifier": "test:bad_corner"},
                "components": {
                    "minecraft:selection_box": [
                        {"origin": [-8, 0, -8], "size": [16, 16, 8]},
                        {"origin": [-8, 0, 0], "size": [8, 16, 8]},
                    ]
                },
            },
        }),
        encoding="utf-8",
    )

    for rname, res in (("r1.json", "test:out_a"), ("r2.json", "test:out_b")):
        (bp / "recipes" / rname).write_text(
            json.dumps({
                "format_version": "1.20.10",
                "minecraft:recipe_shapeless": {
                    "description": {"identifier": res},
                    "tags": ["crafting_table"],
                    "ingredients": [{"item": "test:ingot"}],
                    "result": {"item": res, "count": 1},
                },
            }),
            encoding="utf-8",
        )

    findings = ih.run_battery_f(tmp_path, emit=False)
    codes = {f["code"] for f in findings}
    assert "INVALID_SELECTION_BOX_SCHEMA" in codes
    assert "DUPLICATE_SHAPELESS_RECIPE" in codes


def test_compat_matrix_detects_script_api_mismatch(tmp_path):
    cm = _load_script("compat_matrix")
    bdir = tmp_path / "bundles"
    for name, ver in (("pack_a", "1.13.0"), ("pack_b", "2.8.0")):
        sub = bdir / name
        sub.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(sub / f"{name}.mcaddon", "w") as zf:
            zf.writestr(
                "BP/manifest.json",
                json.dumps({
                    "format_version": 2,
                    "header": {"name": name, "uuid": f"00000000-0000-4000-8000-00000000000{1 if name=='pack_a' else 2}", "version": [1, 0, 0], "min_engine_version": [1, 21, 90]},
                    "modules": [{"type": "script", "entry": "scripts/main.js", "uuid": f"11111111-0000-4000-8000-00000000000{1 if name=='pack_a' else 2}", "version": [1, 0, 0]}],
                    "dependencies": [{"module_name": "@minecraft/server", "version": ver}],
                }),
            )

    res = cm.build_compat_matrix(bundles_dir=bdir, out_matrix_path=tmp_path / "COMPATIBILITY_MATRIX.json")
    assert res["all_compatible"] is True
    assert res["global_collisions"] == {}
    assert res["global_advisories"]["cross_pack_script_major_drift"]
    assert "CROSS_PACK_SCRIPT_MAJOR_DRIFT:@minecraft/server:1.13.0!=2.8.0" in res["global_advisories"]["cross_pack_script_major_drift"][0]["advisories"]
