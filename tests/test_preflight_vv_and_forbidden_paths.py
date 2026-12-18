"""BF2-003: opt-in Vibrant Visuals preflight (F2) and FORGE_RULES.json `forbidden_paths` enforcement (F4). CPU only."""
from __future__ import annotations

import json
from pathlib import Path

from bedrock_forge_2 import addon_rules, preflight

BAD_PARTICLE = {"particle_effect": {"components": {
    "minecraft:particle_initialization": {"creation_expression": "v.tint = v.tint ?? 1.0;"},
    "minecraft:particle_appearance_tinting": {"color": ["v.tint", 0, 0, 1]}}}}


def _w(p: Path, doc) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc) if not isinstance(doc, str) else doc, encoding="utf-8")


def _rp(root: Path, caps=None, engine=(1, 21, 90), folder="RP") -> Path:
    rp = root / folder
    mf = {"format_version": 2, "header": {"min_engine_version": list(engine)}}
    if caps is not None:
        mf["capabilities"] = caps
    _w(rp / "manifest.json", mf)
    return rp


def _vv(root: Path):
    return [e for e in preflight.check_vibrant_visuals(root)]


# ---- F2 -------------------------------------------------------------------------------------------------------
def test_pbr_pack_runs_full_validate_rp_and_fails(tmp_path: Path) -> None:
    rp = _rp(tmp_path, caps=["pbr"])
    _w(rp / "lighting" / "bad.json", "{ not json")
    errs = _vv(tmp_path)
    assert any("vibrant_visuals: RP:" in e and "lighting/bad.json" in e for e in errs)


def test_vv_folder_without_pbr_capability_is_validated_fully(tmp_path: Path) -> None:
    _rp(tmp_path, caps=[])
    (tmp_path / "RP" / "atmospherics").mkdir()
    assert any("capabilities must include 'pbr'" in e for e in _vv(tmp_path))


def test_non_pbr_pack_with_particles_still_fails_bad_molang(tmp_path: Path) -> None:
    rp = _rp(tmp_path, caps=[], engine=(1, 20, 0))                   # no pbr, old engine: full validate_rp would object, so it must not run
    _w(rp / "particles" / "spark.json", BAD_PARTICLE)
    errs = _vv(tmp_path)
    assert len(errs) == 1 and "v.tint" in errs[0] and "?? 0.0" in errs[0]
    assert not any("pbr" in e or "min_engine_version" in e for e in errs)


def test_non_pbr_pack_with_zero_default_particles_passes(tmp_path: Path) -> None:
    rp = _rp(tmp_path, caps=[])
    good = json.loads(json.dumps(BAD_PARTICLE))
    good["particle_effect"]["components"]["minecraft:particle_initialization"]["creation_expression"] = "v.tint = v.tint ?? 0.0;"
    _w(rp / "particles" / "spark.json", good)
    assert _vv(tmp_path) == []


def test_plain_pack_is_not_a_vibrant_visuals_error(tmp_path: Path) -> None:
    _rp(tmp_path, caps=None, engine=(1, 20, 0))
    (tmp_path / "BP").mkdir()
    assert _vv(tmp_path) == []
    assert preflight.check_forbidden_paths(tmp_path) == []


def test_pack_rp_layout_is_covered_too(tmp_path: Path) -> None:
    rp = _rp(tmp_path, caps=[], folder="pack_RP")
    _w(rp / "particles" / "spark.json", BAD_PARTICLE)
    assert any("vibrant_visuals: pack_RP:" in e for e in _vv(tmp_path))


# ---- F4 -------------------------------------------------------------------------------------------------------
def _rules(root: Path, **rules) -> None:
    _w(root / "FORGE_RULES.json", rules)


def test_loader_defaults_forbidden_paths_to_empty(tmp_path: Path) -> None:
    assert addon_rules.load_addon_rules(tmp_path)["forbidden_paths"] == []
    _rules(tmp_path, forbidden_paths=["pbr/global.json"])
    assert addon_rules.load_addon_rules(tmp_path)["forbidden_paths"] == ["pbr/global.json"]


def test_exact_forbidden_path_is_blocked(tmp_path: Path) -> None:
    _rules(tmp_path, forbidden_paths=["pbr/global.json"])
    _w(tmp_path / "RP" / "pbr" / "global.json", {})
    errs = preflight.check_forbidden_paths(tmp_path)
    assert len(errs) == 1 and "RP/pbr/global.json" in errs[0] and "pbr/global.json" in errs[0]
    assert errs == [e for e in preflight.run_preflight(tmp_path) if e.startswith("forbidden_paths:")]  # wired into run_preflight


def test_glob_forbidden_path_is_blocked_in_rp_and_pack_rp(tmp_path: Path) -> None:
    _rules(tmp_path, forbidden_paths=["color_grading/*.json", "atmospherics/*.json"])
    _w(tmp_path / "RP" / "color_grading" / "warm.json", {})
    _w(tmp_path / "pack_RP" / "atmospherics" / "sky.json", {})
    errs = preflight.check_forbidden_paths(tmp_path)
    assert len(errs) == 2
    assert any("RP/color_grading/warm.json" in e for e in errs) and any("pack_RP/atmospherics/sky.json" in e for e in errs)


def test_forbidden_path_matches_in_bp_and_with_root_relative_pattern(tmp_path: Path) -> None:
    _rules(tmp_path, forbidden_paths=["BP/scripts/other_pack.js"])
    _w(tmp_path / "BP" / "scripts" / "other_pack.js", "//")
    assert len(preflight.check_forbidden_paths(tmp_path)) == 1


def test_allowed_path_passes(tmp_path: Path) -> None:
    _rules(tmp_path, forbidden_paths=["color_grading/*.json", "pbr/global.json"])
    _w(tmp_path / "RP" / "textures" / "blocks" / "a.png", "x")
    _w(tmp_path / "RP" / "lighting" / "mine.json", {})
    assert preflight.check_forbidden_paths(tmp_path) == []


def test_protected_paths_alone_never_block_the_owner(tmp_path: Path) -> None:
    _rules(tmp_path, protected_paths=["pack_RP/atmospherics", "pack_RP/color_grading/*.json"])
    _w(tmp_path / "pack_RP" / "atmospherics" / "atmospherics.json", {})
    _w(tmp_path / "pack_RP" / "color_grading" / "c.json", {})
    assert preflight.check_forbidden_paths(tmp_path) == []
    assert addon_rules.load_addon_rules(tmp_path)["forbidden_paths"] == []


def test_pack_without_rules_file_is_unaffected(tmp_path: Path) -> None:
    _w(tmp_path / "RP" / "pbr" / "global.json", {})
    assert preflight.check_forbidden_paths(tmp_path) == []
