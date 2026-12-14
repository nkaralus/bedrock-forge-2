"""Tests for Battery E (Multi-Bone Kinematic & Molang Jigs) and worktree-isolated harvest_addon.py."""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_battery_e_catches_kinematic_and_molang_faults(tmp_path: Path) -> None:
    proj = tmp_path / "kin_proj"
    (proj / "RP" / "models" / "entity").mkdir(parents=True)
    (proj / "RP" / "animations").mkdir(parents=True)
    (proj / "RP" / "entity").mkdir(parents=True)

    # 1. Orphan parent + detached pivot
    geo = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.kin", "texture_width": 64, "texture_height": 64},
            "bones": [
                {"name": "root", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0]}]},
                {"name": "orphan", "parent": "missing_bone", "pivot": [0, 0, 0], "cubes": []},
                {"name": "detached", "parent": "root", "pivot": [0, 50, 0], "cubes": []},
            ],
        }],
    }
    (proj / "RP" / "models" / "entity" / "kin.geo.json").write_text(json.dumps(geo), encoding="utf-8")

    # 2. Extreme keyframe rotation + unbalanced Molang parens
    anim = {
        "format_version": "1.8.0",
        "animations": {
            "animation.kin.walk": {
                "bones": {
                    "root": {"rotation": {"0.0": [120.0, 0.0, 0.0], "0.5": ["math.sin(q.anim_time", 0.0, 0.0]}}
                }
            }
        },
    }
    (proj / "RP" / "animations" / "kin.animation.json").write_text(json.dumps(anim), encoding="utf-8")

    # 3. Broken animation link in client_entity
    ent = {
        "format_version": "1.10.0",
        "minecraft:client_entity": {
            "description": {"identifier": "demo:kin", "animations": {"idle": "animation.kin.missing_idle"}}
        },
    }
    (proj / "RP" / "entity" / "kin.entity.json").write_text(json.dumps(ent), encoding="utf-8")

    ih = _load_script("issue_hunter")
    findings = ih.run_battery_e(proj, emit=False)
    codes = {f["code"] for f in findings}
    assert {
        "HIERARCHY_CYCLE_OR_ORPHAN",
        "PIVOT_SOCKET_DETACH",
        "COMPOUND_KINEMATIC_CLIP",
        "MOLANG_QUERY_OR_LINK_BROKEN",
    } <= codes


def test_harvest_addon_worktree_isolation_and_patch_export(tmp_path: Path) -> None:
    addon = tmp_path / "demo_addon"
    (addon / "RP" / "models" / "entity").mkdir(parents=True)
    (addon / "BP").mkdir(parents=True)
    (addon / "RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "1111", "version": [1, 0, 0]}}), encoding="utf-8")
    (addon / "BP" / "manifest.json").write_text(json.dumps({"dependencies": [{"uuid": "1111", "version": [1, 0, 0]}]}), encoding="utf-8")
    (addon / "RP" / "models" / "entity" / "a.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.a", "texture_width": 64, "texture_height": 64},
            "bones": [{"name": "bad", "parent": "nope", "pivot": [0, 0, 0], "cubes": []}],
        }],
    }), encoding="utf-8")

    subprocess.run(["git", "init"], cwd=str(addon), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(addon), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(addon), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(addon), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(addon), check=True, capture_output=True)

    ha = _load_script("harvest_addon")
    res = ha.harvest_addon(
        addon_path=addon,
        max_tickets=10,
        dry_run=True,
        db_path=tmp_path / "rag2.sqlite",
        patches_dir=addon / "patches",
        scrapyard_dir=tmp_path / "scrapyard",
    )
    assert res["ok"] is True
    assert res["worktree_isolated"] is True
    assert res["findings"] >= 1
    assert Path(res["patch_file"]).is_file()

    # Confirm live addon repo git status is completely clean (never mutated in place)
    st = subprocess.run(["git", "status", "--porcelain", "--", "BP", "RP"], cwd=str(addon), capture_output=True, text=True)
    assert st.stdout.strip() == ""
