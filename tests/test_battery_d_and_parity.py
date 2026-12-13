"""Tests for Battery D (PBR/UV/Mirror), package_pack BP/Script parity gates, and gauntlet_bench --live."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from PIL import Image

from bedrock_forge_2 import wal_bridge


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_battery_d_catches_pbr_mers_uv_and_mirror(tmp_path: Path) -> None:
    proj = tmp_path / "pbr_proj"
    tex_dir = proj / "RP" / "textures" / "entity"
    ent_dir = proj / "RP" / "models" / "entity"
    tex_dir.mkdir(parents=True)
    ent_dir.mkdir(parents=True)

    # 1. Missing color PNG + mismatched _mers.png size
    (tex_dir / "bad.texture_set.json").write_text(json.dumps({
        "format_version": "1.21.30",
        "minecraft:texture_set": {"color": "missing_color", "metalness_emissive_roughness": "bad_mers"},
    }), encoding="utf-8")
    Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(tex_dir / "bad_mers.png")
    # Also a second texture_set with valid color (32x32) but mismatched _mers (16x16)
    Image.new("RGBA", (32, 32), (10, 20, 30, 255)).save(tex_dir / "mismatch.png")
    (tex_dir / "mismatch.texture_set.json").write_text(json.dumps({
        "format_version": "1.21.30",
        "minecraft:texture_set": {"color": "mismatch", "metalness_emissive_roughness": "bad_mers"},
    }), encoding="utf-8")

    # 2. UV bleed overlap + negative inflate + asymmetric mirror
    geo = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.bad_pbr", "texture_width": 64, "texture_height": 64},
            "bones": [
                {"name": "left_wing", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0], "inflate": -0.5, "mirror": True}]},
                {"name": "right_wing", "pivot": [0, 0, 0], "cubes": [{"origin": [8, 0, 0], "size": [8, 8, 8], "uv": [2, 2]}]},
            ],
        }],
    }
    (ent_dir / "bad_pbr.geo.json").write_text(json.dumps(geo), encoding="utf-8")

    ih = _load_script("issue_hunter")
    findings = ih.run_battery_d(proj, emit=False)
    codes = {f["code"] for f in findings}
    assert {"PBR_MISSING_COLOR", "MERS_CHANNEL_OUT_OF_RANGE", "UV_BLEED_OVERLAP", "MIRROR_INFLATE_TRAP"} <= codes


def test_check_bp_rp_parity_catches_uuid_loot_and_script_errors(tmp_path: Path) -> None:
    proj = tmp_path / "parity_proj"
    (proj / "BP" / "loot_tables").mkdir(parents=True)
    (proj / "BP" / "scripts").mkdir(parents=True)
    (proj / "RP").mkdir(parents=True)

    (proj / "RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "1111-2222", "version": [1, 0, 0]}}), encoding="utf-8")
    (proj / "BP" / "manifest.json").write_text(json.dumps({
        "dependencies": [
            {"uuid": "9999-0000", "version": [1, 0, 0]},
            {"module_name": "@minecraft/server", "version": "1.15.0-beta"},
        ]
    }), encoding="utf-8")
    (proj / "BP" / "loot_tables" / "bad.json").write_text(json.dumps({"pools": [{"entries": [{"type": "item", "name": "minecraft:rooted_dirt"}]}]}), encoding="utf-8")
    (proj / "BP" / "scripts" / "main.js").write_text("import { world } from '@minecraft/server';\nimport { ActionFormData } from '@minecraft/server-ui';\n", encoding="utf-8")

    errs = wal_bridge.check_bp_rp_parity(proj)
    codes = {e["code"] for e in errs}
    assert {"BP_RP_UUID_MISMATCH", "LOOT_TABLE_INVALID_ID", "SCRIPT_BETA_FORBIDDEN", "SCRIPT_MODULE_UNPINNED"} <= codes


def test_gauntlet_bench_live_records_gauntlet_telemetry(tmp_path: Path) -> None:
    gb = _load_script("gauntlet_bench")
    db_path = tmp_path / "rag2.sqlite"
    out_dir = tmp_path / "data"

    res = gb.run_gauntlet(
        tier="9b",
        fixtures=1,
        dry_run=True,
        live=True,
        db_path=db_path,
        out_dir=out_dir,
        stage_fn=lambda stage, ctx, dry: {"ok": True, "forced_tokens": 10, "total_tokens": 100, "som_image": "shot.png"},
    )
    assert res["live"] is True
    assert res["first_pass_mcaddon_yield"] == 1.0
    assert res["stages"][0]["gbnf_forced_token_rate"] == 0.1
