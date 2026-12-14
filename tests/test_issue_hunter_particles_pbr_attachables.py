from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


def _load_ih():
    p = Path(__file__).resolve().parent.parent / "scripts" / "issue_hunter.py"
    spec = importlib.util.spec_from_file_location("test_ih_ppa", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["test_ih_ppa"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_battery_d_e_f_catch_pbr_relief_particles_and_attachables(tmp_path: Path) -> None:
    ih = _load_ih()
    proj = tmp_path / "ppa_addon"
    bp = proj / "pack_BP"
    rp = proj / "pack_RP"
    (bp / "items").mkdir(parents=True)
    (rp / "textures" / "blocks").mkdir(parents=True)
    (rp / "lighting").mkdir(parents=True)
    (rp / "particles").mkdir(parents=True)
    (rp / "attachables").mkdir(parents=True)
    (rp / "models" / "entity").mkdir(parents=True)

    (rp / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-p", "version": [1, 0, 0]}}), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-p", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-p", "version": [1, 0, 0]}]}), encoding="utf-8")

    # 1. Battery D: PBR_RELIEF_CONFLICT (both normal & heightmap) + SHADER_CONFIG_INVALID
    (rp / "textures" / "blocks" / "stone.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rp / "textures" / "blocks" / "stone.texture_set.json").write_text(json.dumps({
        "format_version": "1.21.30",
        "minecraft:texture_set": {"color": "stone", "normal": "stone_normal", "heightmap": "stone_heightmap"},
    }), encoding="utf-8")
    (rp / "lighting" / "bad.json").write_text("{bad json", encoding="utf-8")

    d_codes = {f["code"] for f in ih.run_battery_d(proj, emit=False)}
    assert "PBR_RELIEF_CONFLICT" in d_codes
    assert "SHADER_CONFIG_INVALID" in d_codes

    # 2. Battery E: PARTICLE_SPEC_INVALID + MOLANG_QUERY_OR_LINK_BROKEN in particle
    (rp / "particles" / "bad_mote.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "particle_effect": {
            "description": {"identifier": "x:bad_mote", "basic_render_parameters": {"material": "particles_alpha", "texture": "textures/particle/missing_tex"}},
            "components": {
                "minecraft:particle_initialization": {"creation_expression": "v.x = math.sin(1.0;"},
            },
        },
    }), encoding="utf-8")

    e_codes = {f["code"] for f in ih.run_battery_e(proj, emit=False)}
    assert "PARTICLE_SPEC_INVALID" in e_codes
    assert "DANGLING_RESOURCE_REF" in e_codes
    assert "MOLANG_QUERY_OR_LINK_BROKEN" in e_codes

    # 3. Battery F: attachable missing geometry & texture
    (rp / "models" / "entity" / "real.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.real"}, "bones": []}],
    }), encoding="utf-8")
    (rp / "attachables" / "torch.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "minecraft:attachable": {
            "description": {
                "identifier": "x:radiant_torch",
                "geometry": {"default": "geometry.missing_torch"},
                "textures": {"default": "textures/xero/missing_torch"},
            }
        },
    }), encoding="utf-8")

    f_findings = ih.run_battery_f(proj, emit=False)
    assert len([f for f in f_findings if f["code"] == "DANGLING_RESOURCE_REF"]) >= 2
