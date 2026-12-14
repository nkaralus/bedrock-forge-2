"""Tests for canonical [SoM #ID -> Bone Name] legend & Rung 0 VIEWPORT_BOUNDS_CLIP fast-path."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

from PIL import Image

from bedrock_forge_2 import server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_shop_floor():
    p = REPO_ROOT / "scripts" / "shop_floor.py"
    spec = importlib.util.spec_from_file_location("_test_sf_som", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _multi_bone_valid_model() -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.som_legend_test",
                    "texture_width": 64,
                    "texture_height": 64,
                    "visible_bounds_width": 4,
                    "visible_bounds_height": 4,
                    "visible_bounds_offset": [0, 1, 0],
                },
                "bones": [
                    {
                        "name": "base_hull",
                        "pivot": [0, 0, 0],
                        "cubes": [{"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]}],
                    },
                    {
                        "name": "upper_turret",
                        "parent": "base_hull",
                        "pivot": [0, 8, 0],
                        "cubes": [{"origin": [-2, 8, -2], "size": [4, 4, 4], "uv": [0, 20]}],
                    },
                ],
            }
        ],
    }


def _uv_overflow_model() -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.rung0_uv_test",
                    "texture_width": 64,
                    "texture_height": 64,
                    "visible_bounds_width": 4,
                    "visible_bounds_height": 4,
                    "visible_bounds_offset": [0, 1, 0],
                },
                "bones": [
                    {
                        "name": "body",
                        "pivot": [0, 0, 0],
                        "cubes": [{"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [50, 56]}],
                    }
                ],
            }
        ],
    }


def _render_box_clip_model() -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.rung0_box_test",
                    "texture_width": 64,
                    "texture_height": 64,
                    "visible_bounds_width": 2,
                    "visible_bounds_height": 2,
                    "visible_bounds_offset": [0, 1, 0],
                },
                "bones": [
                    {
                        "name": "wing",
                        "pivot": [0, 0, 0],
                        "cubes": [{"origin": [10, 0, -4], "size": [12, 8, 8], "uv": [0, 0]}],
                    }
                ],
            }
        ],
    }


def test_render_rig_views_and_inspector_emit_som_legend_and_zoom(tmp_path):
    old_home, old_proj = os.environ.get("FORGE2_HOME"), os.environ.get("FORGE2_PROJECTS")
    os.environ["FORGE2_HOME"] = str(tmp_path)
    os.environ["FORGE2_PROJECTS"] = str(tmp_path / "projects")
    try:
        server.project_init("som_proj")
        proj = tmp_path / "projects" / "som_proj"
        mpath = proj / "src" / "models" / "som_test.geo.json"
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(_multi_bone_valid_model()), encoding="utf-8")

        ren = json.loads(server.render_rig_views("som_proj", "src/models/som_test.geo.json", "block"))
        assert ren["som_legend"] == {"1": "base_hull", "2": "upper_turret"}
        assert "[SoM #ID -> Bone Name]" in ren["som_legend_block"]
        assert "#1 -> base_hull" in ren["som_legend_block"]
        assert "#2 -> upper_turret" in ren["som_legend_block"]

        sf = _load_shop_floor()
        sheet_abs = proj / ren["sheet"]
        payload = sf.build_inspector_payload(
            {"locus": {"entity_or_bone": "upper_turret", "som_image": str(sheet_abs), "som_legend": ren["som_legend"]}}
        )
        assert payload["som_legend"] == {"1": "base_hull", "2": "upper_turret"}
        assert "[SoM #ID -> Bone Name]" in payload["instruction"]
        assert '"defect_code": "CLEAN"' in payload["instruction"]
        assert '"entity_or_bone": "none"' in payload["instruction"]
        assert "fault" not in payload
        assert Path(payload["zoom_image"]).is_file()
        with Image.open(payload["zoom_image"]) as zim:
            assert zim.size == (320, 320)
    finally:
        if old_home is None:
            os.environ.pop("FORGE2_HOME", None)
        else:
            os.environ["FORGE2_HOME"] = old_home
        if old_proj is None:
            os.environ.pop("FORGE2_PROJECTS", None)
        else:
            os.environ["FORGE2_PROJECTS"] = old_proj


def test_rung0_fast_path_resolves_viewport_bounds_clip_subtypes(tmp_path):
    old_home, old_proj = os.environ.get("FORGE2_HOME"), os.environ.get("FORGE2_PROJECTS")
    os.environ["FORGE2_HOME"] = str(tmp_path)
    os.environ["FORGE2_PROJECTS"] = str(tmp_path / "projects")
    sf = _load_shop_floor()
    try:
        # Subtype A: UV Canvas Overflow
        server.project_init("rung0_uv")
        proj_a = tmp_path / "projects" / "rung0_uv"
        rel_a = "src/models/uv_clip.geo.json"
        (proj_a / rel_a).parent.mkdir(parents=True, exist_ok=True)
        (proj_a / rel_a).write_text(json.dumps(_uv_overflow_model()), encoding="utf-8")

        val_a = json.loads(server.model_validate("rung0_uv", rel_a, "block"))
        tkt_a = val_a["shop_ticket"]
        assert tkt_a["fault"]["code"] == "VIEWPORT_BOUNDS_CLIP"
        res_a = sf.resolve_viewport_clip_rung0("rung0_uv", rel_a, tkt_a, kind="block")
        assert res_a["ok"] is True
        assert res_a["rung"] == 0 and res_a["llm_calls"] == 0
        assert res_a["visual_gate"]["passed"] is True

        # Subtype B: Render-Box / Scale Clip
        server.project_init("rung0_box")
        proj_b = tmp_path / "projects" / "rung0_box"
        rel_b = "src/models/box_clip.geo.json"
        (proj_b / rel_b).parent.mkdir(parents=True, exist_ok=True)
        (proj_b / rel_b).write_text(json.dumps(_render_box_clip_model()), encoding="utf-8")

        server.render_rig_views("rung0_box", rel_b, "block")
        tkt_b = None
        try:
            server.visual_gate_check("rung0_box", rel_b, kind="block")
        except Exception as exc:
            tkt_b = json.loads(str(exc).split("shop_ticket=", 1)[1])
        assert tkt_b is not None and tkt_b["fault"]["code"] == "VIEWPORT_BOUNDS_CLIP"

        res_b = sf.resolve_viewport_clip_rung0("rung0_box", rel_b, tkt_b, kind="block")
        assert res_b["ok"] is True
        assert res_b["rung"] == 0 and res_b["llm_calls"] == 0
        assert res_b["visual_gate"]["passed"] is True
    finally:
        if old_home is None:
            os.environ.pop("FORGE2_HOME", None)
        else:
            os.environ["FORGE2_HOME"] = old_home
        if old_proj is None:
            os.environ.pop("FORGE2_PROJECTS", None)
        else:
            os.environ["FORGE2_PROJECTS"] = old_proj
