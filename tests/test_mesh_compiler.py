"""Phase 2 parametric mesh ops: mesh_mirror, mesh_extrude_taper, mesh_bevel_chamfer, mesh_auto_uv (pure CPU)."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

from bedrock_forge_2 import geometry, mesh_compiler as M, server, spatial

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import issue_hunter  # noqa: E402


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def hull():
    doc, _ = M.run("mesh_bevel_chamfer", None, {"model": "w", "bone": "body", "width": 12, "height": 8, "depth": 20, "chamfer_size": 2,
                                                 "chamfer_steps": 2, "edges": "all"}, "w")
    return doc


def wing_chain(doc):
    return M.run("mesh_extrude_taper", doc, {"model": "w", "bone": "wing_left", "parent": "body", "start": [6, 4, 0], "axis": "+x",
                                              "length": 12, "segments": 4, "start_size": 3, "end_size": 1, "bend_deg": 30}, "w")[0]


def clean(doc, expect_cubes=None):
    geo = doc["minecraft:geometry"][0]
    assert M.uv_audit(geo) == []
    rep = geometry.validate(doc, "entity")
    assert rep.errors == [], rep.errors
    assert spatial.rig_kinematic_audit(doc, use_default_limits=False)["ok"]
    # the exact hunter probe: <0.001 px at 0.5x / 1x / 2x, flush faces included
    assert geometry.inspect_coplanar_z_fight(doc, scales=(0.5, 1.0, 2.0), eps=0.001, include_flush=True) is None
    if expect_cubes is not None:
        assert rep.cubes == expect_cubes
    return rep


# ------------------------------------------------------------------ mesh_bevel_chamfer

def test_bevel_chamfer_builds_a_stepped_non_overlapping_hull_with_exact_bounds():
    doc = hull()
    rep = clean(doc)
    assert rep.bounds == {"w": 12.0, "h": 8.0, "d": 20.0}
    boxes = [geometry.box(c) for _b, c in geometry.cubes_of(doc["minecraft:geometry"][0])]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            assert geometry._overlap_vol(boxes[i], boxes[j]) == 0.0
    # the hull spans x -6..6, z -10..10: every corner column is cut away, the centre line and the long edges are solid
    def solid(x, z):
        return any(b[0] < x < b[3] and b[2] < z < b[5] for b in boxes)
    assert not any(solid(sx * 5.9, sz * 9.9) for sx in (-1, 1) for sz in (-1, 1))
    assert solid(0, 0) and solid(5.9, 0) and solid(0, 9.9)


def test_bevel_chamfer_zero_chamfer_is_one_cube_and_oversized_chamfer_is_refused():
    doc, s = M.run("mesh_bevel_chamfer", None, {"model": "w", "bone": "b", "width": 8, "height": 4, "depth": 8}, "w")
    assert s["cubes_added"] == 1
    with pytest.raises(M.MeshError, match="H_PARAM"):
        M.run("mesh_bevel_chamfer", None, {"model": "w", "bone": "b", "width": 8, "height": 4, "depth": 8, "chamfer_size": 4}, "w")
    with pytest.raises(M.MeshError, match="unknown spec keys"):
        M.run("mesh_bevel_chamfer", None, {"model": "w", "bone": "b", "width": 8, "height": 4, "depth": 8, "bogus": 1}, "w")


def test_bevel_requires_a_parent_in_a_non_empty_model_and_rejects_floating_plates():
    doc = hull()
    with pytest.raises(M.MeshError, match="DETACHED_HIERARCHY"):
        M.run("mesh_bevel_chamfer", doc, {"model": "w", "bone": "plate", "width": 4, "height": 4, "depth": 4}, "w")
    with pytest.raises(M.MeshError, match="floating parts"):
        M.run("mesh_bevel_chamfer", doc, {"model": "w", "bone": "plate", "parent": "body", "origin": [40, 0, 40], "width": 4, "height": 4,
                                           "depth": 4, "pivot": [6, 4, 0]}, "w")


# ------------------------------------------------------------------ mesh_extrude_taper

def test_extrude_taper_chain_is_attached_overlapping_tapered_and_bent():
    doc = wing_chain(hull())
    clean(doc)
    geo = doc["minecraft:geometry"][0]
    names = [b["name"] for b in geo["bones"] if b["name"].startswith("wing_left")]
    assert names == ["wing_left_1", "wing_left_2", "wing_left_3", "wing_left_4"]
    by = {b["name"]: b for b in geo["bones"]}
    assert by["wing_left_1"]["parent"] == "body" and by["wing_left_3"]["parent"] == "wing_left_2"
    sizes = [by[n]["cubes"][0]["size"][1] for n in names]
    assert sizes == sorted(sizes, reverse=True) and sizes[0] > sizes[-1]               # tapered
    # bend_deg=30 over 4 segments on the default bend axis (z for an x chain): 7.5 deg per bone, cumulative down the chain
    assert all(by[n]["rotation"] == [0.0, 0.0, 7.5] for n in names)
    # consecutive cubes overlap along the chain axis (no seam between segments)
    for a, b in zip(names, names[1:]):
        ca, cb = by[a]["cubes"][0], by[b]["cubes"][0]
        assert ca["origin"][0] + ca["size"][0] > cb["origin"][0]
    assert by["wing_left_2"]["joint_limits"]["role"] == "limb"


@pytest.mark.parametrize("axis", ["+x", "-x", "+y", "-y", "+z", "-z"])
def test_extrude_runs_along_every_axis_without_z_fighting_even_with_equal_start_and_end(axis):
    base, _ = M.run("mesh_bevel_chamfer", None, {"model": "w", "bone": "body", "width": 8, "height": 8, "depth": 8}, "w")
    doc, s = M.run("mesh_extrude_taper", base, {"model": "w", "bone": "horn", "parent": "body", "start": [0, 4, 0], "axis": axis,
                                                 "length": 10, "segments": 5, "start_size": 2, "end_size": 2}, "w")
    clean(doc)
    assert s["axis"] == axis


def test_extrude_validation_errors_are_loud():
    base = hull()
    ok = {"model": "w", "bone": "tail", "parent": "body", "length": 8, "start_size": 2}
    with pytest.raises(M.MeshError, match="bend_axis must differ"):
        M.run("mesh_extrude_taper", base, {**ok, "axis": "+y", "bend_deg": 20, "bend_axis": "y"}, "w")
    with pytest.raises(M.MeshError, match="DETACHED_HIERARCHY"):
        M.run("mesh_extrude_taper", base, {**ok, "parent": "nope"}, "w")
    with pytest.raises(M.MeshError, match="DETACHED_HIERARCHY"):          # chain starting far from the parent's cubes
        M.run("mesh_extrude_taper", base, {**ok, "start": [50, 50, 50]}, "w")
    with pytest.raises(M.MeshError, match="taper_curve"):
        M.run("mesh_extrude_taper", base, {**ok, "taper_curve": "wobble"}, "w")


# ------------------------------------------------------------------ mesh_mirror

def test_mirror_flips_x_swaps_sides_toggles_uv_mirror_and_keeps_planes_apart():
    doc = wing_chain(hull())
    doc, s = M.run("mesh_mirror", doc, {"model": "w", "side": "left"}, "w")
    clean(doc)
    by = {b["name"]: b for b in doc["minecraft:geometry"][0]["bones"]}
    assert s["bones_added"] == [f"wing_right_{i}" for i in range(1, 5)]
    for i in range(1, 5):
        left, right = by[f"wing_left_{i}"], by[f"wing_right_{i}"]
        assert right["pivot"][0] == pytest.approx(-left["pivot"][0]) and right["pivot"][1:] == left["pivot"][1:]
        lc, rc = left["cubes"][0], right["cubes"][0]
        assert rc["origin"][0] + rc["size"][0] == pytest.approx(-lc["origin"][0]) and rc["size"] == lc["size"]
        assert "mirror" not in rc and "mirror" not in lc and rc["uv"] != lc["uv"]     # fresh UV, no Battery-D trap flag
    assert by["wing_right_1"]["parent"] == "body" and by["wing_right_3"]["parent"] == "wing_right_2"
    # an X mirror flips rotation about y and z: the bend now goes the other way
    assert by["wing_left_2"]["rotation"] == [0.0, 0.0, 7.5] and by["wing_right_2"]["rotation"] == [0.0, -0.0, -7.5]
    assert by["wing_right_2"]["joint_limits"]["role"] == "limb"


def test_mirror_uv_flip_is_opt_in_and_toggles_the_cube_mirror_flag():
    doc = wing_chain(hull())
    out, _ = M.run("mesh_mirror", doc, {"model": "w", "side": "left", "uv_flip": True}, "w")
    clean(out)
    cubes = [c for b in out["minecraft:geometry"][0]["bones"] if b["name"].startswith("wing_right") for c in b["cubes"]]
    assert cubes and all(c["mirror"] is True for c in cubes)


def test_mirror_across_the_centre_line_gets_plane_separation_and_stays_connected():
    doc, _ = M.run("mesh_bevel_chamfer", None, {"model": "w", "bone": "body", "origin": [-4, 0, -4], "width": 8, "height": 8, "depth": 8}, "w")
    # a left fin whose inner face lies exactly on x = 0: its mirror shares that plane with it
    doc, _ = M.run("mesh_bevel_chamfer", doc, {"model": "w", "bone": "fin_left", "parent": "body", "origin": [0, 8, -2], "width": 2, "height": 3,
                                                "depth": 4, "pivot": [1, 8, 0]}, "w")
    doc, s = M.run("mesh_mirror", doc, {"model": "w", "bones": ["fin_left"]}, "w")
    clean(doc)
    assert s["bones_added"] == ["fin_right"]


def test_mirror_refuses_existing_targets_centre_bones_and_missing_parent_counterparts():
    doc = wing_chain(hull())
    mirrored, _ = M.run("mesh_mirror", doc, {"model": "w", "side": "left"}, "w")
    with pytest.raises(M.MeshError, match="MIRROR_TARGET_EXISTS"):
        M.run("mesh_mirror", mirrored, {"model": "w", "side": "left"}, "w")
    with pytest.raises(M.MeshError, match="no _left / _right token"):
        M.run("mesh_mirror", doc, {"model": "w", "bones": ["body"]}, "w")
    with pytest.raises(M.MeshError, match="DETACHED_HIERARCHY"):          # only the tip is requested: its parent has no mirror yet
        M.run("mesh_mirror", doc, {"model": "w", "bones": ["wing_left_3"]}, "w")
    with pytest.raises(M.MeshError, match="exactly one of"):
        M.run("mesh_mirror", doc, {"model": "w"}, "w")


def test_mirror_mirrors_joint_limits():
    doc = wing_chain(hull())
    geo = doc["minecraft:geometry"][0]
    for b in geo["bones"]:
        if b["name"] == "wing_left_1":
            b["joint_limits"] = {"role": "limb", "min": [-10, -20, -30], "max": [10, 40, 50]}
    out, _ = M.run("mesh_mirror", doc, {"model": "w", "bones": ["wing_left_1"]}, "w")
    right = [b for b in out["minecraft:geometry"][0]["bones"] if b["name"] == "wing_right_1"][0]
    assert right["joint_limits"]["min"] == [-10, -40, -50] and right["joint_limits"]["max"] == [10, 20, 30]


# ------------------------------------------------------------------ mesh_auto_uv

def test_auto_uv_fixed_atlas_has_zero_out_of_bounds_and_overlap():
    doc = M.run("mesh_mirror", wing_chain(hull()), {"model": "w", "side": "left"}, "w")[0]
    scrambled = copy.deepcopy(doc)
    for _b, c in geometry.cubes_of(scrambled["minecraft:geometry"][0]):
        c["uv"] = [0, 0]                                                    # everything piled on one spot
    assert M.uv_audit(scrambled["minecraft:geometry"][0])
    out, s = M.run("mesh_auto_uv", scrambled, {"model": "w", "texture_width": 256, "texture_height": 256}, "w")
    assert s["texture"] == [256, 256] and s["uv_overlap"] == 0 and s["uv_out_of_bounds"] == 0
    clean(out)


def test_auto_uv_auto_sizes_power_of_two_and_is_deterministic():
    doc = M.run("mesh_mirror", wing_chain(hull()), {"model": "w", "side": "left"}, "w")[0]
    a, sa = M.run("mesh_auto_uv", doc, {"model": "w"}, "w")
    b, sb_ = M.run("mesh_auto_uv", doc, {"model": "w"}, "w")
    assert a == b and sa == sb_
    tw, th = sa["texture"]
    assert all(v & (v - 1) == 0 for v in (tw, th)) and tw <= 2048 and th <= 2048
    clean(a)


def test_auto_uv_fixed_atlas_too_small_fails_loudly_and_fill_keeps_painted_cubes():
    doc = hull()
    with pytest.raises(M.MeshError, match="UV_OUT_OF_BOUNDS"):
        M.run("mesh_auto_uv", doc, {"model": "w", "texture_width": 16, "texture_height": 16}, "w")
    keep = copy.deepcopy(doc)
    cubes = [c for _b, c in geometry.cubes_of(keep["minecraft:geometry"][0])]
    before = [c["uv"] for c in cubes[:-1]]
    del cubes[-1]["uv"]
    out, s = M.run("mesh_auto_uv", keep, {"model": "w", "mode": "fill"}, "w")
    assert s["cubes_placed"] == 1
    assert [c["uv"] for _b, c in geometry.cubes_of(out["minecraft:geometry"][0])][:-1] == before
    clean(out)


# ------------------------------------------------------------------ studio_build / bus integration

def test_studio_build_runs_the_whole_chain_through_the_bus_and_run_branch_is_all_or_nothing(project):
    out = sb("demo_ship", "mesh_bevel_chamfer", {"model": "w", "bone": "body", "width": 12, "height": 8, "depth": 20, "chamfer_size": 2})
    assert out["file"] == "src/models/w.geo.json" and (project / "src/models/w.geo.json").is_file()
    sb("demo_ship", "mesh_extrude_taper", {"model": "w", "bone": "wing_left", "parent": "body", "start": [6, 4, 0], "axis": "+x", "length": 10,
                                           "segments": 3, "start_size": 3, "end_size": 1})
    mirrored = sb("demo_ship", "mesh_mirror", {"model": "w", "side": "left"})
    assert mirrored["bones_added"] == ["wing_right_1", "wing_right_2", "wing_right_3"]
    packed = sb("demo_ship", "mesh_auto_uv", {"model": "w", "texture_width": 128, "texture_height": 128})
    assert packed["uv_overlap"] == 0
    doc = json.loads((project / "src/models/w.geo.json").read_text())
    assert geometry.validate(doc, "entity").ok
    before = (project / "src/models/w.geo.json").read_bytes()
    with pytest.raises(Exception, match="branch step 1"):
        sb("demo_ship", "run_branch", {"steps": [
            {"op": "mesh_bevel_chamfer", "spec": {"model": "w", "bone": "tail", "parent": "body", "width": 2, "height": 2, "depth": 2, "origin": [-1, 8, 10],
                                                   "pivot": [0, 8, 10]}},
            {"op": "mesh_mirror", "spec": {"model": "w", "bones": ["body"]}}]})
    assert (project / "src/models/w.geo.json").read_bytes() == before          # nothing committed


def test_mesh_ops_cannot_write_outside_the_project(project):
    with pytest.raises(Exception):
        sb("demo_ship", "mesh_bevel_chamfer", {"model": "../evil", "bone": "b", "width": 2, "height": 2, "depth": 2})


def test_mesh_geometry_survives_the_hunters_pose_and_scale_battery(project, tmp_path):
    sb("demo_ship", "mesh_bevel_chamfer", {"model": "w", "bone": "body", "width": 12, "height": 8, "depth": 20, "chamfer_size": 2})
    sb("demo_ship", "mesh_extrude_taper", {"model": "w", "bone": "wing_left", "parent": "body", "start": [6, 4, 0], "axis": "+x", "length": 10,
                                           "segments": 3, "start_size": 3, "end_size": 1})
    sb("demo_ship", "mesh_mirror", {"model": "w", "side": "left"})
    sb("demo_ship", "mesh_auto_uv", {"model": "w", "texture_width": 128, "texture_height": 128})
    ent = project / "RP/models/entity"
    ent.mkdir(parents=True, exist_ok=True)
    (ent / "w.geo.json").write_text((project / "src/models/w.geo.json").read_text())
    bad = [f for f in issue_hunter.run_battery_a(project, emit=False) if f["code"] in ("COPLANAR_Z_FIGHT", "POSE_FUZZ_FAIL", "SCALE_BOUND_FAIL")]
    assert bad == []


def test_default_mirror_output_passes_battery_d_mirror_trap(project):
    sb("demo_ship", "mesh_bevel_chamfer", {"model": "w", "bone": "body", "width": 12, "height": 8, "depth": 20})
    sb("demo_ship", "mesh_extrude_taper", {"model": "w", "bone": "wing_left", "parent": "body", "start": [6, 4, 0], "axis": "+x", "length": 10,
                                           "segments": 3, "start_size": 3})
    sb("demo_ship", "mesh_mirror", {"model": "w", "side": "left"})
    ent = project / "RP/models/entity"
    ent.mkdir(parents=True, exist_ok=True)
    (ent / "w.geo.json").write_text((project / "src/models/w.geo.json").read_text())
    assert [f for f in issue_hunter.run_battery_d(project, emit=False) if f["code"] == "MIRROR_INFLATE_TRAP"] == []


def test_mesh_mirror_oneof_bones_xor_side_clamp(project):
    from jsonschema import Draft202012Validator
    from bedrock_forge_2 import contracts as C, studio
    from bedrock_forge_2.harness import HarnessRejection

    schema = C.OPS["mesh_mirror"].inputs
    validator = Draft202012Validator(schema)
    assert list(validator.iter_errors({"model": "w", "side": "left"})) == []
    assert list(validator.iter_errors({"model": "w", "bones": ["fin_left"]})) == []
    assert list(validator.iter_errors({"model": "w", "bones": ["fin_left"], "side": "left"}))
    assert list(validator.iter_errors({"model": "w"}))

    # Harness gate rejects both-supplied and neither-supplied with H_PARAM
    with pytest.raises(HarnessRejection) as exc_both:
        sb("demo_ship", "mesh_mirror", {"model": "w", "bones": ["fin_left"], "side": "left"})
    assert exc_both.value.code == "H_PARAM"
    with pytest.raises(HarnessRejection) as exc_none:
        sb("demo_ship", "mesh_mirror", {"model": "w"})
    assert exc_none.value.code == "H_PARAM"

    # Direct studio handler also enforces XOR and emits a canonical mule.shop_ticket/v1
    ws = studio.Workspace(project)
    with pytest.raises(ValueError, match="H_PARAM") as exc_handler:
        studio.HANDLERS["mesh_mirror"](ws, {"model": "w", "bones": ["fin_left"], "side": "left"})
    assert "shop_ticket=" in str(exc_handler.value)
    tkt = json.loads(str(exc_handler.value).split("shop_ticket=", 1)[1])
    assert tkt["schema"] == "mule.shop_ticket/v1"
    assert tkt["fault"]["code"] == "H_PARAM"
    assert tkt["fault"]["layer"] == "L1_CONTRACT"
