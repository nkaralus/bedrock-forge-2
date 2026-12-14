"""Tests for structured VIEWPORT_BOUNDS_CLIP ShopTicket.locus & remediation telemetry."""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
from pathlib import Path

from bedrock_forge_2 import geometry, server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_issue_hunter():
    p = REPO_ROOT / "scripts" / "issue_hunter.py"
    spec = importlib.util.spec_from_file_location("_test_ih_vp", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _uv_overflow_model() -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.uv_clip_test",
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
                        "cubes": [
                            {"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [50, 56]},
                        ],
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
                    "identifier": "geometry.box_clip_test",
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
                        "cubes": [
                            {"origin": [10, 0, -4], "size": [12, 8, 8], "uv": [0, 0]},
                        ],
                    }
                ],
            }
        ],
    }


def test_subtype_a_uv_canvas_overflow_structured_ticket(tmp_path):
    old_home, old_proj = os.environ.get("FORGE2_HOME"), os.environ.get("FORGE2_PROJECTS")
    os.environ["FORGE2_HOME"] = str(tmp_path)
    os.environ["FORGE2_PROJECTS"] = str(tmp_path / "projects")
    try:
        server.project_init("vp_uv")
        proj = tmp_path / "projects" / "vp_uv"
        mpath = proj / "src" / "models" / "uv_clip.geo.json"
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(_uv_overflow_model()), encoding="utf-8")

        res = json.loads(server.model_validate("vp_uv", "src/models/uv_clip.geo.json", "block"))
        assert res["ok"] is False
        tkt = res["shop_ticket"]
        assert tkt["fault"]["code"] == "VIEWPORT_BOUNDS_CLIP"
        assert tkt["locus"]["entity_or_bone"] == "body"
        assert tkt["locus"]["measured"] == {
            "subtype": "UV_CANVAS_OVERFLOW",
            "u": 50,
            "v": 56,
            "du": 32,
            "dv": 16,
            "overflow_u": 18,
            "overflow_v": 8,
        }
        assert tkt["locus"]["expected_bound"] == {
            "max_u": 64,
            "max_v": 64,
            "texture_width": 64,
            "texture_height": 64,
        }
        patch = tkt["remediation"]["computed_valid_patch"]
        assert patch["op"] == "clamp_uv_origin"
        assert patch["u_new"] == 32
        assert patch["v_new"] == 48

        # Also verify issue_hunter Battery A emits Subtype A
        rp_geo = proj / "RP" / "models" / "entity" / "uv_clip.geo.json"
        rp_geo.parent.mkdir(parents=True, exist_ok=True)
        rp_geo.write_text(json.dumps(_uv_overflow_model()), encoding="utf-8")
        ih = _load_issue_hunter()
        findings = ih.run_battery_a(proj, emit=False)
        vp_hits = [f for f in findings if f["code"] == "VIEWPORT_BOUNDS_CLIP"]
        assert vp_hits and vp_hits[0]["measured"]["subtype"] == "UV_CANVAS_OVERFLOW"
    finally:
        if old_home is None:
            os.environ.pop("FORGE2_HOME", None)
        else:
            os.environ["FORGE2_HOME"] = old_home
        if old_proj is None:
            os.environ.pop("FORGE2_PROJECTS", None)
        else:
            os.environ["FORGE2_PROJECTS"] = old_proj


def test_subtype_b_render_box_scale_clip_structured_ticket(tmp_path):
    old_home, old_proj = os.environ.get("FORGE2_HOME"), os.environ.get("FORGE2_PROJECTS")
    os.environ["FORGE2_HOME"] = str(tmp_path)
    os.environ["FORGE2_PROJECTS"] = str(tmp_path / "projects")
    try:
        server.project_init("vp_box")
        proj = tmp_path / "projects" / "vp_box"
        mpath = proj / "src" / "models" / "box_clip.geo.json"
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(_render_box_clip_model()), encoding="utf-8")

        # model_validate succeeds on cube bounds (22 <= 30) so render_rig_views can run,
        # then visual_gate_check fails and emits VIEWPORT_BOUNDS_CLIP Subtype B
        server.render_rig_views("vp_box", "src/models/box_clip.geo.json", "block")
        try:
            server.visual_gate_check("vp_box", "src/models/box_clip.geo.json", kind="block")
            assert False, "expected visual_gate_check to fail"
        except Exception as exc:
            msg = str(exc)
            assert "shop_ticket=" in msg
            tkt = json.loads(msg.split("shop_ticket=", 1)[1])
            assert tkt["fault"]["code"] == "VIEWPORT_BOUNDS_CLIP"
            assert tkt["locus"]["entity_or_bone"] == "wing"
            assert tkt["locus"]["measured"]["subtype"] == "RENDER_BOX_SCALE_CLIP"
            assert tkt["locus"]["measured"]["overflow_x"] == 6.0
            assert tkt["locus"]["expected_bound"] == {
                "visible_bounds_width": 2.0,
                "visible_bounds_height": 2.0,
                "scale": 1.0,
            }
            patch = tkt["remediation"]["computed_valid_patch"]
            assert patch["op"] == "clamp_cube_origin"
            assert patch["origin_new"] == [3.95, 0.0, -4.0]

        # Also verify geometry.inspect_viewport_bounds_clip at scale=2.0
        vp2 = geometry.inspect_viewport_bounds_clip(_render_box_clip_model(), scale=2.0)
        assert vp2 is not None and vp2["expected_bound"]["scale"] == 2.0
    finally:
        if old_home is None:
            os.environ.pop("FORGE2_HOME", None)
        else:
            os.environ["FORGE2_HOME"] = old_home
        if old_proj is None:
            os.environ.pop("FORGE2_PROJECTS", None)
        else:
            os.environ["FORGE2_PROJECTS"] = old_proj
