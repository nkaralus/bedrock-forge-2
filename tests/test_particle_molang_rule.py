"""SOP: every custom v.* Molang variable in particles/*.json MUST default to 0.0 in particle_initialization.creation_expression."""
import json
from pathlib import Path

from bedrock_forge_2 import sop, vibrant_visuals


def _pack(root: Path, comps: dict) -> Path:
    rp = root / "RP"
    (rp / "particles").mkdir(parents=True)
    (rp / "manifest.json").write_text(json.dumps({"capabilities": ["pbr"], "header": {"min_engine_version": [1, 21, 90]}}))
    (rp / "particles" / "leaf.json").write_text(json.dumps({"particle_effect": {"components": comps}}))
    return rp


USES = {"minecraft:particle_initial_speed": "v.kick_speed + math.random(0.1, 0.3) + v.particle_age * v.emitter_age"}


def _errs(rp):
    return [e for e in vibrant_visuals.validate_rp(rp) if "Molang" in e]


def test_uninitialized_custom_variable_is_refused(tmp_path):
    errs = _errs(_pack(tmp_path, dict(USES)))
    assert len(errs) == 1 and "v.kick_speed" in errs[0] and "?? 0.0" in errs[0]


def test_default_must_be_zero_and_match_the_variable(tmp_path):
    for expr in ("v.kick_speed = v.kick_speed ?? 1.0;", "v.kick_speed = 0.0;", "v.other = v.other ?? 0.0;"):
        comps = {**USES, "minecraft:particle_initialization": {"creation_expression": expr}}
        assert _errs(_pack(tmp_path / expr[:6].replace(".", "_").replace(" ", "_") / str(hash(expr)), comps)), expr


def test_initialized_variable_and_builtins_pass(tmp_path):
    comps = {**USES, "minecraft:particle_initialization": {"creation_expression": "v.kick_speed = v.kick_speed ?? 0.0;"}}
    assert not _errs(_pack(tmp_path, comps))
    assert not _errs(_pack(tmp_path / "b", {"minecraft:particle_initial_speed": "v.particle_age * 2 + variable.emitter_age"}))


def test_variable_prefix_form_is_checked_too(tmp_path):
    comps = {"minecraft:particle_initial_speed": "variable.wind_x * 2"}
    assert _errs(_pack(tmp_path, comps))
    comps["minecraft:particle_initialization"] = {"creation_expression": "variable.wind_x = variable.wind_x ?? 0.0;"}
    assert not _errs(_pack(tmp_path / "ok", comps))


def test_rule_in_sop():
    text = Path(sop.__file__).resolve().parents[2].joinpath("SOP.md").read_text(encoding="utf-8")
    assert "MUST have a `?? 0.0` default in `minecraft:particle_initialization.creation_expression`" in text
    assert "MolangVariableMap" in text and "every `spawnParticle` call" in text
