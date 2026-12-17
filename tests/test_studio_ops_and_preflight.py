"""Unit tests for spawn_rules, loot_table, local_lighting studio_build ops and preflight Script v2 / lighting lints."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bedrock_forge_2 import preflight, server


def test_new_studio_ops_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    proj = tmp_path / "ops_test"
    server.project_init("ops_test")

    sr = json.loads(server.studio_build("spawn_rules", {
        "entity": "sentinel",
        "population_control": "monster",
        "min_brightness": 0,
        "max_brightness": 7,
        "weight": 55,
        "spawns_underground": True,
    }, "ops_test"))
    assert sr["file"] == "BP/spawn_rules/sentinel.json"
    sr_doc = json.loads((proj / "BP/spawn_rules/sentinel.json").read_text(encoding="utf-8"))
    assert sr_doc["format_version"] == "1.8.0"
    assert "minecraft:spawns_underground" in sr_doc["minecraft:spawn_rules"]["conditions"][0]

    lt = json.loads(server.studio_build("loot_table", {
        "path": "entities/sentinel.json",
        "rolls": {"min": 1, "max": 2},
        "entries": [{"name": "minecraft:iron_ingot", "weight": 10, "count": {"min": 1, "max": 3}}],
        "random_chance_with_looting": {"chance": 0.5, "looting_multiplier": 0.1},
    }, "ops_test"))
    assert lt["file"] == "BP/loot_tables/entities/sentinel.json"
    lt_doc = json.loads((proj / "BP/loot_tables/entities/sentinel.json").read_text(encoding="utf-8"))
    assert lt_doc["pools"][0]["conditions"][0]["condition"] == "random_chance_with_looting"

    ll = json.loads(server.studio_build("local_lighting", {
        "lights": {
            "forge:brazier": {"light_color": "#ff9e44", "light_type": "point_light"},
            "forge:glow_ore": {"light_color": [0.2, 0.8, 1.0], "light_type": "static_light"},
        },
    }, "ops_test"))
    assert ll["file"] == "RP/local_lighting/local_lighting.json"
    assert ll["lights"] == 2
    ll_doc = json.loads((proj / "RP/local_lighting/local_lighting.json").read_text(encoding="utf-8"))
    assert ll_doc["format_version"] == "1.21.120"
    assert ll_doc["minecraft:local_light_settings"]["forge:brazier"]["light_type"] == "point_light"


def test_local_lighting_rejects_legacy_global(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    proj = tmp_path / "legacy_light"
    server.project_init("legacy_light")
    (proj / "RP/point_lights").mkdir(parents=True, exist_ok=True)
    (proj / "RP/point_lights/global.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="deprecated"):
        server.studio_build("local_lighting", {
            "lights": {"forge:brazier": {"light_color": "#ff9e44", "light_type": "point_light"}},
        }, "legacy_light")


def test_preflight_script_v2_and_lighting_lints(tmp_path: Path) -> None:
    proj = tmp_path / "lint_pack"
    (proj / "BP/scripts").mkdir(parents=True)
    (proj / "BP/blocks").mkdir(parents=True)
    (proj / "RP/point_lights").mkdir(parents=True)
    (proj / "RP/local_lighting").mkdir(parents=True)
    (proj / "RP/cubemaps").mkdir(parents=True)

    (proj / "BP/manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "bp", "uuid": "11111111-1111-1111-1111-111111111111", "version": [1, 0, 0], "min_engine_version": [1, 21, 30]},
        "dependencies": [{"module_name": "@minecraft/server", "version": "2.0.0"}],
    }), encoding="utf-8")
    (proj / "RP/manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "rp", "uuid": "22222222-2222-2222-2222-222222222222", "version": [1, 0, 0], "min_engine_version": [1, 21, 30]},
    }), encoding="utf-8")
    (proj / "BP/scripts/main.js").write_text(
        "world.beforeEvents.worldInitialize.subscribe(() => {});\n"
        "world.afterEvents.worldInitialize.subscribe(() => {});\n",
        encoding="utf-8",
    )
    (proj / "BP/blocks/lamp.json").write_text(json.dumps({
        "format_version": "1.21.30",
        "minecraft:block": {
            "description": {"identifier": "test:lamp"},
            "components": {"minecraft:custom_components": ["test:legacy_comp"]},
        },
    }), encoding="utf-8")
    (proj / "RP/point_lights/global.json").write_text("{}", encoding="utf-8")
    (proj / "RP/local_lighting/local_lighting.json").write_text("{}", encoding="utf-8")
    (proj / "RP/cubemaps/sky.json").write_text("{}", encoding="utf-8")

    errs = preflight.run_preflight(proj)
    joined = "\n".join(errs)
    assert "@minecraft/server 2.0.0 needs min_engine_version >= [1, 21, 90]" in joined
    assert "system.beforeEvents.startup" in joined
    assert "world.afterEvents.worldLoad" in joined
    assert "flattened Custom Components v2" in joined
    assert "RP/point_lights/global.json is deprecated" in joined
    assert "below [1, 21, 120]" in joined
    assert "below [1, 21, 130]" in joined
