import json
from pathlib import Path

import pytest

from bedrock_forge_2 import server, sop, vibrant_visuals as vv, worker_manager


def _w(root: Path, rel: str, doc) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


def _good_rp(root: Path) -> Path:
    rp = root / "pack_RP"
    _w(rp, "manifest.json", {"format_version": 2, "header": {"min_engine_version": [1, 21, 90]},
                             "capabilities": ["pbr"], "subpacks": [{"folder_name": "soft_shadows", "name": "Soft"}]})
    _w(rp, "lighting/global.json", {"format_version": "1.21.80", "minecraft:lighting_settings": {
        "description": {"identifier": "t:light"}, "ambient": {"illuminance": 0.0, "color": "#ffffff"}, "emissive": {"desaturation": 0.1}}})
    _w(rp, "color_grading/default.json", {"format_version": "1.21.90", "minecraft:color_grading_settings": {
        "description": {"identifier": "t:grade"}, "color_grading": {"midtones": {"contrast": [1, 1, 1]},
        "temperature": {"enabled": True, "temperature": 6500, "type": "white_balance"}}, "tone_mapping": {"operator": "reinhard"}}})
    _w(rp, "atmospherics/default.json", {"format_version": "1.21.40", "minecraft:atmosphere_settings": {
        "description": {"identifier": "t:atmo"}, "sun_glare_shape": {"0.0": 0.5}, "horizon_blend_stops": {"min": {"0.0": 0.1}}}})
    _w(rp, "water/ocean.json", {"format_version": "1.21.120", "minecraft:water_settings": {
        "description": {"identifier": "t:water"}, "particle_concentrations": {"cdom": 1.5, "chlorophyll": 0.4, "suspended_sediment": 10}}})
    _w(rp, "fogs/default.json", {"format_version": "1.21.90", "minecraft:fog_settings": {"description": {"identifier": "t:fog"}}})
    _w(rp, "biomes/plains.client_biome.json", {"format_version": "1.21.130", "minecraft:client_biome": {
        "description": {"identifier": "plains"}, "components": {
            "minecraft:lighting_identifier": {"lighting_identifier": "t:light"},
            "minecraft:color_grading_identifier": {"color_grading_identifier": "t:grade"},
            "minecraft:atmosphere_identifier": {"atmosphere_identifier": "t:atmo"},
            "minecraft:water_identifier": {"water_identifier": "t:water"},
            "minecraft:fog_appearance": {"fog_identifier": "t:fog"}}}})
    _w(rp, "local_lighting/local_lighting.json", {"format_version": "1.21.120", "minecraft:local_light_settings": {
        "minecraft:torch": {"light_color": "#ffaa55", "light_type": "point_light"},
        "minecraft:lava": {"light_color": [255, 120, 20], "light_type": "static_light"}}})
    _w(rp, "shadows/global.json", {"format_version": "1.21.80", "minecraft:shadow_settings": {"shadow_style": "soft_shadows", "texel_size": 32}})
    _w(rp, "subpacks/soft_shadows/shadows/global.json", {"format_version": "1.21.80", "minecraft:shadow_settings": {"shadow_style": "soft_shadows"}})
    return rp


def test_sop_has_vibrant_visuals_standard_and_negative_rules() -> None:
    d = sop.load()
    body = d["vibrant_visuals"]
    for needle in ("client_biome.json", "minecraft:lighting_identifier", "minecraft:water_identifier", "minecraft:fog_appearance",
                   "local_lighting.json", "point_light", "static_light", "shadow_style", "texel_size", "subpacks",
                   "reinhard", "temperature", "CDOM".lower(), "suspended_sediment", "henyey_greenstein_g", "_mers.png", "BetterRTX"):
        assert needle.lower() in body.lower(), needle
    rules = d["negative_rules"]
    for needle in ("client_biome.json", "light_block", "point_light", "HLSL", "point_lights/global.json", "electric_spark", "rooted_dirt"):
        assert any(needle in r for r in rules), needle
    assert sop.summary()["vibrant_visuals_standard"] is True


def test_forge_guide_surfaces_vibrant_visuals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_rag2_search", lambda *a, **k: [])
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, keep_alive=False, **kw: "plan")
    data = json.loads(server.forge_guide(task="vibrant visuals biome lighting"))
    assert "client_biome" in data["sop"]["vibrant_visuals"]


def test_good_pack_passes(tmp_path: Path) -> None:
    assert vv.validate_rp(_good_rp(tmp_path)) == []


@pytest.mark.parametrize("mutate,needle", [
    (lambda rp: (rp / "biomes/plains.client_biome.json").unlink(), "no *.client_biome.json"),
    (lambda rp: _w(rp, "biomes/desert.client_biome.json", {"format_version": "1.21.130", "minecraft:client_biome": {
        "description": {"identifier": "desert"}, "components": {"minecraft:lighting_identifier": {"lighting_identifier": "t:nope"}}}}), "resolves to nothing"),
    (lambda rp: _w(rp, "shadows/global.json", {"format_version": "1.21.80", "minecraft:shadow_settings": {"shadow_style": "pcf"}}), "shadow_style"),
    (lambda rp: _w(rp, "water/ocean.json", {"format_version": "1.21.90", "minecraft:water_settings": {"description": {"identifier": "t:water"}}}), "must be 1.21.120"),
    (lambda rp: _w(rp, "atmospherics/default.json", {"format_version": "1.21.40", "minecraft:atmosphere_settings": {
        "description": {"identifier": "t:atmo"}, "sun_glare_shape": 0.5}}), "keyframe map"),
    (lambda rp: _w(rp, "local_lighting/local_lighting.json", {"format_version": "1.21.120", "minecraft:local_light_settings": {
        f"t:l{i}": {"light_color": "#ffffff", "light_type": "point_light"} for i in range(25)}}), "exceed the budget"),
    (lambda rp: _w(rp, "particles/spark.json", {"id": "minecraft:electric_spark_emitter"}), "banned id"),
    (lambda rp: _w(rp, "point_lights/global.json", {}), "deprecated"),
    (lambda rp: (rp / "subpacks/soft_shadows/shadows/global.json").unlink() or (rp / "subpacks/soft_shadows/shadows").rmdir() or (rp / "subpacks/soft_shadows").rmdir(), "subpack folder"),
])
def test_bad_pack_fails_loudly(tmp_path: Path, mutate, needle: str) -> None:
    rp = _good_rp(tmp_path)
    mutate(rp)
    problems = vv.validate_rp(rp)
    assert any(needle in p for p in problems), problems
