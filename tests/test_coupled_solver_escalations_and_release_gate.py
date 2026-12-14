from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import zipfile
from pathlib import Path


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_cser_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_cser_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_clean_pack(root: Path) -> None:
    bp = root / "pack_BP"
    rp = root / "pack_RP"
    (bp / "scripts").mkdir(parents=True)
    (rp / "models" / "entity").mkdir(parents=True)
    (rp / "animations").mkdir(parents=True)
    (bp / "pack_icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rp / "pack_icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "Clean RP", "description": "Valid RP description", "uuid": "11111111-1111-1111-1111-111111111111", "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "resources", "uuid": "22222222-2222-2222-2222-222222222222", "version": [1, 0, 0]}],
    }), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "Clean BP", "description": "Valid BP description", "uuid": "33333333-3333-3333-3333-333333333333", "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "data", "uuid": "44444444-4444-4444-4444-444444444444", "version": [1, 0, 0]}],
        "dependencies": [{"module_name": "@minecraft/server", "version": "1.13.0"}, {"uuid": "11111111-1111-1111-1111-111111111111", "version": [1, 0, 0]}],
    }), encoding="utf-8")


def test_coupled_solver_and_resolve_escalations_solver_only(tmp_path: Path) -> None:
    re_mod = _load_script("resolve_escalations")
    proj = tmp_path / "mech_addon"
    _make_clean_pack(proj)
    # Add geo with detached pivot + anim with extreme rotation
    (proj / "pack_RP" / "models" / "entity" / "mech.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.mech", "texture_width": 64, "texture_height": 64},
            "bones": [
                {"name": "body", "pivot": [0, 8, 0], "cubes": [{"origin": [-4, 4, -2], "size": [8, 8, 4], "uv": [0, 0]}]},
                {"name": "arm", "parent": "body", "pivot": [0, 30, 0], "cubes": [{"origin": [4, 6, -1], "size": [2, 6, 2], "uv": [24, 0]}]},
            ],
        }],
    }, indent=2), encoding="utf-8")
    (proj / "pack_RP" / "animations" / "mech.animation.json").write_text(json.dumps({
        "format_version": "1.8.0",
        "animations": {"animation.mech.walk": {"bones": {"arm": {"rotation": {"0.0": [120.0, 0.0, 0.0]}}}}},
    }, indent=2), encoding="utf-8")

    (proj / "patches").mkdir(parents=True, exist_ok=True)
    esc_file = proj / "patches" / "esc.json"
    esc_file.write_text(json.dumps({
        "addon": "mech_addon",
        "escalations": [
            {"code": "PIVOT_SOCKET_DETACH", "target_file": "pack_RP/models/entity/mech.geo.json"},
            {"code": "COMPOUND_KINEMATIC_CLIP", "target_file": "pack_RP/animations/mech.animation.json"},
        ],
    }), encoding="utf-8")

    res = re_mod.resolve_addon_escalations(
        proj,
        escalations_file=esc_file,
        solver_only=True,
        dry_run=False,
        db_path=tmp_path / "rag2.sqlite",
    )
    assert res["ok"] is True
    assert res["mode"] == "solver_only"
    assert res["resolved"] == 2
    assert res["remaining"] == 0


def test_release_gate_rejects_beta_player_and_artifacts_and_invalidates_stamp(tmp_path: Path) -> None:
    rg = _load_script("release_gate")
    proj = tmp_path / "clean_addon"
    _make_clean_pack(proj)
    manifest_path = tmp_path / "release_manifest.json"
    db_path = tmp_path / "rag2.sqlite"
    mc_path = tmp_path / "clean.mcaddon"

    # 1. Valid clean pack passes and stamps
    res = rg.run_release_gate(proj, manifest_path=manifest_path, db_path=db_path, stamp=True)
    assert res["ok"] is True
    assert res["stamped"] is True
    assert rg.verify_release_stamp(proj, manifest_path=manifest_path)["valid"] is True

    # 2. Editing a pack file automatically invalidates the cryptographic stamp
    (proj / "pack_BP" / "scripts" / "main.js").write_text("console.log('edited');\n", encoding="utf-8")
    v2 = rg.verify_release_stamp(proj, manifest_path=manifest_path)
    assert v2["valid"] is False
    assert v2["reason"] == "pack_files_modified_after_stamp"

    # 3. -beta script dependency is rejected
    bp_m = json.loads((proj / "pack_BP" / "manifest.json").read_text(encoding="utf-8"))
    bp_m["dependencies"][0]["version"] = "1.14.0-beta"
    (proj / "pack_BP" / "manifest.json").write_text(json.dumps(bp_m), encoding="utf-8")
    errs_beta = rg.validate_manifests_and_icons(proj)
    assert any("-beta" in e for e in errs_beta)

    # 4. Archive with minecraft:player override and .git/.bak is rejected
    with zipfile.ZipFile(mc_path, "w") as zf:
        zf.writestr("BP/entities/player.json", json.dumps({"minecraft:entity": {"description": {"identifier": "minecraft:player"}}}))
        zf.writestr("RP/.git/HEAD", "ref: refs/heads/main\n")
        zf.writestr("RP/old.bak", "bak")
    arc_errs = rg.inspect_mcaddon_archive(mc_path)
    assert any("minecraft:player" in e for e in arc_errs)
    assert any(".git" in e for e in arc_errs)
    assert any(".bak" in e for e in arc_errs)
