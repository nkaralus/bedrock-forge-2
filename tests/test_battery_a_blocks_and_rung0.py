"""Tests for Battery A scanning models/blocks/*.geo.json with include_flush=True and Rung 0 resolution."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from bedrock_forge_2 import geometry

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}_blocks", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_battery_a_scans_blocks_with_include_flush_and_resolves_rung0(tmp_path):
    ih = _load_script("issue_hunter")
    sf = _load_script("shop_floor")

    bdir = tmp_path / "RP" / "models" / "blocks"
    bdir.mkdir(parents=True, exist_ok=True)
    geo_path = bdir / "leaf_pile_test.geo.json"
    model = {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {"identifier": "geometry.leaf_pile_test", "texture_width": 16, "texture_height": 16},
                "bones": [
                    {"name": "layer_a", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [16, 1, 16], "uv": [0, 0]}]},
                    {"name": "layer_b", "pivot": [0, 0, 0], "cubes": [{"origin": [2, 1.0, 2], "size": [12, 1, 12], "uv": [0, 0]}]},
                ],
            }
        ],
    }
    geo_path.write_text(json.dumps(model), encoding="utf-8")

    hits = [f for f in ih.run_battery_a(tmp_path, emit=False) if f["code"] == "COPLANAR_Z_FIGHT"]
    assert hits, "expected Battery A to scan models/blocks/*.geo.json with include_flush=True"
    assert hits[0]["computed_valid_patch"]["op"] == "offset_coplanar_face"

    out_path = tmp_path / "patches" / "leaf_pile_test.geo.json"
    res = sf.resolve_coplanar_model_rung0(geo_path, out_path, kind="block", include_flush=True)
    assert res["ok"] is True and res["llm_calls"] == 0 and res["remaining_hits"] == 0

    # Replace block geo with Rung-0 patched output and confirm Battery A is clean
    geo_path.write_text(out_path.read_text(encoding="utf-8"), encoding="utf-8")
    post_hits = [f for f in ih.run_battery_a(tmp_path, emit=False) if f["code"] == "COPLANAR_Z_FIGHT"]
    assert post_hits == []
    assert geometry.inspect_coplanar_z_fight(json.loads(geo_path.read_text(encoding="utf-8")), scales=(0.5, 1.0, 2.0), include_flush=True) is None
