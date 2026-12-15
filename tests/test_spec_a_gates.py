"""Tests for all 7 Spec A deterministic gates."""
from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}_spec_a", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_noop_zero_delta_patch_rejected(tmp_path):
    ih = _load_script("issue_hunter")
    sf = _load_script("shop_floor")

    assert ih.check_noop_zero_delta_patch({"op": "offset_coplanar_face", "args": {"delta": 0.0}})["code"] == "NOOP_ZERO_DELTA_PATCH"
    assert ih.check_noop_zero_delta_patch({"op": "clamp_uv_origin", "uv_old": [1, 2], "uv_new": [1, 2]})["code"] == "NOOP_ZERO_DELTA_PATCH"
    assert ih.check_noop_zero_delta_patch({"op": "clamp_cube_origin", "origin_old": [0, 0, 0], "origin_new": [0, 0, 0]})["code"] == "NOOP_ZERO_DELTA_PATCH"
    assert ih.check_noop_zero_delta_patch({"op": "offset_coplanar_face", "args": {"delta": 0.002}}) is None

    geo = tmp_path / "m.geo.json"
    geo.write_text('{"format_version":"1.12.0","minecraft:geometry":[{"bones":[{"name":"b","cubes":[{"origin":[0,0,0],"size":[4,4,4],"uv":[0,0]}]}]}]}', encoding="utf-8")
    assert sf.apply_computed_valid_patch(tmp_path, "m.geo.json", {"op": "offset_coplanar_face", "args": {"bone": "b", "cube_index": 0, "axis": "y", "delta": 0.0}}) is False


def test_spec_a_battery_f_gates(tmp_path):
    ih = _load_script("issue_hunter")
    bp = tmp_path / "pack_BP"
    rp = tmp_path / "pack_RP"
    for d in (bp / "scripts", bp / "entities", rp / "animations", rp / "attachables", rp / "animation_controllers"):
        d.mkdir(parents=True, exist_ok=True)

    # 1. DEPRECATED_SCRIPT_API_1X + UNSAFE_BEFORE_EVENT_MUTATION
    (bp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "t", "uuid": "00000000-0000-4000-8000-000000000001", "version": [1, 0, 0], "min_engine_version": [1, 21, 90]},
        "modules": [{"type": "script", "entry": "scripts/main.js", "uuid": "11111111-0000-4000-8000-000000000001", "version": [1, 0, 0]}],
        "dependencies": [{"module_name": "@minecraft/server", "version": "1.13.0"}],
    }), encoding="utf-8")
    (bp / "scripts" / "main.js").write_text(
        'import { world } from "@minecraft/server";\n'
        'world.beforeEvents.worldInitialize.subscribe(() => {});\n'
        'world.beforeEvents.playerBreakBlock.subscribe((ev) => { ev.block.setType("minecraft:air"); });\n',
        encoding="utf-8",
    )

    # 2. PLAYER_ENTITY_CONFLICT + MISSING_PROPERTY_CLIENT_SYNC
    (bp / "entities" / "player.json").write_text(json.dumps({
        "format_version": "1.21.0",
        "minecraft:entity": {"description": {"identifier": "minecraft:player", "properties": {"ns:mode": {"type": "int", "client_sync": False}}}},
    }), encoding="utf-8")

    # 3. ATTACHABLE_EYE_CLIP + rotation animation for MISSING_SHORTEST_PATH_BLEND
    (rp / "animations" / "sword.animation.json").write_text(json.dumps({
        "format_version": "1.8.0",
        "animations": {
            "animation.sword.first_person": {
                "bones": {"rightItem": {"position": [0.0, 0.0, -1.0], "rotation": [0.0, 45.0, 0.0]}}
            }
        },
    }), encoding="utf-8")
    (rp / "attachables" / "sword.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "minecraft:attachable": {"description": {"identifier": "ns:sword", "animations": {"first_person": "animation.sword.first_person"}}},
    }), encoding="utf-8")

    # 4. MISSING_SHORTEST_PATH_BLEND + MISSING_PROPERTY_CLIENT_SYNC
    (rp / "animation_controllers" / "sword.ac.json").write_text(json.dumps({
        "format_version": "1.10.0",
        "animation_controllers": {
            "controller.animation.sword": {
                "states": {
                    "default": {
                        "animations": ["animation.sword.first_person"],
                        "transitions": [{"idle": "q.property('ns:mode') == 1"}],
                    }
                }
            }
        },
    }), encoding="utf-8")

    codes = {f["code"] for f in ih.run_battery_f(tmp_path, emit=False)}
    for expected in (
        "DEPRECATED_SCRIPT_API_1X",
        "UNSAFE_BEFORE_EVENT_MUTATION",
        "PLAYER_ENTITY_CONFLICT",
        "MISSING_PROPERTY_CLIENT_SYNC",
        "ATTACHABLE_EYE_CLIP",
        "MISSING_SHORTEST_PATH_BLEND",
    ):
        assert expected in codes, f"missing {expected} in {codes}"


def test_compat_matrix_detects_player_entity_conflict(tmp_path):
    cm = _load_script("compat_matrix")
    bdir = tmp_path / "bundles"
    for name in ("p1", "p2"):
        sub = bdir / name
        sub.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(sub / f"{name}.mcaddon", "w") as zf:
            zf.writestr("BP/entities/player.json", json.dumps({"minecraft:entity": {"description": {"identifier": "minecraft:player"}}}))
    res = cm.build_compat_matrix(bundles_dir=bdir, out_matrix_path=tmp_path / "COMPATIBILITY_MATRIX.json")
    assert res["all_compatible"] is False
    assert res["global_collisions"]["player_entity_conflict"]
