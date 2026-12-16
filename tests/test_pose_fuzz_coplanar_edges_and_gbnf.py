"""Tests for coplanar edge cases (Flush/Shimmer/Centerline/Abutting), session_gbnf fallback, and POSE_FUZZ_FAIL."""
from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from bedrock_forge_2 import geometry

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}_edge", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _two_cube_model(c1: dict, c2: dict) -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.coplanar_edge_test",
                    "texture_width": 64,
                    "texture_height": 64,
                },
                "bones": [{"name": "body", "pivot": [0, 0, 0], "cubes": [c1, c2]}],
            }
        ],
    }


def _two_bone_model(c1: dict, c2: dict, b1: str = "bone_a", b2: str = "bone_b") -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.coplanar_edge_test",
                    "texture_width": 64,
                    "texture_height": 64,
                },
                "bones": [
                    {"name": b1, "pivot": [0, 0, 0], "cubes": [c1]},
                    {"name": b2, "pivot": [0, 0, 0], "cubes": [c2]},
                ],
            }
        ],
    }


def test_coplanar_edge_cases_flush_shimmer_centerline_abutting(tmp_path):
    sf = _load_script("shop_floor")

    # 1. Flush (delta=0.0) on separate bones with overlapping 2D footprint -> COPLANAR_Z_FIGHT + Rung 0 fix
    flush = _two_bone_model(
        {"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]},
        {"origin": [-2, 8, -2], "size": [4, 4, 4], "uv": [0, 20]},
    )
    hit_f = geometry.inspect_coplanar_z_fight(flush, scales=(1.0,), include_flush=True)
    assert hit_f is not None and hit_f["code"] == "COPLANAR_Z_FIGHT"
    assert hit_f["measured"]["plane_distance"] == 0.0
    p_flush = tmp_path / "flush.geo.json"
    p_flush.write_text(json.dumps(flush), encoding="utf-8")
    assert sf.apply_computed_valid_patch(tmp_path, "flush.geo.json", hit_f["computed_valid_patch"]) is True
    assert geometry.inspect_coplanar_z_fight(json.loads(p_flush.read_text(encoding="utf-8")), scales=(1.0,), include_flush=True) is None

    # 2. Shimmer (delta=0.0002): overlapping planes within < 0.001 + Rung 0 fix
    shimmer = _two_cube_model(
        {"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]},
        {"origin": [-2, 0.0002, -2], "size": [4, 4, 4], "uv": [0, 20]},
    )
    hit_s = geometry.inspect_coplanar_z_fight(shimmer, scales=(1.0,))
    assert hit_s is not None and hit_s["code"] == "COPLANAR_Z_FIGHT"
    assert hit_s["measured"]["plane_distance"] == 0.0002
    p_shim = tmp_path / "shimmer.geo.json"
    p_shim.write_text(json.dumps(shimmer), encoding="utf-8")
    assert sf.apply_computed_valid_patch(tmp_path, "shimmer.geo.json", hit_s["computed_valid_patch"]) is True
    assert geometry.inspect_coplanar_z_fight(json.loads(p_shim.read_text(encoding="utf-8")), scales=(1.0,)) is None

    # 3. Centerline (x=0.0): mirrored cubes on separate bones meeting at x=0.0 + Rung 0 fix
    centerline = _two_bone_model(
        {"origin": [-4, 0, -4], "size": [4, 8, 8], "uv": [0, 0]},
        {"origin": [0, 0, -4], "size": [4, 8, 8], "uv": [0, 20]},
        b1="left_arm",
        b2="right_arm",
    )
    hit_c = geometry.inspect_coplanar_z_fight(centerline, scales=(1.0,), include_flush=True)
    assert hit_c is not None and hit_c["code"] == "COPLANAR_Z_FIGHT"
    assert hit_c["measured"]["axis"] == "x" and hit_c["measured"]["plane_distance"] == 0.0
    p_ctr = tmp_path / "centerline.geo.json"
    p_ctr.write_text(json.dumps(centerline), encoding="utf-8")
    assert sf.apply_computed_valid_patch(tmp_path, "centerline.geo.json", hit_c["computed_valid_patch"]) is True
    assert geometry.inspect_coplanar_z_fight(json.loads(p_ctr.read_text(encoding="utf-8")), scales=(1.0,), include_flush=True) is None

    # 4. Non-overlapping abutting cubes (0 face-footprint overlap) -> passes cleanly
    abutting = _two_bone_model(
        {"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]},
        {"origin": [4, 0.0002, 4], "size": [4, 4, 4], "uv": [0, 20]},
    )
    assert geometry.inspect_coplanar_z_fight(abutting, include_flush=True) is None


def test_shop_floor_session_gbnf_integration_and_fallback(tmp_path):
    sf = _load_script("shop_floor")
    geo = tmp_path / "rig.geo.json"
    geo.write_text(
        json.dumps(
            _two_cube_model(
                {"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]},
                {"origin": [-2, 8, -2], "size": [4, 4, 4], "uv": [0, 20]},
            )
        ),
        encoding="utf-8",
    )
    ticket = {
        "schema": "mule.shop_ticket/v1",
        "fault": {"layer": "L3_VISUAL", "gate": "BATTERY_A", "code": "POSE_FUZZ_FAIL", "message": "pose fail"},
        "locus": {"target_file": str(geo), "entity_or_bone": "body"},
        "remediation": {},
    }

    # Live /api/constrain/session_gbnf server
    captured = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", "0"))
            captured["req"] = json.loads(self.rfile.read(ln).decode("utf-8"))
            body = json.dumps({"grammar": 'root ::= "{\\"op\\":\\"clamp_rotation_limit\\"}"'}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        g_live = sf.fetch_session_gbnf(ticket, rag2_url=f"http://127.0.0.1:{srv.server_address[1]}")
        assert "clamp_rotation_limit" in g_live
        assert captured["req"]["geo_json_path"] == str(geo)
        assert "bus_db_path" in captured["req"]
        assert captured["req"]["session_grammar_context"]["bone_names"] == ["body"]
    finally:
        srv.shutdown()
        srv.server_close()

    # Fallback when RAG 2 is offline
    g_fallback = sf.fetch_session_gbnf(ticket, rag2_url="http://127.0.0.1:19999", timeout=0.2)
    assert isinstance(g_fallback, str) and len(g_fallback) > 0


def test_pose_fuzz_fail_shop_ticket_bounds_and_clamp(tmp_path):
    ih = _load_script("issue_hunter")
    sf = _load_script("shop_floor")
    ent_dir = tmp_path / "RP" / "models" / "entity"
    ent_dir.mkdir(parents=True, exist_ok=True)
    geo_path = ent_dir / "long_arm.geo.json"
    # Rest pose fits <= 768 px (x: 760, y: 700), but swinging the 700 px arm 90 deg about z throws it to x = -700 (> 768 total).
    model = {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {"identifier": "geometry.long_arm", "texture_width": 64, "texture_height": 64},
                "bones": [
                    {
                        "name": "root",
                        "pivot": [0, 0, 0],
                        "cubes": [{"origin": [-380, 0, -4], "size": [760, 8, 8], "uv": [0, 0]}],
                    },
                    {
                        "name": "arm",
                        "parent": "root",
                        "pivot": [0, 0, 0],
                        "cubes": [{"origin": [-2, 0, -2], "size": [4, 700, 4], "uv": [0, 20]}],
                    },
                ],
            }
        ],
    }
    geo_path.write_text(json.dumps(model), encoding="utf-8")

    hits = [f for f in ih.run_battery_a(tmp_path, emit=False) if f["code"] == "POSE_FUZZ_FAIL"]
    assert hits, "expected POSE_FUZZ_FAIL on extreme pose sweep"
    arm_hits = [f for f in hits if f["measured"]["bone"] == "arm"]
    assert arm_hits, "expected POSE_FUZZ_FAIL for bone arm"
    h = arm_hits[0]
    assert h["measured"]["bone"] == "arm"
    assert "angle_deg" in h["measured"]
    assert "posed_bounds" in h["measured"]
    assert "aabb_penetration_vol" in h["measured"]
    assert "rotation_range_deg" in h["expected_bound"]
    patch = h["computed_valid_patch"]
    assert patch["op"] == "clamp_rotation_limit"
    assert patch["args"]["bone"] == "arm"

    # Apply Rung-0 clamp_rotation_limit patch cleanly
    assert sf.apply_computed_valid_patch(tmp_path, "RP/models/entity/long_arm.geo.json", patch) is True
    updated = json.loads(geo_path.read_text(encoding="utf-8"))
    arm = [b for b in updated["minecraft:geometry"][0]["bones"] if b["name"] == "arm"][0]
    assert arm["rotation"] == [0.0, 0.0, 0.0]
