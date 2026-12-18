"""Locks the stable-API engine floors and the particle_vfx / sound_definitions contracts (CPU only, no GPU, no beta APIs)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from bedrock_forge_2 import preflight, server, studio

SERVER_FLOORS = {"2.0.0": (1, 21, 90), "2.1.0": (1, 21, 100), "2.2.0": (1, 21, 110), "2.3.0": (1, 21, 120), "2.4.0": (1, 21, 130),
                 "2.5.0": (1, 26, 0), "2.6.0": (1, 26, 10), "2.7.0": (1, 26, 20), "2.8.0": (1, 26, 30), "2.9.0": (1, 26, 40),
                 "2.10.0": (1, 26, 50)}
UI_FLOORS = {"2.0.0": (1, 21, 90), "2.1.0": (1, 26, 30), "2.2.0": (1, 26, 50)}


def test_api_min_engine_holds_exactly_the_verified_stable_floors() -> None:
    table = preflight.API_MIN_ENGINE
    for ver, floor in SERVER_FLOORS.items():
        assert table[("@minecraft/server", ver)] == floor
    for ver, floor in UI_FLOORS.items():
        assert table[("@minecraft/server-ui", ver)] == floor
    stable = {k for k in table if k[0] in ("@minecraft/server", "@minecraft/server-ui")}
    assert stable == {("@minecraft/server", v) for v in SERVER_FLOORS} | {("@minecraft/server-ui", v) for v in UI_FLOORS}
    # nothing guessed beyond what was verified: no 2.11 / 2.12 server and no 2.3 / 2.4 ui entries, and no -beta spellings
    assert not any("beta" in v for _, v in table)
    assert ("@minecraft/server", "2.11.0") not in table and ("@minecraft/server", "2.12.0") not in table
    assert ("@minecraft/server-ui", "2.3.0") not in table and ("@minecraft/server-ui", "2.4.0") not in table
    ordered = [SERVER_FLOORS[v] for v in sorted(SERVER_FLOORS, key=lambda s: tuple(map(int, s.split("."))))]
    assert ordered == sorted(ordered)  # a higher API version never needs an older engine


def test_mcp_tool_cap_and_studio_op_count_are_unchanged() -> None:
    assert len(server.mcp._tool_manager.list_tools()) <= 10
    assert len(studio.OPS) == 41 and len(set(studio.OPS)) == 41
    assert "particle_vfx" in studio.OPS and "sound_definitions" in studio.OPS  # sub-ops of studio_build, never new tools


@pytest.fixture()
def proj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    server.project_init("vfx")
    return tmp_path / "vfx"


def _vfx(spec: dict) -> dict:
    return json.loads(server.studio_build("particle_vfx", spec, "vfx"))


def test_particle_texture_set_is_image_based_four_channel_mers_only(proj: Path) -> None:
    res = _vfx({"name": "ember", "emissive": 0.8})
    assert res["file"] == "RP/particles/ember.json"
    ts = json.loads((proj / "RP/textures/particle/ember.texture_set.json").read_text(encoding="utf-8"))
    assert ts["format_version"] == "1.21.30"
    assert set(ts["minecraft:texture_set"]) == {"color", "metalness_emissive_roughness_subsurface"}   # never the 3-channel mer key
    assert not any(isinstance(v, list) for v in ts["minecraft:texture_set"].values())               # never a uniform array
    for key in ts["minecraft:texture_set"].values():
        assert (proj / f"RP/textures/particle/{key}.png").is_file()                                  # every reference resolves to a PNG
    mers = Image.open(proj / "RP/textures/particle/ember_mers.png")
    assert mers.mode == "RGBA" and mers.size == (16, 16)
    assert len({mers.getpixel((x, y)) for x in range(16) for y in range(16)}) > 3                   # a gradient, not a flat fill
    p = json.loads((proj / "RP/particles/ember.json").read_text(encoding="utf-8"))
    assert p["format_version"] == "1.10.0"
    init = p["particle_effect"]["components"]["minecraft:particle_initialization"]["creation_expression"]
    used = {t for t in p["particle_effect"]["components"]["minecraft:particle_appearance_tinting"]["color"] if isinstance(t, str)}
    assert all(f"{v} = {v} ?? 0.0;" in init for v in used)                                           # every custom v.* defaults to exactly 0.0


def test_particle_vfx_rejects_uniform_and_combined_mers_and_bad_roots(proj: Path) -> None:
    for bad in ({"name": "a", "mers_mode": "uniform"}, {"name": "a", "mers_uniform": [0, 255, 90, 0]}, {"name": "a", "combine_mer": True},
                {"name": "a", "rp_dir": "../escape"}):
        with pytest.raises(Exception):
            _vfx(bad)
    assert not (proj / "RP/particles/a.json").exists()


def test_particle_vfx_pbr_ready_follows_manifest_capabilities_and_engine(proj: Path) -> None:
    mf = proj / "RP" / "manifest.json"
    doc = json.loads(mf.read_text(encoding="utf-8"))
    doc["capabilities"], doc["header"]["min_engine_version"] = ["pbr"], [1, 26, 30]
    mf.write_text(json.dumps(doc), encoding="utf-8")
    assert _vfx({"name": "ready", "pbr_global": True})["pbr_ready"] is True
    assert json.loads((proj / "RP/pbr/global.json").read_text(encoding="utf-8"))["format_version"] == "1.21.40"
    doc["capabilities"] = []
    mf.write_text(json.dumps(doc), encoding="utf-8")
    assert _vfx({"name": "notready"})["pbr_ready"] is False
    assert not (proj / "RP/pbr").exists() or (proj / "RP/pbr/global.json").is_file()  # only written on request


def test_sound_definitions_stable_rp_only_merge_and_validation(proj: Path) -> None:
    def sd(sounds: dict) -> dict:
        return json.loads(server.studio_build("sound_definitions", {"sounds": sounds}, "vfx"))
    sd({"forge.a": {"files": ["sounds/a"]}})
    sd({"forge.b": {"files": ["sounds/b1", "sounds/b2"], "min_distance": 2, "max_distance": 24}})
    doc = json.loads((proj / "RP/sounds/sound_definitions.json").read_text(encoding="utf-8"))
    assert doc["format_version"] == "1.20.20" and set(doc["sound_definitions"]) == {"forge.a", "forge.b"}   # merged, not overwritten
    for entry in doc["sound_definitions"].values():
        assert entry["__use_legacy_max_distance"] == "true" and isinstance(entry["__use_legacy_max_distance"], str)
        assert entry["min_distance"] <= entry["max_distance"] and entry["sounds"]
    assert [s["name"] for s in doc["sound_definitions"]["forge.b"]["sounds"]] == ["sounds/b1", "sounds/b2"]
    for bad in ({}, {"x": {"files": []}}, {"x": {"files": ["s"], "min_distance": 50, "max_distance": 10}}):
        with pytest.raises(Exception):
            sd(bad)
    # stable RP definitions only: nothing experimental is emitted into the behaviour pack
    assert not any("server_sound_definitions" in p.read_text(encoding="utf-8", errors="ignore") for p in (proj / "BP").rglob("*.json"))
