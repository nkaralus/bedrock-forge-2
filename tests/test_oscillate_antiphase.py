"""anim_procedural_cycle `oscillate`: bones are in phase by default; an explicit phase_lag=0.5 alternates them (walk legs)."""
from __future__ import annotations

import json
from pathlib import Path

from bedrock_forge_2 import animation_compiler


def _root(tmp_path: Path) -> Path:
    geo = {"format_version": "1.12.0", "minecraft:geometry": [{
        "description": {"identifier": "geometry.walker", "texture_width": 64, "texture_height": 64},
        "bones": [{"name": "leg_l", "pivot": [1, 12, 0], "cubes": [{"origin": [0.5, 0, -1], "size": [2, 12, 2], "uv": [0, 0]}]},
                  {"name": "leg_r", "pivot": [-1, 12, 0], "cubes": [{"origin": [-2.5, 0, -1], "size": [2, 12, 2], "uv": [8, 0]}]}]}]}
    d = tmp_path / "RP" / "models" / "entity"
    d.mkdir(parents=True)
    (d / "walker.geo.json").write_text(json.dumps(geo), encoding="utf-8")
    return tmp_path


def _x(doc: dict, bone: str, t: str) -> float:
    kf = doc["animations"]["animation.walker.walk"]["bones"][bone]["rotation"][t]
    return (kf["post"] if isinstance(kf, dict) else kf)[0]


def _compile(root: Path, **extra) -> dict:
    spec = {"entity": "walker", "animation": "walk", "intent": "oscillate", "bones": ["leg_l", "leg_r"], "axis": "x",
            "amplitude_deg": 24.0, "duration": 1.0, **extra}
    return animation_compiler.compile_procedural_cycle(root, spec)[1]


def test_default_oscillate_keeps_bones_in_phase(tmp_path):
    doc = _compile(_root(tmp_path))
    assert _x(doc, "leg_l", "0.25") == _x(doc, "leg_r", "0.25") == 24.0  # unchanged legacy behaviour
    assert _x(doc, "leg_l", "0.75") == _x(doc, "leg_r", "0.75") == -24.0


def test_phase_lag_half_puts_the_legs_in_antiphase(tmp_path):
    doc = _compile(_root(tmp_path), phase_lag=0.5)
    assert (_x(doc, "leg_l", "0.25"), _x(doc, "leg_l", "0.75")) == (24.0, -24.0)
    assert (_x(doc, "leg_r", "0.25"), _x(doc, "leg_r", "0.75")) == (-24.0, 24.0)
