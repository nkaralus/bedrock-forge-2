from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_fp_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_fp_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_flagship_addons_config_and_r2_escalation_export(tmp_path: Path) -> None:
    ha = _load_script("harvest_addon")
    flagships = ha.load_flagship_addons()
    names = [f["name"] for f in flagships]
    assert names == [
        "Xero-Light-Addon-bedrock",
        "minecraft-tech-crafting-bedrock",
        "air-ship-mincraft-addon",
        "bedrock_master_block",
    ]
    assert "neverending-sky" not in names

    # Create a minimal fixture with a non-Rung0 defect (UNCOMMITTED_EXPORT) to verify _rung2_escalations.json
    proj = tmp_path / "mini_flagship"
    (proj / "pack_RP" / "models" / "entity").mkdir(parents=True)
    (proj / "pack_BP").mkdir(parents=True)
    (proj / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-f", "version": [1, 0, 0]}}), encoding="utf-8")
    (proj / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-f", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-f", "version": [1, 0, 0]}]}), encoding="utf-8")
    (proj / "pack_RP" / "models" / "entity" / "part.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.part", "texture_width": 64, "texture_height": 64}, "bones": [{"name": "body", "pivot": [0, 4, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 4, 4], "uv": [0, 0]}]}]}],
    }), encoding="utf-8")

    res = ha.harvest_addon(
        proj,
        max_tickets=10,
        dry_run=True,
        db_path=tmp_path / "rag2.sqlite",
        patches_dir=tmp_path / "patches",
        scrapyard_dir=tmp_path / "scrapyard",
    )
    assert res["rung2_escalations"] >= 1
    esc_doc = json.loads(Path(res["escalations_file"]).read_text(encoding="utf-8"))
    assert any(e["code"] == "UNCOMMITTED_EXPORT" for e in esc_doc["escalations"])


def test_promote_verified_patch_dry_run_apply_and_rollback(tmp_path: Path) -> None:
    pvp = _load_script("promote_verified_patch")
    proj = tmp_path / "git_addon"
    (proj / "pack_RP" / "models" / "entity").mkdir(parents=True)
    (proj / "pack_BP").mkdir(parents=True)
    (proj / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-g", "version": [1, 0, 0]}}), encoding="utf-8")
    (proj / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-g", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-g", "version": [1, 0, 0]}]}), encoding="utf-8")
    geo_path = proj / "pack_RP" / "models" / "entity" / "ship.geo.json"
    geo_path.write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.ship", "texture_width": 64, "texture_height": 64},
            "bones": [{
                "name": "wing",
                "pivot": [0, 4, 0],
                "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0], "inflate": 0.5, "mirror": True}],
            }],
        }],
    }, indent=2) + "\n", encoding="utf-8")
    # Also test Rung 0 orphan temp file cleanup
    (proj / "pack_RP" / "junk.tmp").write_text("x", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "forge@test.local"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Forge Test"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(proj), check=True, capture_output=True)

    patch_file = tmp_path / "ship.patch"
    patch_file.write_text(
        "\n".join([
            "--- a/pack_RP/junk.tmp",
            "+++ b/pack_RP/junk.tmp",
            "@@ -1,1 +1,1 @@ # ORPHAN_TEMP_FILE (x1): stale temp",
        ]) + "\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "rag2.sqlite"

    dry = pvp.promote_verified_patch(proj, patch_file, dry_run=True, db_path=db_path)
    assert dry["ok"] is True
    assert dry["action"] == "dry_run"
    assert dry["hunks_accepted"] == 1
    assert (proj / "pack_RP" / "junk.tmp").is_file()  # dry_run never mutates live repo

    # Note: junk.tmp unlink produces empty unified diff for file deletion; test with JSON hunk for apply+rollback
    (proj / "pack_RP" / "models" / "entity" / "ship.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.ship", "texture_width": 64, "texture_height": 64},
            "bones": [{
                "name": "left_wing",
                "pivot": [0, 4, 0],
                "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0], "inflate": -0.5}],
            }],
        }],
    }, indent=2) + "\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add trap"], cwd=str(proj), check=True, capture_output=True)
    before_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(proj), capture_output=True, text=True).stdout.strip()

    patch_json = tmp_path / "ship_json.patch"
    patch_json.write_text(
        "\n".join([
            "--- a/pack_RP/models/entity/ship.geo.json",
            "+++ b/pack_RP/models/entity/ship.geo.json",
            "@@ -1,1 +1,1 @@ # MIRROR_INFLATE_TRAP (x1): negative inflate",
        ]) + "\n",
        encoding="utf-8",
    )
    applied = pvp.promote_verified_patch(proj, patch_json, apply=True, db_path=db_path)
    assert applied["ok"] is True
    assert applied["action"] == "applied"
    assert applied["safety_tag"].startswith("pre-forge-patch-")
    assert applied["applied_hunks"] == 1
    assert '"inflate": 0.0' in geo_path.read_text(encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT COUNT(*) FROM pure_steel").fetchone()[0] >= 1
    assert conn.execute("SELECT COUNT(*) FROM rag_recipes_fts").fetchone()[0] >= 1
    conn.close()

    rb = pvp.promote_verified_patch(proj, rollback=True, db_path=db_path)
    assert rb["ok"] is True
    assert rb["action"] == "rollback"
    after_rb_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(proj), capture_output=True, text=True).stdout.strip()
    assert after_rb_head == before_head
    assert '"inflate": -0.5' in geo_path.read_text(encoding="utf-8")
