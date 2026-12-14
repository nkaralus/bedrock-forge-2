from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_vd_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_vd_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_vanilla_allowlist_suppresses_false_positives(tmp_path: Path) -> None:
    ih = _load_script("issue_hunter")
    proj = tmp_path / "vanilla_inherit"
    bp = proj / "pack_BP"
    rp = proj / "pack_RP"
    (bp / "entities").mkdir(parents=True)
    (bp / "items").mkdir(parents=True)
    (rp / "models" / "entity").mkdir(parents=True)
    (rp / "entity").mkdir(parents=True)
    (rp / "textures").mkdir(parents=True)

    (rp / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-v", "version": [1, 0, 0]}}), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-v", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-v", "version": [1, 0, 0]}]}), encoding="utf-8")
    (rp / "models" / "entity" / "custom.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.custom_only"}, "bones": []}],
    }), encoding="utf-8")
    (rp / "entity" / "mob.entity.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "minecraft:client_entity": {
            "description": {
                "identifier": "forge:custom_mob",
                "geometry": {"default": "geometry.humanoid.custom"},
                "textures": {"default": "textures/entity/steve"},
                "animations": {"walk": "animation.humanoid.move"},
            }
        },
    }), encoding="utf-8")
    (bp / "entities" / "zombie.json").write_text(json.dumps({
        "format_version": "1.16.0",
        "minecraft:entity": {"description": {"identifier": "minecraft:zombie"}},
    }), encoding="utf-8")
    (rp / "textures" / "item_texture.json").write_text(json.dumps({"texture_data": {"custom_icon": {"textures": "textures/items/custom"}}}), encoding="utf-8")
    (bp / "items" / "stick.json").write_text(json.dumps({
        "format_version": "1.20.50",
        "minecraft:item": {
            "description": {"identifier": "minecraft:stick"},
            "components": {"minecraft:icon": {"textures": {"default": "stick"}}},
        },
    }), encoding="utf-8")

    findings = ih.run_battery_f(proj, emit=False)
    assert findings == []


def test_root_cause_deduplication_collapses_repeats() -> None:
    ih = _load_script("issue_hunter")
    raw = [
        {"code": "SCALE_BOUND_FAIL", "bone": "mob@scale=0.5", "target": "pack_RP/models/entity/mob.geo.json"},
        {"code": "SCALE_BOUND_FAIL", "bone": "mob@scale=1.0", "target": "pack_RP/models/entity/mob.geo.json"},
        {"code": "SCALE_BOUND_FAIL", "bone": "mob@scale=2.0", "target": "pack_RP/models/entity/mob.geo.json"},
        {"code": "POSE_FUZZ_FAIL", "bone": "wing_1", "target": "pack_RP/models/entity/mob_a.geo.json"},
        {"code": "POSE_FUZZ_FAIL", "bone": "wing_2", "target": "pack_RP/models/entity/mob_b.geo.json"},
    ]
    deduped = ih.deduplicate_findings(raw)
    assert len(deduped) == 2
    by_code = {d["code"]: d for d in deduped}
    assert by_code["SCALE_BOUND_FAIL"]["occurrence_count"] == 3
    assert by_code["POSE_FUZZ_FAIL"]["occurrence_count"] == 2
    assert len(by_code["POSE_FUZZ_FAIL"]["affected_files"]) == 2


def test_apply_addon_patch_monotonicity_accepts_fix_and_rejects_regression(tmp_path: Path) -> None:
    ap = _load_script("apply_addon_patch")
    proj = tmp_path / "addon"
    ent_dir = proj / "pack_RP" / "models" / "entity"
    ent_dir.mkdir(parents=True)
    (proj / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-1", "version": [1, 0, 0]}}), encoding="utf-8")
    (proj / "pack_BP").mkdir(parents=True)
    (proj / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-1", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-1", "version": [1, 0, 0]}]}), encoding="utf-8")

    # Good model except negative inflate on left_arm (MIRROR_INFLATE_TRAP)
    geo_path = ent_dir / "mob.geo.json"
    geo_doc = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.mob", "texture_width": 64, "texture_height": 64},
            "bones": [{
                "name": "left_arm",
                "pivot": [0, 8, 0],
                "cubes": [{"origin": [0, 0, 0], "size": [4, 8, 4], "uv": [0, 0], "inflate": -0.5}],
            }],
        }],
    }
    geo_path.write_text(json.dumps(geo_doc, indent=2) + "\n", encoding="utf-8")
    # Also an orphan temp file
    (proj / "pack_RP" / "stale.tmp").write_text("temp", encoding="utf-8")

    # Patch has: (1) valid Rung 0 MIRROR_INFLATE_TRAP hunk, (2) valid ORPHAN_TEMP_FILE hunk,
    # and (3) a regressing unified diff hunk that corrupts parent to missing_parent
    patch_file = tmp_path / "test.patch"
    patch_file.write_text(
        "\n".join([
            "--- a/pack_RP/models/entity/mob.geo.json",
            "+++ b/pack_RP/models/entity/mob.geo.json",
            "@@ -1,1 +1,1 @@ # MIRROR_INFLATE_TRAP (x1): negative inflate",
            "--- a/pack_RP/stale.tmp",
            "+++ b/pack_RP/stale.tmp",
            "@@ -1,1 +1,1 @@ # ORPHAN_TEMP_FILE (x1): stale temp",
            "--- a/pack_RP/models/entity/mob.geo.json",
            "+++ b/pack_RP/models/entity/mob.geo.json",
            "@@ -12,2 +12,3 @@",
            '           "name": "left_arm",',
            '+          "parent": "nonexistent_parent",',
            '           "pivot": [',
        ]) + "\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "rag2.sqlite"
    verified_out = proj / "patches" / "verified.patch"
    res = ap.apply_addon_patch(proj, patch_file, dry_run=False, db_path=db_path, verified_out=verified_out)
    assert res["ok"] is True
    assert res["hunks_accepted"] == 2
    assert res["hunks_rejected"] == 1
    assert res["final"]["total"] < res["baseline"]["total"]
    assert res["rejected"][0]["reason"].startswith("battery_regression")
    assert verified_out.is_file()

    # Confirm PURE_STEEL promotion with 1.5x organic weight
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT id, chosen_args_json FROM pure_steel").fetchall()
    conn.close()
    assert len(rows) == 2
    assert all(json.loads(cj).get("organic_weight") == 1.5 for _, cj in rows)
