"""F1 latch: studio_build particle_vfx initialises every custom v.* Molang variable with `?? 0.0` and nothing else."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from bedrock_forge_2 import server, vibrant_visuals


@pytest.fixture()
def proj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    server.project_init("vfx0")
    return tmp_path / "vfx0"


def test_every_default_in_generated_particle_is_zero(proj: Path) -> None:
    server.studio_build("particle_vfx", {"name": "ember", "color": [255, 120, 40]}, "vfx0")
    doc = json.loads((proj / "RP/particles/ember.json").read_text(encoding="utf-8"))
    comps = doc["particle_effect"]["components"]
    init = comps["minecraft:particle_initialization"]["creation_expression"]
    defaults = re.findall(r"\?\?\s*([-+0-9.eE]+)", init)
    assert defaults, "no ?? defaults emitted"
    assert all(float(d) == 0.0 and d == "0.0" for d in defaults), init   # zero non-zero defaults
    used = {t[2:] for t in comps["minecraft:particle_appearance_tinting"]["color"] if isinstance(t, str) and t.startswith("v.")}
    assert used == {"color_r", "color_g", "color_b", "alpha"}
    for name in used:                                                     # every custom variable has its own default
        assert f"v.{name} = v.{name} ?? 0.0;" in init


def test_generated_particle_passes_the_vibrant_visuals_molang_check(proj: Path) -> None:
    server.studio_build("particle_vfx", {"name": "ember"}, "vfx0")
    problems: list[str] = []
    vibrant_visuals.check_particle_molang(proj / "RP", problems)
    assert problems == []
