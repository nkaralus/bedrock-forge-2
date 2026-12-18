"""donor_parity gate + SOP outer-loop: preflight/deploy recorded in the bus, duplicate project folders, pack icon, explorer select."""
import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from bedrock_forge_2 import deploy, outer_loop, parity, preflight, server


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def geo(path: Path, n_geo: int, cubes_each: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    g = [{"description": {"identifier": f"geometry.p{i}"}, "bones": [{"name": "b", "cubes": [{"origin": [0, 0, 0], "size": [1, 1, 1], "uv": [0, 0]}] * cubes_each}]} for i in range(n_geo)]
    path.write_text(json.dumps({"format_version": "1.12.0", "minecraft:geometry": g}))


def ent(path: Path, comps: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"format_version": "1.21.0", "minecraft:entity": {"description": {"identifier": "t:part"}, "components": comps}}))


GOOD = {"minecraft:physics": {"has_gravity": False, "has_collision": False}, "minecraft:pushable": {"is_pushable": False},
        "minecraft:damage_sensor": {"triggers": [{"cause": "all", "deals_damage": "no"}]}}


def ledger(root: Path, **kw):
    base = {"version": 1, "features": [{"id": "kit", "donor": "airship.js:3266", "status": "PORTED", "target": "BP/scripts/kit.js::placeShipKit", "proof": "tests/kit.test.mjs::kit"}]}
    base.update(kw)
    (root / "parity.json").write_text(json.dumps(base))
    (root / "BP/scripts").mkdir(parents=True, exist_ok=True)
    (root / "BP/scripts/kit.js").write_text("export function placeShipKit() {}\n")


def test_audit_is_silent_without_a_ledger_and_clean_with_a_good_one(env):
    server.project_init("par", "Par")
    root = env / "projects" / "par"
    assert parity.audit(root) == []
    geo(root / "RP/models/entity/part.geo.json", 82, 3)
    ent(root / "BP/entities/part.json", GOOD)
    (root / "blueprints").mkdir()
    (root / "blueprints/corvette.json").write_text(json.dumps({"blocks": [[0, 0, 0, "minecraft:oak_planks"]] * 1697}))
    ledger(root, shapes=[{"geo": "RP/models/entity/part.geo.json", "min_geometries": 82, "min_cubes": 200}],
           kits=[{"id": "corvette", "plan": "blueprints/corvette.json", "donor_blocks": 1697}], rig_entities=["BP/entities/part.json"])
    assert parity.audit(root) == []
    out = sb("par", "donor_parity", {})
    assert out["ok"] and out["counts"] == {"PORTED": 1}


def test_stub_geometry_short_kit_dropped_symbol_and_template_components_are_caught(env):
    server.project_init("par2", "Par2")
    root = env / "projects" / "par2"
    geo(root / "RP/models/entity/part.geo.json", 1, 6)                   # the 0.1.7 box
    ent(root / "BP/entities/part.json", {**GOOD, "minecraft:movement": {"value": 0.1}, "minecraft:navigation.walk": {}, "minecraft:can_climb": {},
                                         "minecraft:pushable": {"is_pushable": True}, "minecraft:physics": {"has_collision": True}})
    (root / "blueprints").mkdir()
    (root / "blueprints/corvette.json").write_text(json.dumps({"blocks": [[0, 0, 0, "x"]] * 64}))
    ledger(root, shapes=[{"geo": "RP/models/entity/part.geo.json", "min_geometries": 82, "min_cubes": 288}],
           kits=[{"id": "corvette", "plan": "blueprints/corvette.json", "donor_blocks": 1697}], rig_entities=["BP/entities/part.json"])
    (root / "BP/scripts/kit.js").write_text("// the function was deleted\n")
    errs = "\n".join(parity.audit(root))
    assert "stub geometry" in errs and "places 64 blocks, donor plan has 1697" in errs and "symbol 'placeShipKit'" in errs
    assert "minecraft:movement" in errs and "navigation.walk" in errs and "can_climb" in errs and "is pushable" in errs and "has_collision" in errs
    out = sb("par2", "donor_parity", {})
    assert not out["ok"] and len(out["problems"]) >= 7
    assert any("parity:" in e for e in preflight.run_preflight(root))     # package_pack runs this inside preflight


def test_ledger_rules_status_reason_proof(env):
    server.project_init("par3", "Par3")
    root = env / "projects" / "par3"
    ledger(root, features=[{"id": "a", "donor": "x:1", "status": "MAYBE"}, {"id": "b", "donor": "x:2", "status": "DEFERRED"},
                           {"id": "c", "donor": "x:3", "status": "PORTED", "target": "BP/scripts/kit.js::placeShipKit"},
                           {"id": "d", "donor": "x:4", "status": "OMITTED_WITH_REASON", "reason": "combat, R5"}])
    errs = "\n".join(parity.audit(root))
    assert "a: status must be" in errs and "b: DEFERRED needs a reason" in errs and "c: PORTED needs a proof" in errs and "d:" not in errs
    (root / "parity.json").write_text(json.dumps({"features": []}))
    assert "features is empty" in parity.audit(root)[0]


def test_donor_parity_without_ledger_is_refused(env):
    server.project_init("par4", "Par4")
    out = sb("par4", "donor_parity", {})
    assert out["ok"] is False and "no parity.json" in out["problems"][0]


# ---------------------------------------------------------------- bus recording
def test_record_step_lands_in_the_project_bus(env):
    server.project_init("bus1", "Bus1")
    root = env / "projects" / "bus1"
    rev = outer_loop.record_step(root, "deploy_pack", True, "BP 0.1.1", {"deployed": ["a"]})
    assert rev
    conn = sqlite3.connect(root / ".forge_bus.sqlite")
    ops = [r[0] for r in conn.execute("select op from forge_checkpoints")]
    bt = [r[0] for r in conn.execute("select op from branch_telemetry")]
    conn.close()
    assert "deploy_pack" in ops and "deploy_pack" in bt


# ---------------------------------------------------------------- duplicates + icons
def test_duplicate_project_folder_outside_forge2_projects_is_found_and_deploy_refuses_it(env, monkeypatch):
    server.project_init("dupe", "Dupe")
    root = env / "projects" / "dupe"
    stale = env / "elsewhere" / "dupe"
    (stale / "BP").mkdir(parents=True)
    (stale / "BP/manifest.json").write_text((root / "BP/manifest.json").read_text())
    monkeypatch.setenv("FORGE2_DUP_SCAN", str(env / "elsewhere"))
    assert outer_loop.find_duplicate_projects(root) == [str(stale.resolve())]
    com = env / "com"
    com.mkdir()
    with pytest.raises(deploy.DeployError, match="duplicate project folder"):
        deploy.deploy_project(root, com_mojang=com, roots=[com], allow_duplicate_folder=False)
    assert deploy.deploy_project(root, com_mojang=com, roots=[com], allow_duplicate_folder=True)["deployed"]


def test_solid_icon_fails_preflight_and_default_icon_is_not_blank(env, tmp_path):
    server.project_init("ico", "Ico")
    root = env / "projects" / "ico"
    Image.new("RGBA", (64, 64), (32, 46, 62, 255)).save(root / "RP" / "pack_icon.png")
    assert any("blank or near-blank" in e for e in preflight.check_pack_icons(root))
    outer_loop.default_icon(root / "RP" / "pack_icon.png", "ico:RP")
    assert preflight.check_pack_icons(root) == []
    Image.new("RGBA", (32, 32), (1, 2, 3, 255)).save(tmp_path / "small.png")
    assert "at least 64x64" in outer_loop.icon_problem(tmp_path / "small.png")


# ---------------------------------------------------------------- CLI: bus record + explorer select
def test_deploy_cli_records_in_bus_refuses_duplicates_and_opens_explorer(env, monkeypatch, capsys):
    import importlib.util, subprocess, sys
    spec = importlib.util.spec_from_file_location("deploy_pack_cli2", Path(__file__).resolve().parents[1] / "scripts" / "deploy_pack.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    server.project_init("clip", "Clip")
    root = env / "projects" / "clip"
    com = env / "com"
    com.mkdir()
    monkeypatch.setattr(deploy.os_profile, "all_com_mojang_roots", lambda env=None: [com])
    monkeypatch.setenv("FORGE2_COM_MOJANG", str(com))
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(sys, "platform", "win32")
    pkg = env / "x.mcaddon"
    assert cli.main([str(root), "--select", str(pkg)]) == 0
    assert calls and calls[0][0] == "explorer.exe" and calls[0][1] == f"/select,{pkg}"
    conn = sqlite3.connect(root / ".forge_bus.sqlite")
    assert "deploy_pack" in [r[0] for r in conn.execute("select op from forge_checkpoints")]
    conn.close()
    stale = env / "elsewhere" / "clip"
    (stale / "BP").mkdir(parents=True)
    (stale / "BP/manifest.json").write_text((root / "BP/manifest.json").read_text())
    monkeypatch.setenv("FORGE2_DUP_SCAN", str(env / "elsewhere"))
    deploy.bump_and_mint(root)
    capsys.readouterr()
    assert cli.main([str(root)]) == 1 and "duplicate project folder" in capsys.readouterr().out
    assert cli.main([str(root), "--allow-duplicate-folder"]) == 0
