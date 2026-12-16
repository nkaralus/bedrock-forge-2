"""Tests for Phase 3 pbr_compiler (1.16.100 _mer + _normal, surface-law gates) and compat_matrix script drift split."""
from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from bedrock_forge_2 import pbr_compiler, quality, server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_pbr_compiler_studio_build_and_gates(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("pbr_demo")
    server.studio_build("create_rig", {"name": "bot", "template": "biped", "overwrite": True}, "pbr_demo")
    server.studio_build("compile_geo", {"rig": "bot", "kind": "entity", "identifier": "geometry.bot"}, "pbr_demo")
    out = json.loads(server.studio_build("paint_pbr", {"rig": "bot", "name": "bot", "backend": "pbr_compiler"}, "pbr_demo"))

    assert out["backend"] == "pbr_compiler"
    assert out["format_version"] == "1.16.100"
    assert out["dual_relief_conflict"] is False

    tex_dir = tmp_path / "pbr_demo" / "RP" / "textures" / "entity"
    assert (tex_dir / "bot.png").is_file()
    assert (tex_dir / "bot_mer.png").is_file()
    assert (tex_dir / "bot_normal.png").is_file()
    tset = json.loads((tex_dir / "bot.texture_set.json").read_text(encoding="utf-8"))
    assert tset["format_version"] == "1.16.100"
    assert tset["minecraft:texture_set"]["metalness_emissive_roughness"] == "bot_mer"
    assert tset["minecraft:texture_set"]["normal"] == "bot_normal"
    assert "heightmap" not in tset["minecraft:texture_set"]

    with Image.open(tex_dir / "bot.png") as im:
        assert pbr_compiler.check_albedo_luminance(im) is None

    # Inject dual normal+heightmap -> quality.precheck & issue_hunter must catch PBR_DUAL_NORMAL_HEIGHT_CONFLICT
    bad_ts = dict(tset)
    bad_ts["minecraft:texture_set"] = {**tset["minecraft:texture_set"], "heightmap": "bot_heightmap"}
    (tex_dir / "bot.texture_set.json").write_text(json.dumps(bad_ts), encoding="utf-8")
    geo = json.loads((tmp_path / "pbr_demo" / "src" / "models" / "bot.geo.json").read_text(encoding="utf-8"))
    errs = quality.precheck(geo, tmp_path / "pbr_demo", "bot", "entity")
    assert any("PBR_DUAL_NORMAL_HEIGHT_CONFLICT" in e for e in errs)

    ih = _load_script("issue_hunter")
    d_codes = {f["code"] for f in ih.run_battery_d(tmp_path / "pbr_demo", emit=False)}
    assert "PBR_DUAL_NORMAL_HEIGHT_CONFLICT" in d_codes

    # Fix texture_set, inject pure white (255,255,255) pixel -> PBR_ALBEDO_LUMINANCE_CLAMP
    (tex_dir / "bot.texture_set.json").write_text(json.dumps(tset), encoding="utf-8")
    with Image.open(tex_dir / "bot.png") as im:
        bad_albedo = im.convert("RGBA")
    bad_albedo.putpixel((0, 0), (255, 255, 255, 255))
    bad_albedo.save(tex_dir / "bot.png")
    errs2 = quality.precheck(geo, tmp_path / "pbr_demo", "bot", "entity")
    assert any("PBR_ALBEDO_LUMINANCE_CLAMP" in e for e in errs2)
    d_codes2 = {f["code"] for f in ih.run_battery_d(tmp_path / "pbr_demo", emit=False)}
    assert "PBR_ALBEDO_LUMINANCE_CLAMP" in d_codes2


def test_compat_matrix_intra_pack_script_and_beta_blocking_and_com_mojang(tmp_path):
    cm = _load_script("compat_matrix")
    bdir = tmp_path / "bundles"
    (bdir / "bad_v2").mkdir(parents=True)
    with zipfile.ZipFile(bdir / "bad_v2" / "bad_v2.mcaddon", "w") as zf:
        zf.writestr("BP/manifest.json", json.dumps({
            "format_version": 2,
            "header": {"name": "bad_v2", "uuid": "00000000-0000-4000-8000-000000000011", "version": [1, 0, 0], "min_engine_version": [1, 21, 120]},
            "modules": [{"type": "script", "entry": "scripts/main.js", "uuid": "11111111-0000-4000-8000-000000000011", "version": [1, 0, 0]}],
            "dependencies": [{"module_name": "@minecraft/server", "version": "2.8.0-beta"}],
        }))
        zf.writestr("BP/scripts/main.js", "player.runCommandAsync('say hi'); player.applyKnockback(1, 0, 1, 0.5);")

    res = cm.build_compat_matrix(bundles_dir=bdir, out_matrix_path=tmp_path / "COMPAT.json")
    assert res["all_compatible"] is False
    assert res["global_collisions"]["beta_script_dependency"]
    assert res["global_collisions"]["intra_pack_script_api_mismatch"]

    # Test com.mojang discovery pairing *_bp + *_rp
    mj = tmp_path / "com.mojang"
    bp = mj / "development_behavior_packs" / "custom_pack_bp"
    rp = mj / "development_resource_packs" / "custom_pack_rp"
    bp.mkdir(parents=True)
    rp.mkdir(parents=True)
    (bp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "Custom", "uuid": "aaaaaaaa-0000-4000-8000-000000000001", "version": [1, 0, 0], "min_engine_version": [1, 21, 120]},
        "modules": [{"type": "data", "uuid": "aaaaaaaa-0000-4000-8000-000000000002", "version": [1, 0, 0]}],
    }), encoding="utf-8")
    (rp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "Custom", "uuid": "bbbbbbbb-0000-4000-8000-000000000001", "version": [1, 0, 0], "min_engine_version": [1, 21, 120]},
        "modules": [{"type": "resources", "uuid": "bbbbbbbb-0000-4000-8000-000000000002", "version": [1, 0, 0]}],
        "capabilities": ["pbr"],
    }), encoding="utf-8")
    discovered = cm._discover_com_mojang_entries(mj, set())
    assert len(discovered) == 1
    assert discovered[0]["bundle"] == "custom_pack"
    assert discovered[0]["vibrant_visuals_ready"] is True
