from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_mb_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_mb_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_battery_c_accepts_git_committed_valid_geo_without_bus_db(tmp_path: Path) -> None:
    ih = _load_script("issue_hunter")
    proj = tmp_path / "git_pack"
    (proj / "pack_RP" / "models" / "entity").mkdir(parents=True)
    (proj / "pack_BP").mkdir(parents=True)
    (proj / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-1", "version": [1, 0, 0]}}), encoding="utf-8")
    (proj / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-1", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-1", "version": [1, 0, 0]}]}), encoding="utf-8")
    (proj / "pack_RP" / "models" / "entity" / "thrown.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.thrown", "texture_width": 16, "texture_height": 16},
            "bones": [{"name": "body", "pivot": [0, 2, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 4, 4], "uv": [0, 0]}]}],
        }],
    }), encoding="utf-8")

    subprocess.run(["git", "init"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "commit valid geo"], cwd=str(proj), check=True, capture_output=True)

    findings = ih.run_battery_c(proj, check_locks=False, emit=False)
    assert not any(f["code"] == "UNCOMMITTED_EXPORT" for f in findings)


def test_build_marketplace_bundle_requires_stamp_and_outputs_all_artifacts(tmp_path: Path) -> None:
    rg = _load_script("release_gate")
    bmb = _load_script("build_marketplace_bundle")

    proj = tmp_path / "sample_addon"
    bp = proj / "pack_BP"
    rp = proj / "pack_RP"
    (bp / "blocks").mkdir(parents=True)
    (bp / "entities").mkdir(parents=True)
    (bp / "recipes").mkdir(parents=True)
    (bp / "scripts").mkdir(parents=True)
    (rp / "textures").mkdir(parents=True)
    (bp / "pack_icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rp / "pack_icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (bp / "blocks" / "b1.json").write_text("{}", encoding="utf-8")
    (bp / "blocks" / "b2.json").write_text("{}", encoding="utf-8")
    (bp / "recipes" / "r1.json").write_text("{}", encoding="utf-8")
    (rp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "Sample RP", "description": "Valid RP desc", "uuid": "aaaa1111-1111-1111-1111-111111111111", "version": [1, 2, 3], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "resources", "uuid": "bbbb2222-2222-2222-2222-222222222222", "version": [1, 2, 3]}],
    }), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "Sample BP", "description": "Valid BP desc", "uuid": "cccc3333-3333-3333-3333-333333333333", "version": [1, 2, 3], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "data", "uuid": "dddd4444-4444-4444-4444-444444444444", "version": [1, 2, 3]}],
        "dependencies": [{"module_name": "@minecraft/server", "version": "1.13.0"}, {"uuid": "aaaa1111-1111-1111-1111-111111111111", "version": [1, 2, 3]}],
    }), encoding="utf-8")

    manifest_path = tmp_path / "release_manifest.json"
    db_path = tmp_path / "rag2.sqlite"
    out_root = tmp_path / "marketplace"

    # 1. Fail closed when unstamped
    fail_res = bmb.build_marketplace_bundle(proj, manifest_path=manifest_path, out_root=out_root)
    assert fail_res["ok"] is False

    # 2. Stamp via release_gate and build bundle
    gate_res = rg.run_release_gate(proj, manifest_path=manifest_path, db_path=db_path, stamp=True)
    assert gate_res["ok"] is True

    bundle_res = bmb.build_marketplace_bundle(proj, manifest_path=manifest_path, out_root=out_root)
    assert bundle_res["ok"] is True
    bdir = Path(bundle_res["bundle_dir"])
    assert (bdir / "sample_addon_v1.2.3.mcaddon").is_file()
    assert (bdir / "sample_addon_BP_v1.2.3.mcpack").is_file()
    assert (bdir / "sample_addon_RP_v1.2.3.mcpack").is_file()
    assert (bdir / "SHA256SUMS.txt").is_file()
    assert (bdir / "RELEASE_NOTES.md").is_file()
    spec = json.loads((bdir / "STORE_LISTING_SPEC.json").read_text(encoding="utf-8"))
    assert spec["custom_block_count"] == 2
    assert spec["custom_recipe_count"] == 1
    assert spec["min_engine_version"] == [1, 21, 0]
    assert spec["script_modules"][0]["module_name"] == "@minecraft/server"
    assert (bdir / "MEDIA_CHECKLIST.json").is_file()
