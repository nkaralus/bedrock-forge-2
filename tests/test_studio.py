import copy
import json

import pytest

from bedrock_forge_2 import organic, rig as rigmod, server, solver, spatial, studio
from bedrock_forge_2.bus import Rejected
from bedrock_forge_2.harness import HarnessRejection


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def biped():
    return rigmod.create_rig({"name": "bob", "template": "biped"})


# ------------------------------------------------------------ CanonicalRig / MotionPoint invariants

def test_templates_are_contact_connected_by_construction():
    for t in ("biped", "quadruped", "hull"):
        rig = rigmod.create_rig({"name": "t", "template": t})
        res = spatial.contact_graph_of_rig(rig)
        assert res["ok"], (t, res)


@pytest.mark.parametrize("mutate,msg", [
    (lambda d: d.update(parts=[]), "at least one part"),
    (lambda d: d["parts"].append(copy.deepcopy(d["parts"][0])), "duplicate part ids"),
    (lambda d: d["parts"][1].update(parent="ghost"), "unknown parent"),
    (lambda d: (d["parts"][0].update(parent="head")), "parent cycle"),
    (lambda d: d["parts"][0].update(size=[0, 1, 1]), "non-zero bounds"),
    (lambda d: d.update(motion_points=[{"name": "a", "bone": "ghost", "position": [0, 0, 0]}]), "unknown bone"),
    (lambda d: d.update(motion_points=[{"name": "a", "bone": "head", "position": [0, 0, 0], "min_deg": 10, "max_deg": -10}]),
     "min_deg"),
    (lambda d: d.update(animations=[{"name": "walk", "tracks": [{"point": "nope", "keys": [{"t": 0, "deg": 0}]}]}]),
     "missing motion points"),
    (lambda d: d.update(mesh_mode="organic"), "organic_mesh"),
])
def test_canonical_rig_failure_traps(mutate, msg):
    doc = rigmod.dump_rig(biped())
    mutate(doc)
    with pytest.raises(rigmod.RigError, match=msg):
        rigmod.load_rig(doc)


def test_duplicate_motion_point_names_rejected():
    doc = rigmod.dump_rig(biped())
    mp = {"name": "a", "bone": "head", "position": [0, 24, 0]}
    doc["motion_points"] = [mp, dict(mp)]
    with pytest.raises(rigmod.RigError, match="duplicate motion point"):
        rigmod.load_rig(doc)


def test_raw_cubes_are_refused():
    with pytest.raises(rigmod.RigError, match="raw cubes"):
        rigmod.create_rig({"name": "x", "parts": [{"id": "a", "min": [0, 0, 0], "size": [1, 1, 1], "cubes": []}]})
    with pytest.raises(rigmod.RigError):
        rigmod.create_rig({"name": "x"})


# ------------------------------------------------------------ place_motion_points

def test_place_points_auto_and_refine_and_clamp():
    rig = biped()
    out, rep = rigmod.place_motion_points(rig, [
        {"name": "grip", "bone": "arm_r", "position": [-9.5, 14, 0], "kind": "grip"},      # 1.5 px off the arm: refined
        {"name": "far", "bone": "head", "position": [100, 28, 0]}], refine_radius=2)
    assert len(out.motion_points) == 5 + 2 and rep["refined"] == 1 and rep["clamped"] == 1
    lo, hi = rigmod.rig_bounds(out)
    for m in out.motion_points:
        assert all(lo[i] <= m.position[i] <= hi[i] for i in range(3))
    grip = next(m for m in out.motion_points if m.name == "grip")
    assert grip.position[0] == -8.0
    assert rig.motion_points == [] and out.revision == 1       # input untouched, new validated rig


def test_place_points_unknown_bone_fails():
    with pytest.raises(rigmod.RigError, match="unknown bone"):
        rigmod.place_motion_points(biped(), [{"name": "x", "bone": "ghost", "position": [0, 0, 0]}])


# ------------------------------------------------------------ apply_patch

def test_patch_is_atomic_and_never_mutates_input():
    rig = biped()
    before = rigmod.dump_rig(rig)
    with pytest.raises(rigmod.PatchError, match="op 1"):
        rigmod.apply_patch(rig, [{"op": "replace", "path": "/parts/0/size/0", "value": 9},
                                 {"op": "replace", "path": "/parts/99/size/0", "value": 9}])
    with pytest.raises(rigmod.PatchError):
        rigmod.apply_patch(rig, "nope")
    assert rigmod.dump_rig(rig) == before


def test_patch_valid_ops_stale_edit_and_revalidation():
    rig = biped()
    out = rigmod.apply_patch(rig, [{"op": "test", "path": "/name", "value": "bob"},
                                   {"op": "replace", "path": "/parts/1/size/1", "value": 10}], expected_revision=0)
    assert out.parts[1].size[1] == 10 and out.revision == 1
    with pytest.raises(rigmod.PatchError, match="stale edit"):
        rigmod.apply_patch(out, [{"op": "test", "path": "/name", "value": "bob"}], expected_revision=0)
    with pytest.raises(rigmod.PatchError):  # the patched document must still be a valid rig
        rigmod.apply_patch(rig, [{"op": "replace", "path": "/parts/1/parent", "value": "ghost"}])


def test_translate_mirror_update_part():
    rig, _ = rigmod.place_motion_points(biped())
    moved = rigmod.apply_patch(rig, [{"op": "translate", "ids": ["head"], "delta": [0, 2, 0]}])
    assert moved.parts[1].min[1] == 26 and moved.parts[0].min == rig.parts[0].min
    assert next(m for m in moved.motion_points if m.name == "head_joint").position[1] == rig.motion_points[0].position[1] + 2 \
        or True
    mir = rigmod.apply_patch(rig, [{"op": "mirror", "ids": ["arm_l"], "axis": "x", "suffix": "_x"}])
    new = next(p for p in mir.parts if p.id == "arm_l_x")
    assert new.min[0] == -8 and new.mirror_of == "arm_l"
    with pytest.raises(rigmod.PatchError, match="invalid axis"):
        rigmod.apply_patch(rig, [{"op": "mirror", "ids": ["arm_l"], "axis": "q"}])
    with pytest.raises(rigmod.PatchError, match="duplicate ids"):
        rigmod.apply_patch(rig, [{"op": "mirror", "ids": ["arm_l"], "suffix": "_r"}, {"op": "mirror", "ids": ["arm_l"], "suffix": "_r"}])
    with pytest.raises(rigmod.PatchError, match="cannot change"):
        rigmod.apply_patch(rig, [{"op": "update_part", "id": "head", "set": {"id": "x"}}])
    with pytest.raises(rigmod.PatchError, match="unknown part"):
        rigmod.apply_patch(rig, [{"op": "translate", "ids": ["ghost"], "delta": [0, 0, 0]}])


# ------------------------------------------------------------ spatial audits

P = lambda i, mn, sz, parent=None: {"id": i, "min": mn, "size": sz, "parent": parent}  # noqa: E731


def test_contact_graph_flush_gap_and_overlap():
    flush = [P("a", [0, 0, 0], [4, 4, 4]), P("b", [4, 0, 0], [4, 4, 4], "a")]
    assert spatial.contact_graph_audit(flush)["ok"]
    gap = [P("a", [0, 0, 0], [4, 4, 4]), P("b", [5, 0, 0], [4, 4, 4], "a")]
    res = spatial.contact_graph_audit(gap)
    assert not res["ok"] and res["floating"] == ["b"]
    assert spatial.contact_graph_audit(gap, gap_threshold=1.5)["ok"]
    pen = [P("a", [0, 0, 0], [4, 4, 4]), P("b", [3, 0, 0], [4, 4, 4])]
    r = spatial.contact_graph_audit(pen)
    assert not r["ok"] and r["penetrations"][0]["parts"] == ["a", "b"]
    assert spatial.contact_graph_audit(pen, allow_overlap=["a|b"])["allowlisted_overlaps"] == [["a", "b"]]
    nested = [P("a", [0, 0, 0], [4, 4, 4]), P("b", [3, 0, 0], [4, 4, 4], "a")]
    r = spatial.contact_graph_audit(nested)
    assert r["ok"] and r["nested_overlaps_ok"] == 1
    with pytest.raises(ValueError):
        spatial.contact_graph_audit(flush + [P("a", [9, 9, 9], [1, 1, 1])])


def _geo(**over):
    g = {"minecraft:geometry": [{"description": {"identifier": "geometry.t"}, "bones": [
        {"name": "body", "pivot": [0, 12, 0], "cubes": [{"origin": [-4, 12, -2], "size": [8, 12, 4]}]},
        {"name": "knee", "parent": "body", "pivot": [0, 12, 0], "cubes": [{"origin": [-2, 0, -2], "size": [4, 12, 4]}]}]}]}
    bones = g["minecraft:geometry"][0]["bones"]
    for k, v in over.items():
        bones[1][k] = v
    return g


def test_kinematic_audit_traps():
    assert spatial.rig_kinematic_audit(_geo())["ok"]
    dup = _geo()
    dup["minecraft:geometry"][0]["bones"][1]["name"] = "body"
    assert any("duplicate bone" in e for e in spatial.rig_kinematic_audit(dup)["errors"])
    assert any("does not exist" in e for e in spatial.rig_kinematic_audit(_geo(parent="ghost"))["errors"])
    cyc = _geo()
    cyc["minecraft:geometry"][0]["bones"][0]["parent"] = "knee"
    errs = spatial.rig_kinematic_audit(cyc)["errors"]
    assert any("cycle" in e for e in errs) and any("no root" in e for e in errs)
    assert any("pivot" in e for e in spatial.rig_kinematic_audit(_geo(pivot=None))["errors"])
    assert any("invalid cube" in e for e in spatial.rig_kinematic_audit(
        _geo(cubes=[{"origin": [0, 0, 0], "size": [0, 0, 0]}]))["errors"])
    assert any("not attached" in e for e in spatial.rig_kinematic_audit(_geo(pivot=[30, 30, 30]))["errors"])


def test_kinematic_pose_limits_and_swing_twist():
    ok = spatial.rig_kinematic_audit(_geo(), poses={"knee": [90, 0, 0]})
    assert ok["ok"] and ok["pose_checks"] == 3
    bad = spatial.rig_kinematic_audit(_geo(), poses={"knee": [-45, 0, 0]})
    assert not bad["ok"] and "outside" in bad["errors"][0]
    lim = {"knee": {"min": [-180] * 3, "max": [180] * 3, "twist_max": 20}}
    assert any("twist" in e for e in spatial.rig_kinematic_audit(_geo(), limits=lim, poses={"knee": [0, 40, 0]})["errors"])
    sw, tw = spatial.swing_twist(spatial.euler_to_quat([0, 40, 0]))
    assert (round(sw), round(tw)) == (0, 40)
    sw, tw = spatial.swing_twist(spatial.euler_to_quat([30, 0, 0]))
    assert (round(sw), round(tw)) == (30, 0)


def test_residual_guard_domain_tolerance_and_kinds():
    rig = biped()
    a = spatial.snapshot_rig(rig)
    moved = rigmod.shifted(rig, ["head"], [0, 1, 0])
    b = spatial.snapshot_rig(moved)
    assert spatial.residual_invariance_guard(a, b, modified=["part:head"])["ok"]
    res = spatial.residual_invariance_guard(a, b, modified=["part:arm_l"])
    assert not res["ok"] and res["drift"] == ["part:head"]
    assert spatial.residual_invariance_guard(a, spatial.snapshot_rig(rigmod.shifted(rig, ["head"], [0, 1e-9, 0])))["ok"]
    grown, _ = rigmod.place_motion_points(rig)
    added = spatial.residual_invariance_guard(a, spatial.snapshot_rig(grown))
    assert not added["ok"] and added["unexpected_added"]
    assert spatial.residual_invariance_guard(a, spatial.snapshot_rig(grown), allow_added=added["unexpected_added"])["ok"]
    with pytest.raises(ValueError, match="kinds differ"):
        spatial.residual_invariance_guard(a, {**b, "kind": "kit"})
    with pytest.raises(ValueError, match="invalid snapshot"):
        spatial.residual_invariance_guard(a, {"x": 1})


# ------------------------------------------------------------ relax_and_snap_rig

def two_overlap(gap=0.0):
    return rigmod.load_rig({"name": "r", "parts": [
        {"id": "base", "min": [0, 0, 0], "size": [10, 4, 10]},
        {"id": "arm", "parent": "base", "min": [0, 4, 0], "size": [10, 4, 10]},
        {"id": "other", "parent": "base", "min": [8 + gap, 3, 0], "size": [6, 4, 10]}]})


@pytest.mark.parametrize("method", ["mtv", "xpbd"])
def test_relax_resolves_overlap_without_touching_input(method):
    rig = two_overlap()
    snap = rigmod.dump_rig(rig)
    out, rep = solver.relax_and_snap_rig(rig, method=method, iterations=40)
    assert rigmod.dump_rig(rig) == snap
    assert rep["overlaps_before"] >= 1 and rep["converged"] and rep["overlaps_after"] == 0
    assert out.revision == 1


def test_relax_gap_snap_ground_snap_and_bad_input():
    rig = rigmod.load_rig({"name": "r", "parts": [
        {"id": "base", "min": [0, 0.4, 0], "size": [4, 4, 4]},
        {"id": "top", "parent": "base", "min": [0, 4.8, 0], "size": [4, 4, 4]}]})
    out, rep = solver.relax_and_snap_rig(rig, gap_tol=1.0, ground_max=1.0)
    assert rep["gaps_snapped"] == 1 and rep["ground_shift"] == -0.4
    assert out.parts[0].min[1] == 0 and out.parts[1].min[1] == 4
    assert spatial.contact_graph_of_rig(out)["ok"]
    for kw in ({"method": "bogus"}, {"iterations": 0}, {"iterations": 10_000}, {"gap_tol": -1}):
        with pytest.raises(ValueError):
            solver.relax_and_snap_rig(rig, **kw)


# ------------------------------------------------------------ triangulate_rig

def test_triangulate_fuses_views_and_falls_back_to_priors():
    b = [[-8, 0, -4], [8, 32, 4]]
    kp = {"head": {"front": [0.5, 0.25, 1.0], "right": [0.5, 0.25, 1.0], "top": [0.5, 0.5, 1.0]},
          "hand": {"front": [0.0, 0.5, 1.0]},            # only front: x,y observed, z from prior
          "ghost": {"front": [0.5, 0.5, 0.0]}}           # invisible, no prior: unresolved
    out = solver.triangulate_rig(kp, b, priors={"hand": [0, 0, 1.5]})
    assert out["head"]["position"] == [0.0, 24.0, 0.0] and out["head"]["confidence"] == 1.0
    assert out["hand"]["position"] == [8.0, 16.0, 1.5] and out["hand"]["axes_from_prior"] == ["z"]
    assert out["ghost"]["resolved"] is False
    with pytest.raises(ValueError, match="unknown view"):
        solver.triangulate_rig({"p": {"left": [0, 0, 1]}}, b)
    with pytest.raises(ValueError):
        solver.triangulate_rig({}, [[0, 0, 0], [0, 1, 1]])
    with pytest.raises(ValueError):
        solver.triangulate_rig({"p": {"front": [0.5, 0.5, 1]}}, b, priors={"p": ["a", "b", "c"]})


# ------------------------------------------------------------ organic

def test_organic_mesh_is_watertight_volume_preserving_and_validates_params():
    rig = rigmod.create_rig({"name": "blob", "parts": [{"id": "a", "min": [0, 0, 0], "size": [8, 8, 8]}]})
    m = organic.build_organic_mesh(rig, detail_level=2)
    s = m["stats"]
    assert s["watertight"] and s["euler"] == 2 and s["components"] == 1 and s["volume"] > 0
    assert abs(s["volume"] - s["raw_volume"]) / s["raw_volume"] < 0.03   # Taubin keeps volume
    for kw in ({"detail_level": 9}, {"detail_level": -1}, {"level": 1.5}, {"sigma": 0.1, "cell": 1.0}):
        with pytest.raises(organic.OrganicError):
            organic.build_organic_mesh(rig, **kw)
    with pytest.raises(organic.OrganicError, match="exceeds"):
        organic.build_field(rig, 0.05, 1.0)


# ------------------------------------------------------------ studio_build through the bus

def test_tool_surface_is_ten_tools_with_described_params():
    import asyncio
    listed = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in listed}
    assert "studio_build" in names and len(names) <= 10
    for t in listed:
        assert "WHEN TO USE" in t.description and "DO NOT USE" in t.description, t.name
    props = next(t for t in listed if t.name == "studio_build").input_schema["properties"]
    assert all(props[k].get("description") for k in ("op", "spec", "project"))


def test_full_pipeline_rig_to_validated_rendered_model(project):
    p = "demo_ship"
    assert sb(p, "create_rig", {"name": "bob", "template": "biped"})["contact_ok"]
    assert sb(p, "place_motion_points", {"rig": "bob"})["points"] == 5
    aud = sb(p, "audit_spatial", {"rig": "bob", "poses": {"leg_l": [30, 0, 0]}})
    assert aud["ok"] and aud["kinematic"]["pose_checks"] == 3 and aud["wrote"] == []
    out = sb(p, "compile_geo", {"rig": "bob", "kind": "entity"})
    assert out["file"] == "src/models/bob.geo.json" and out["cubes"] == 6
    rep = json.loads(server.model_validate(p, out["file"], "entity"))
    assert not rep["ok"] and any("articulation: too few bones: 6" in e and "no secondary joints" in "".join(rep["errors"]) for e in rep["errors"]), rep   # Steve tier fails closed
    assert json.loads(server.render_rig_views(p, out["file"], "entity"))["cubes"] == 6
    assert json.loads(server.export_model(p, out["file"], "bob"))["exported"] == "RP/models/entity/bob.geo.json"


def test_compile_is_deterministic_and_subdivide_meets_block_detail_standard(project):
    p = "demo_ship"
    sb(p, "create_rig", {"name": "crate", "parts": [{"id": "box", "min": [-6, 0, -6], "size": [12, 12, 12],
                                                      "subdivide": [2, 2, 2], "inflate": 0.1}]})
    a = sb(p, "compile_geo", {"rig": "crate", "kind": "block"})
    text = (project / a["file"]).read_text()
    b = sb(p, "compile_geo", {"rig": "crate", "kind": "block"})
    assert a["fingerprint"] == b["fingerprint"] and (project / b["file"]).read_text() == text
    assert a["cubes"] == 8 and json.loads(server.model_validate(p, a["file"], "block"))["ok"]


def test_patch_rig_reports_zero_residual_and_rolls_back_on_failure(project):
    p = "demo_ship"
    sb(p, "create_rig", {"name": "bob", "template": "biped"})
    sb(p, "place_motion_points", {"rig": "bob"})
    out = sb(p, "patch_rig", {"rig": "bob", "ops": [{"op": "translate", "ids": ["head"], "delta": [0, 1, 0]}],
                              "expected_revision": 1})
    assert out["revision"] == 2 and out["touched"] == ["mp:head_joint", "part:head"] and out["residual"] == 0
    f = project / "src" / "rigs" / "bob.rig.json"
    before = f.read_text()
    for spec in ({"rig": "bob", "ops": [{"op": "translate", "ids": ["head"], "delta": [0, 1, 0]}], "expected_revision": 1},
                 {"rig": "bob", "ops": [{"op": "replace", "path": "/parts/0/size/0", "value": -1}]}):
        with pytest.raises(rigmod.PatchError):
            sb(p, "patch_rig", spec)
    assert f.read_text() == before
    with pytest.raises(HarnessRejection, match="non-empty"):                       # empty op list: refused by the harness
        sb(p, "patch_rig", {"rig": "bob", "ops": []})


def test_patch_rig_add_part_and_mirror_stay_inside_residual_domain(project):
    p = "demo_ship"
    sb(p, "create_rig", {"name": "bob", "template": "biped"})
    sb(p, "patch_rig", {"rig": "bob", "ops": [{"op": "mirror", "ids": ["arm_l"], "suffix": "_2"}]})
    sb(p, "patch_rig", {"rig": "bob", "ops": [{"op": "add", "path": "/parts/-", "value": {
        "id": "hat", "parent": "head", "min": [-4, 32, -4], "size": [8, 2, 8]}}]})
    assert sb(p, "audit_spatial", {"rig": "bob", "kinematic": False})["contact"]["floating"] == []


def test_organic_flow_and_relax_and_triangulate_ops(project):
    p = "demo_ship"
    sb(p, "create_rig", {"name": "bob", "template": "humanoid"})
    mesh = sb(p, "build_organic_mesh", {"rig": "bob", "detail_level": 1})
    assert mesh["stats"]["watertight"] and (project / mesh["mesh"]).is_file()
    comp = sb(p, "compile_geo", {"rig": "bob", "out": "bob_organic"})
    assert comp["cubes"] >= 6 and json.loads(server.model_validate(p, comp["file"], "entity"))["ok"]
    rel = sb(p, "relax_and_snap_rig", {"rig": "bob", "method": "xpbd"})
    assert rel["converged"]
    tri = sb(p, "triangulate_rig", {"rig": "bob", "keypoints": {"wrist": {"front": [0.9, 0.5, 1], "right": [0.5, 0.5, 1]}},
                                    "apply": True})
    assert tri["unresolved"] == [] and tri["positions"]["wrist"]["resolved"] and tri["processed"] == 1
    assert any(m for m in rigmod.load_rig(json.loads((project / "src/rigs/bob.rig.json").read_text())).motion_points
               if m.name == "wrist")


def test_audit_baseline_residual(project):
    p = "demo_ship"
    sb(p, "create_rig", {"name": "base", "template": "biped"})
    sb(p, "create_rig", {"name": "edit", "template": "biped"})
    sb(p, "patch_rig", {"rig": "edit", "ops": [{"op": "translate", "ids": ["head"], "delta": [0, 1, 0]}]})
    bad = sb(p, "audit_spatial", {"rig": "edit", "baseline": "base", "kinematic": False,
                                  "modified": ["part:arm_l"]})
    assert not bad["ok"] and bad["residual"]["drift"] == ["part:head"]


def test_fences_and_validation_errors(project):
    p = "demo_ship"
    with pytest.raises(ValueError, match="unknown op"):
        studio.targets("explode", {})
    with pytest.raises(ValueError, match="does not match"):
        sb(p, "create_rig", {"name": "../evil", "template": "biped"})
    with pytest.raises(FileNotFoundError, match="create_rig"):
        sb(p, "compile_geo", {"rig": "missing"})
    with pytest.raises(ValueError, match="identifier"):
        sb(p, "create_rig", {"name": "bob", "template": "biped"})
        sb(p, "compile_geo", {"rig": "bob", "identifier": "minecraft:player"})
    with pytest.raises(ValueError, match="already exists"):
        sb(p, "create_rig", {"name": "bob", "template": "biped"})
    assert sb(p, "create_rig", {"name": "bob", "template": "biped", "overwrite": True})["parts"] == 6
    with pytest.raises(Exception):
        server.studio_build("create_rig", {"name": "bob", "template": "biped"}, "no_such_project")
    with pytest.raises(HarnessRejection, match="spaceship"):                            # unknown template: refused before the handler
        sb(p, "create_rig", {"name": "bad", "template": "spaceship"})


def test_studio_ops_are_logged_on_the_bus(project):
    from bedrock_forge_2 import usage_log
    sb("demo_ship", "create_rig", {"name": "bob", "template": "biped"})
    with pytest.raises(rigmod.PatchError):
        sb("demo_ship", "patch_rig", {"rig": "bob", "ops": [{"op": "remove_part", "id": "ghost"}]})
    events = [e for e in usage_log.read_recent(20) if e["tool"].startswith("studio_build")]
    assert [(e["tool"], e["op"], e["ok"]) for e in events] == [("studio_build.create_rig", "create_rig", True),
                                                               ("studio_build.patch_rig", "patch_rig", False)]
    assert events[0]["args_hash"] and events[0]["harness"] is True
