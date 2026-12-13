from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from bedrock_forge_2 import pack_resolver


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_resolve_pack_roots_all_layouts(tmp_path: Path) -> None:
    # 1. Standard BP/RP
    std = tmp_path / "std"
    (std / "BP").mkdir(parents=True)
    (std / "RP").mkdir(parents=True)
    assert pack_resolver.resolve_pack_roots(std) == [(std / "BP", std / "RP")]

    # 2. Standalone pack_BP/pack_RP
    standalone = tmp_path / "standalone"
    (standalone / "pack_BP").mkdir(parents=True)
    (standalone / "pack_RP").mkdir(parents=True)
    assert pack_resolver.resolve_pack_roots(standalone) == [(standalone / "pack_BP", standalone / "pack_RP")]

    # 3. World behavior_packs/resource_packs paired by UUID
    world = tmp_path / "world"
    bp1 = world / "behavior_packs" / "my_bp"
    rp1 = world / "resource_packs" / "my_rp"
    bp1.mkdir(parents=True)
    rp1.mkdir(parents=True)
    (rp1 / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-uuid-1", "version": [1, 0, 0]}}), encoding="utf-8")
    (bp1 / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-uuid-1"}, "dependencies": [{"uuid": "rp-uuid-1", "version": [1, 0, 0]}]}), encoding="utf-8")
    assert pack_resolver.resolve_pack_roots(world) == [(bp1, rp1)]


def test_battery_f_detects_all_four_cross_file_defects_in_pack_bp_rp(tmp_path: Path) -> None:
    ih = _load_script("issue_hunter")
    proj = tmp_path / "pack_addon"
    bp = proj / "pack_BP"
    rp = proj / "pack_RP"
    (bp / "entities").mkdir(parents=True)
    (bp / "items").mkdir(parents=True)
    (rp / "models" / "entity").mkdir(parents=True)
    (rp / "entity").mkdir(parents=True)
    (rp / "render_controllers").mkdir(parents=True)
    (rp / "textures").mkdir(parents=True)

    (rp / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-1", "version": [1, 0, 0]}}), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-1"}, "dependencies": [{"uuid": "rp-1", "version": [1, 0, 0]}]}), encoding="utf-8")
    (rp / "models" / "entity" / "mob.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.real_mob"}, "bones": []}],
    }), encoding="utf-8")
    (rp / "entity" / "mob.entity.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "minecraft:client_entity": {
            "description": {
                "identifier": "forge:mob_rp",
                "geometry": {"default": "geometry.missing_mob"},
                "textures": {"default": "textures/entity/missing_mob"},
                "render_controllers": ["controller.render.mob"],
            }
        },
    }), encoding="utf-8")
    (rp / "render_controllers" / "mob.rc.json").write_text(json.dumps({
        "format_version": "1.8.0",
        "render_controllers": {
            "controller.render.mob": {
                "geometry": "Geometry.ghost_key",
                "textures": ["Texture.default"],
            }
        },
    }), encoding="utf-8")
    (bp / "entities" / "mob.json").write_text(json.dumps({
        "format_version": "1.16.0",
        "minecraft:entity": {
            "description": {"identifier": "forge:mob_bp"},
            "components": {"minecraft:loot": {"table": "loot_tables/missing.json"}},
        },
    }), encoding="utf-8")
    (rp / "textures" / "item_texture.json").write_text(json.dumps({"texture_data": {"valid_icon": {"textures": "textures/items/valid"}}}), encoding="utf-8")
    (bp / "items" / "sword.json").write_text(json.dumps({
        "format_version": "1.20.50",
        "minecraft:item": {
            "description": {"identifier": "forge:sword"},
            "components": {"minecraft:icon": {"textures": {"default": "orphan_sword_icon"}}},
        },
    }), encoding="utf-8")

    findings = ih.run_battery_f(proj, emit=False)
    codes = {f["code"] for f in findings}
    assert "DANGLING_RESOURCE_REF" in codes
    assert "BROKEN_ENTITY_BRIDGE" in codes
    assert "RENDER_CONTROLLER_MISMATCH" in codes
    assert "SCRIPT_OR_ITEM_REF_ORPHAN" in codes


def test_harvest_addon_scans_pack_bp_rp_and_writes_patch(tmp_path: Path) -> None:
    ha = _load_script("harvest_addon")
    proj = tmp_path / "xero_like"
    bp = proj / "pack_BP"
    rp = proj / "pack_RP"
    (bp / "entities").mkdir(parents=True)
    (rp / "entity").mkdir(parents=True)
    (rp / "models" / "entity").mkdir(parents=True)
    (rp / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-1", "version": [1, 0, 0]}}), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-1"}, "dependencies": [{"uuid": "rp-1", "version": [1, 0, 0]}]}), encoding="utf-8")
    (rp / "models" / "entity" / "m.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.m"}, "bones": []}],
    }), encoding="utf-8")
    (rp / "entity" / "m.entity.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "minecraft:client_entity": {"description": {"identifier": "x:m_rp", "geometry": {"default": "geometry.missing_m"}}},
    }), encoding="utf-8")
    (bp / "entities" / "m.json").write_text(json.dumps({
        "format_version": "1.16.0",
        "minecraft:entity": {"description": {"identifier": "x:m_bp"}},
    }), encoding="utf-8")

    res = ha.harvest_addon(
        proj,
        max_tickets=10,
        dry_run=True,
        db_path=tmp_path / "rag2.sqlite",
        patches_dir=tmp_path / "patches",
        scrapyard_dir=tmp_path / "scrapyard",
    )
    assert res["ok"] is True
    assert res["findings"] >= 2
    assert Path(res["patch_file"]).is_file()
