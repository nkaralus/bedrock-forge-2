"""Unit tests for deterministic pbr_painter.py: all material presets, box-UV & per-face-UV, MERS, texture_set, and surface laws."""
import json
from pathlib import Path

from PIL import Image

from bedrock_forge_2 import pbr_painter


def test_pbr_painter_all_materials_box_and_per_face_uv(tmp_path):
    # Box-UV geometry covering all 9 materials
    bones = [
        {"name": "body", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [10, 10, 10], "uv": [0, 0]}]},
        {"name": "belly", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [8, 4, 8], "uv": [40, 0]}]},
        {"name": "ruff", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [8, 6, 6], "uv": [0, 24]}]},
        {"name": "horn_l", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 6, 4], "uv": [32, 24]}]},
        {"name": "wing_membrane", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [12, 2, 8], "uv": [0, 40]}]},
        {"name": "eye_l", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [2, 2, 2], "uv": [48, 24]}]},
        {"name": "soul_core", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [48, 32]}]},
    ]
    geo = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.test_all", "texture_width": 128, "texture_height": 128}, "bones": bones}],
    }
    geo_path = tmp_path / "test_all.geo.json"
    geo_path.write_text(json.dumps(geo), encoding="utf-8")

    rep = pbr_painter.paint_entity_pbr(
        geo_path, tmp_path / "out", "test_all",
        bone_materials={"body": "abyssal_sculk"},
        preset="dire_wolf",
    )
    assert rep["surface"]["ok"] is True
    assert rep["surface"]["distinct_colors"] >= 30
    assert rep["surface"]["max_single_color_pct"] <= 10.0

    tset = json.loads((tmp_path / "out" / "test_all.texture_set.json").read_text())
    assert tset["format_version"] == "1.21.30"
    assert tset["minecraft:texture_set"]["color"] == "test_all"
    assert tset["minecraft:texture_set"]["metalness_emissive_roughness_subsurface"] == "test_all_mers"

    mers = Image.open(tmp_path / "out" / "test_all_mers.png")
    assert mers.mode == "RGBA" and mers.size == (128, 128)
    # Emissive eye at (48, 24) has G == 255
    assert mers.getpixel((49, 25))[1] == 255

    # Per-face UV geometry
    pf_geo = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{"description": {"identifier": "geometry.pf", "texture_width": 64, "texture_height": 64}, "bones": [
            {"name": "torso", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [6, 6, 6], "uv": {
                "north": {"uv": [0, 0], "uv_size": [12, 12]},
                "south": {"uv": [16, 0], "uv_size": [12, 12]},
            }}]}
        ]}],
    }
    pf_path = tmp_path / "pf.geo.json"
    pf_path.write_text(json.dumps(pf_geo), encoding="utf-8")
    pf_rep = pbr_painter.paint_entity_pbr(pf_path, tmp_path / "out_pf", "pf", preset="dire_wolf")
    assert pf_rep["faces_painted"] == 2 and pf_rep["surface"]["ok"] is True
