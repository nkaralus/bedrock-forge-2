"""Tests for compile_geo skeleton/pivot/cube/joint_limits normalization."""
from __future__ import annotations

import json
import math

import pytest

from bedrock_forge_2 import mesh_compiler as M, server


def test_normalize_compiled_skeleton_fixes_pivots_zero_cubes_and_joint_limits():
    doc = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.norm", "texture_width": 32, "texture_height": 32},
            "bones": [
                {
                    "name": "body",
                    "pivot": [math.nan, 0, 0],
                    "cubes": [{"origin": [-4, 0, -4], "size": [8, 0.0, 8], "uv": [1, 1]}],
                },
                {
                    "name": "head",
                    "parent": "body",
                    "pivot": [0, 0.005, 0],
                    "joint_limits": {"role": "hinge", "axes": ["x"], "min": [-45, 0, 0], "max": [45, 0, 0]},
                    "cubes": [{"origin": [-2, 0.005, -2], "size": [4, 4, 4], "uv": [1, 17]}],
                },
            ],
        }],
    }
    res = M.normalize_compiled_skeleton(doc, kind="entity")
    assert res["pivots_fixed"] == 1
    assert res["cubes_clamped"] == 1
    assert res["limits_normalized"] == 1
    body = doc["minecraft:geometry"][0]["bones"][0]
    assert all(math.isfinite(v) for v in body["pivot"])
    assert body["cubes"][0]["size"][1] == M.MIN_CUBE_DIM
    head = doc["minecraft:geometry"][0]["bones"][1]
    assert head["joint_limits"]["source"] == "compiled"


def test_normalize_compiled_skeleton_rejects_missing_parent_and_cycles():
    doc_missing = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.bad", "texture_width": 32, "texture_height": 32},
            "bones": [{"name": "orphan", "parent": "ghost", "pivot": [0, 0, 0], "cubes": []}],
        }],
    }
    with pytest.raises(M.MeshError, match="DETACHED_HIERARCHY"):
        M.normalize_compiled_skeleton(doc_missing)

    doc_cycle = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.cyc", "texture_width": 32, "texture_height": 32},
            "bones": [
                {"name": "a", "parent": "b", "pivot": [0, 0, 0], "cubes": []},
                {"name": "b", "parent": "a", "pivot": [0, 0, 0], "cubes": []},
            ],
        }],
    }
    with pytest.raises(M.MeshError, match="DETACHED_HIERARCHY"):
        M.normalize_compiled_skeleton(doc_cycle)


def test_compile_geo_returns_normalization_and_clamp_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("norm_demo")
    server.studio_build("create_rig", {
        "name": "bot",
        "template": "biped",
        "overwrite": True,
    }, "norm_demo")
    res = json.loads(server.studio_build("compile_geo", {"rig": "bot", "kind": "entity"}, "norm_demo"))
    assert res["skeleton_normalized"]["bones"] >= 6
    assert "coplanar_nudges" in res
    assert "render_box_clamped" in res
