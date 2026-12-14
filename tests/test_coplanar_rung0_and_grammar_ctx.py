"""Tests for COPLANAR_Z_FIGHT Rung 0 fast-path & build_session_grammar_context."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

from bedrock_forge_2 import geometry, server, wal_bridge

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}_coplanar", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _coplanar_z_fight_model() -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.coplanar_test",
                    "texture_width": 64,
                    "texture_height": 64,
                    "visible_bounds_width": 4,
                    "visible_bounds_height": 4,
                    "visible_bounds_offset": [0, 1, 0],
                },
                "bones": [
                    {
                        "name": "hull",
                        "pivot": [0, 0, 0],
                        "cubes": [
                            {"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]},
                            {"origin": [-2, 0.0005, -2], "size": [4, 4, 4], "uv": [0, 20]},
                        ],
                    }
                ],
            }
        ],
    }


def test_coplanar_z_fight_telemetry_and_rung0_fast_path(tmp_path):
    old_home, old_proj = os.environ.get("FORGE2_HOME"), os.environ.get("FORGE2_PROJECTS")
    os.environ["FORGE2_HOME"] = str(tmp_path)
    os.environ["FORGE2_PROJECTS"] = str(tmp_path / "projects")
    sf = _load_script("shop_floor")
    ih = _load_script("issue_hunter")
    try:
        server.project_init("zf_proj")
        proj = tmp_path / "projects" / "zf_proj"
        rel = "src/models/zf.geo.json"
        mpath = proj / rel
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(_coplanar_z_fight_model()), encoding="utf-8")

        server.render_rig_views("zf_proj", rel, "block")
        tkt = None
        try:
            server.visual_gate_check("zf_proj", rel, kind="block")
        except Exception as exc:
            tkt = json.loads(str(exc).split("shop_ticket=", 1)[1])
        assert tkt is not None
        assert tkt["fault"]["code"] == "COPLANAR_Z_FIGHT"
        assert tkt["locus"]["measured"] == {
            "cube_a": "hull[0]",
            "cube_b": "hull[1]",
            "axis": "y",
            "plane_distance": 0.0005,
        }
        assert tkt["locus"]["expected_bound"] == {"min_plane_separation": 0.002}
        patch = tkt["remediation"]["computed_valid_patch"]
        assert patch == {
            "op": "offset_coplanar_face",
            "args": {"bone": "hull", "cube_index": 1, "axis": "y", "delta": 0.002},
        }

        # issue_hunter Battery A also emits COPLANAR_Z_FIGHT with computed_valid_patch
        rp_geo = proj / "RP" / "models" / "entity" / "zf.geo.json"
        rp_geo.parent.mkdir(parents=True, exist_ok=True)
        rp_geo.write_text(json.dumps(_coplanar_z_fight_model()), encoding="utf-8")
        hits = [f for f in ih.run_battery_a(proj, emit=False) if f["code"] == "COPLANAR_Z_FIGHT"]
        assert hits and hits[0]["computed_valid_patch"]["op"] == "offset_coplanar_face"

        # Rung 0 resolves in 0 LLM calls and passes model_validate + visual_gate_check across 0.5x/1.0x/2.0x
        res = sf.resolve_coplanar_z_fight_rung0("zf_proj", rel, tkt, kind="block")
        assert res["ok"] is True
        assert res["rung"] == 0 and res["llm_calls"] == 0
        assert res["visual_gate"]["passed"] is True
        fixed_model = json.loads(mpath.read_text(encoding="utf-8"))
        assert geometry.inspect_coplanar_z_fight(fixed_model, scales=(0.5, 1.0, 2.0)) is None
    finally:
        if old_home is None:
            os.environ.pop("FORGE2_HOME", None)
        else:
            os.environ["FORGE2_HOME"] = old_home
        if old_proj is None:
            os.environ.pop("FORGE2_PROJECTS", None)
        else:
            os.environ["FORGE2_PROJECTS"] = old_proj


def test_build_session_grammar_context_and_forge_status(tmp_path):
    old_home, old_proj = os.environ.get("FORGE2_HOME"), os.environ.get("FORGE2_PROJECTS")
    os.environ["FORGE2_HOME"] = str(tmp_path)
    os.environ["FORGE2_PROJECTS"] = str(tmp_path / "projects")
    try:
        server.project_init("gram_proj")
        proj = tmp_path / "projects" / "gram_proj"
        mpath = proj / "src" / "models" / "gram.geo.json"
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(_coplanar_z_fight_model()), encoding="utf-8")

        ctx = wal_bridge.build_session_grammar_context(mpath, bus_db_path=proj / ".forge_bus.sqlite")
        assert ctx["bone_names"] == ["hull"]
        assert ctx["cube_identifiers"] == ["hull[0]", "hull[1]"]
        assert ctx["texture_width"] == 64 and ctx["texture_height"] == 64
        assert ctx["visible_bounds_width"] == 4.0 and ctx["visible_bounds_height"] == 4.0
        assert isinstance(ctx["available_subnetbus_ips"], list) and len(ctx["available_subnetbus_ips"]) >= 1

        st = json.loads(server.forge_status())
        assert "gram_proj" in st.get("session_grammar_contexts", {})
        assert st["session_grammar_contexts"]["gram_proj"]["bone_names"] == ["hull"]
    finally:
        if old_home is None:
            os.environ.pop("FORGE2_HOME", None)
        else:
            os.environ["FORGE2_HOME"] = old_home
        if old_proj is None:
            os.environ.pop("FORGE2_PROJECTS", None)
        else:
            os.environ["FORGE2_PROJECTS"] = old_proj
