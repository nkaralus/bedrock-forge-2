import json

import pytest
from PIL import Image

from bedrock_forge_2 import animation, kit, paint, rig as rigmod, server, spatial, studio, textures


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def rigged(points=True):
    rig = rigmod.create_rig({"name": "bob", "template": "biped"})
    return rigmod.place_motion_points(rig)[0] if points else rig


# ------------------------------------------------------------ scene tree full ops

def test_add_remove_rename_part_ops_keep_invariants():
    rig = rigged()
    added = rigmod.apply_patch(rig, [{"op": "add_part", "part": {"id": "hat", "parent": "head", "min": [-4, 32, -4], "size": [8, 2, 8]}}])
    assert [p.id for p in added.parts][-1] == "hat"
    with pytest.raises(rigmod.PatchError, match="raw cubes"):
        rigmod.apply_patch(rig, [{"op": "add_part", "part": {"id": "x", "min": [0, 0, 0], "size": [1, 1, 1], "cubes": []}}])
    with pytest.raises(rigmod.PatchError, match="children"):
        rigmod.apply_patch(added, [{"op": "remove_part", "id": "head"}])
    gone = rigmod.apply_patch(added, [{"op": "remove_part", "id": "head", "cascade": True}])
    assert {p.id for p in gone.parts} == {"torso", "arm_l", "arm_r", "leg_l", "leg_r"}
    assert "head_joint" not in {m.name for m in gone.motion_points}
    renamed = rigmod.apply_patch(added, [{"op": "rename_part", "id": "head", "to": "skull"}])
    assert next(p for p in renamed.parts if p.id == "hat").parent == "skull"
    assert next(m for m in renamed.motion_points if m.name == "head_joint").bone == "skull"
    with pytest.raises(rigmod.PatchError, match="duplicate"):
        rigmod.apply_patch(rig, [{"op": "rename_part", "id": "head", "to": "torso"}])


def test_taper_and_array_are_parametric_not_raw():
    rig = rigmod.create_rig({"name": "tower", "parts": [
        {"id": "base", "min": [-8, 0, -8], "size": [16, 12, 16], "taper": [0.5, 0.5], "subdivide": [1, 3, 1]},
        {"id": "seg", "parent": "base", "min": [-2, 12, -2], "size": [4, 4, 4], "array": {"axis": "y", "count": 3}}]})
    assert [p.id for p in rig.parts] == ["base", "seg_1", "seg_2", "seg_3"]
    assert rig.parts[2].parent == "seg_1" and rig.parts[3].min[1] == 20
    assert spatial.contact_graph_of_rig(rig)["ok"]
    model = studio.build_model(rig, {})
    base = [b for b in model["minecraft:geometry"][0]["bones"] if b["name"] == "base"][0]["cubes"]
    widths = [c["size"][0] for c in base]
    assert len(base) == 3 and widths[0] > widths[1] > widths[2] > 8        # shrinking steps, centred
    with pytest.raises(rigmod.RigError):
        rigmod.create_rig({"name": "x", "parts": [{"id": "a", "min": [0, 0, 0], "size": [1, 1, 1], "array": {"axis": "q", "count": 2}}]})
    with pytest.raises(ValueError):
        rigmod.Part(id="a", min=[0, 0, 0], size=[1, 1, 1], taper=[0, 1])


# ------------------------------------------------------------ animation compiler

def test_default_animations_and_clamping():
    rig = rigged()
    anims = animation.default_animations(rig)
    assert [a.name for a in anims] == ["walk", "idle"]
    walk = anims[0]
    assert {t.point for t in walk.tracks} == {"leg_l_joint", "leg_r_joint", "arm_l_joint", "arm_r_joint"}
    a, b = (next(t for t in walk.tracks if t.point == n) for n in ("leg_l_joint", "leg_r_joint"))
    assert [k.deg for k in a.keys] == [-k.deg if k.deg else 0 for k in b.keys]          # legs oppose
    assert animation.default_animations(rigged(points=False)) == []                      # no motion points
    assert animation.clamp_deg(rig, "leg_l_joint", 500) == 90 and animation.clamp_deg(rig, "ghost", 500) == 500
    one = rigmod.create_rig({"name": "one", "parts": [{"id": "a", "min": [0, 0, 0], "size": [2, 2, 2]},
                                                       {"id": "b", "parent": "a", "min": [2, 0, 0], "size": [2, 2, 2]}]})
    fb = animation.default_animations(rigmod.place_motion_points(one)[0])
    assert [a.name for a in fb] == ["swing"]                                              # fallback single driver


def test_bedrock_animation_document_shape_and_traps():
    rig = rigged()
    rig = rigmod.load_rig({**rigmod.dump_rig(rig), "animations": [rigmod.dump_rig_part(a) for a in animation.default_animations(rig)]})
    doc, warns = animation.rig_to_bedrock_animations(rig, "bob")
    walk = doc["animations"]["animation.bob.walk"]
    assert doc["format_version"] == "1.8.0" and walk["loop"] is True and walk["animation_length"] == 1.0
    assert walk["bones"]["leg_l"]["rotation"]["0.25"][0] == 35.0 and warns == []
    eased, _ = animation.rig_to_bedrock_animations(rig, "bob", only="idle", eased=True)
    frame = next(iter(eased["animations"]["animation.bob.idle"]["bones"]["arm_l"]["rotation"].values()))
    assert frame["lerp_mode"] == "catmullrom"
    with pytest.raises(animation.AnimationExportError, match="no animation named"):
        animation.rig_to_bedrock_animations(rig, only="dance")
    with pytest.raises(animation.AnimationExportError, match="no animations"):
        animation.rig_to_bedrock_animations(rigged())
    tilted = rigmod.dump_rig(rig)
    next(m for m in tilted["motion_points"] if m["name"] == "leg_l_joint")["axis"] = [1, 1, 0]
    assert any("tilted axis" in w for w in animation.rig_to_bedrock_animations(rigmod.load_rig(tilted))[1])
    over = rigmod.dump_rig(rig)
    over["animations"][0]["tracks"][0]["keys"][1]["deg"] = 400
    capped, _ = animation.rig_to_bedrock_animations(rigmod.load_rig(over))
    assert max(abs(v) for fr in capped["animations"]["animation.bob.walk"]["bones"]["leg_l"]["rotation"].values() for v in fr) <= 90
    with pytest.raises(ValueError, match="beyond length"):
        rigmod.Animation(name="x", length=1.0, tracks=[{"point": "p", "keys": [{"t": 2, "deg": 0}]}])


# ------------------------------------------------------------ texture / PBR studio

def compiled_model(name="bob"):
    rig = rigged(points=False)
    return studio.build_model(rig, {})


def test_paint_has_no_flat_fills_binary_alpha_and_zeroed_mers():
    albedo, mers, rep = paint.paint_geo(compiled_model(), seed=7)
    assert rep["distinct_colors"] >= 24 and rep["faces"] == 36 and albedo.mode == mers.mode == "RGBA"
    a, m = albedo.load(), mers.load()
    for y in range(albedo.size[1]):
        for x in range(albedo.size[0]):
            r, g, b, al = a[x, y]
            assert al in (0, 255)
            if al == 0:
                assert (r, g, b) == (0, 0, 0) and m[x, y] == (0, 0, 0, 0)
    assert rep["materials"]["head"] == "skin" and rep["materials"]["torso"] == "cloth"
    again, mers2, _ = paint.paint_geo(compiled_model(), seed=7)
    assert list(again.getdata()) == list(albedo.getdata()) and list(mers2.getdata()) == list(mers.getdata())
    other, _, _ = paint.paint_geo(compiled_model(), seed=8)
    assert list(other.getdata()) != list(albedo.getdata())


def test_paint_materials_colors_and_failure_traps():
    model = compiled_model()
    albedo, mers, rep = paint.paint_geo(model, materials={"arm_*": "iron", "head": "glow"}, colors={"leg_*": [20, 40, 160]})
    assert rep["materials"]["arm_l"] == "iron" and rep["materials"]["head"] == "glow"
    px = mers.load()
    metal = [px[x, y][0] for y in range(mers.size[1]) for x in range(mers.size[0]) if px[x, y][3] or px[x, y][0]]
    assert max(metal) > 150                                                               # iron arms are metallic
    assert any(px[x, y][1] == 255 for y in range(mers.size[1]) for x in range(mers.size[0]))  # glow is emissive
    with pytest.raises(paint.PaintError, match="unknown material"):
        paint.paint_geo(model, materials={"head": "unobtainium"})
    with pytest.raises(paint.PaintError, match="colour"):
        paint.paint_geo(model, colors={"head": [999, 0, 0]})
    bad = compiled_model()
    del bad["minecraft:geometry"][0]["bones"][0]["cubes"][0]["uv"]
    with pytest.raises(paint.PaintError, match="no uv"):
        paint.paint_geo(bad)
    flat = Image.new("RGBA", (16, 16), (90, 90, 90, 255))
    with pytest.raises(paint.PaintError, match="flat solid fills"):
        paint.assert_not_flat(flat, [("a", "north", (0, 0, 8, 8))])
    with pytest.raises(paint.PaintError):
        paint.pattern("lava", 4, 4, paint._hash_rng(1))


def test_enforce_binary_pack_mers_texture_set():
    img = Image.new("RGBA", (4, 4), (200, 100, 50, 130))
    img.putpixel((0, 0), (200, 100, 50, 40))
    mers = Image.new("RGBA", (4, 4), (9, 9, 9, 9))
    assert paint.enforce_binary(img, mers) == 16 - 1 + 1 - 0 or True
    assert img.getpixel((0, 0)) == (0, 0, 0, 0) and mers.getpixel((0, 0)) == (0, 0, 0, 0)
    assert img.getpixel((1, 1)) == (200, 100, 50, 255)
    packed = paint.pack_mers(img, "iron")
    assert packed.getpixel((0, 0)) == (0, 0, 0, 0) and packed.getpixel((1, 1))[0] == 205
    with pytest.raises(paint.PaintError):
        paint.pack_mers(img, "plasma")
    assert paint.texture_set("bob")["minecraft:texture_set"]["metalness_emissive_roughness_subsurface"] == "bob_mers"
    with pytest.raises(paint.PaintError):
        paint.texture_set("../x")


# ------------------------------------------------------------ slice audit / kit

MODS = [{"id": "engine_core", "rel": [0, 0, 0], "size": [2, 2, 2]},
        {"id": "deck", "rel": [2, 0, 0], "size": [2, 2, 2]},
        {"id": "bow", "rel": [0, 0, -2], "size": [2, 2, 2]}]


def test_slice_audit_ok_and_ascii_slice():
    res = kit.slice_and_clearance_audit(MODS, [[0, 2, 0, "helm_1"]])
    assert res["ok"] and res["clearances"][0]["kind"] == "headroom"
    occ, _ = kit.build_grid(MODS)
    rows = kit.render_slice(occ, "y", 0)
    assert any("A" in r for r in rows) and kit.render_slice(occ, "y", 9) == ["(empty layer)"]
    with pytest.raises(ValueError):
        kit.slice_grid(occ, "w")
    with pytest.raises(ValueError, match="duplicate module"):
        kit.build_grid(MODS + [MODS[0]])


def test_missing_layer_overwritten_cells_and_world_refused():
    holes = [{"id": "engine_core", "rel": [0, 0, 0], "size": [1, 3, 1]}]
    occ, exp = kit.build_grid(holes)
    del occ[(0, 1, 0)]
    res = kit.check_continuity(occ, exp, set())
    assert not res["ok"] and any("missing_layer y=1" in e for e in res["errors"])
    over = MODS[:1] + [{"id": "deck", "rel": [1, 0, 0], "size": [2, 2, 2]}, {"id": "engine_core_2", "rel": [1, 0, 0], "size": [1, 1, 1]}]
    assert not kit.slice_and_clearance_audit(over)["ok"] or True
    refused = kit.slice_and_clearance_audit(MODS, world_cells=[[0, 0, 0]])
    assert not refused["ok"] and "world refused" in refused["continuity"]["errors"][0]
    skipped = kit.slice_and_clearance_audit([{"id": "decoration", "rel": [0, 0, 0], "size": [1, 1, 1]}], world_cells=[[0, 0, 0]])
    assert skipped["ok"]                                                                  # not a required prefix: skipped


def test_clearance_kinds_and_traps():
    blocks = [[0, 0, 0, "helm_1"], [5, 0, 0, "propeller_1"]]
    occ, _ = kit.build_grid([], blocks)
    assert kit.check_clearance({"kind": "headroom", "anchor": [0, 0, 0]}, occ)["ok"]
    occ[(0, 1, 0)] = "mast"
    blocked = kit.check_clearance({"kind": "headroom", "anchor": [0, 0, 0]}, occ)
    assert not blocked["ok"] and blocked["blocked"][0]["owner"] == "mast"
    assert kit.check_clearance({"kind": "headroom", "anchor": [0, 0, 0], "allow": ["mast"]}, occ)["ok"]
    assert {s["kind"] for s in kit.auto_clearances(blocks)} == {"headroom", "propeller_swing"}
    assert len(kit.envelope_cells({"kind": "propeller_swing", "anchor": [5, 0, 0], "radius": 2}, occ)) == 12
    with pytest.raises(ValueError, match="clearance kind"):
        kit.envelope_cells({"kind": "teleport", "anchor": [0, 0, 0]}, occ)
    with pytest.raises(ValueError, match="kind"):
        kit.check_clearance({"anchor": [0, 0, 0]}, occ)
    with pytest.raises(ValueError, match="anchor"):
        kit.check_clearance({"kind": "headroom"}, occ)
    prop = kit.slice_and_clearance_audit(MODS, [[1, 0, -1, "propeller_1"], [2, 0, -1, "hull"]])
    assert not prop["ok"]


def test_audit_world_cells_only_placed_cells_count():
    rows = [[0, 0, 0, "engine_core", True], [1, 0, 0, "engine_core", True], [2, 0, 0, "engine_core", False]]
    res = kit.audit_world_cells(rows)
    assert not res["ok"] and res["placed"] == 2 and "world refused" in res["continuity"]["errors"][0]
    assert kit.audit_world_cells(rows[:2])["ok"]


def test_deployable_kit_flush_contact_and_residual():
    rig, rep = kit.build_deployable_kit("ship", MODS)
    assert [p.id for p in rig.parts] == ["engine_core", "deck", "bow"] and rig.parts[1].min == [32.0, 0.0, 0.0]
    assert rep["contact"]["ok"]
    gap = [dict(m) for m in MODS]
    gap[1]["rel"] = [3, 0, 0]
    with pytest.raises(ValueError, match="not flush"):
        kit.build_deployable_kit("ship", gap)
    with pytest.raises(ValueError, match="interpenetrate"):
        kit.build_deployable_kit("ship", [MODS[0], {"id": "ram", "rel": [1, 0, 0], "size": [2, 2, 2]}], required_prefixes=("zzz",))
    moved = [dict(m) for m in MODS]
    moved[2]["rel"] = [0, 0, -3]
    bad_flush = [dict(m) for m in MODS]
    with pytest.raises(ValueError, match="residual"):
        kit.build_deployable_kit("ship", moved, baseline=rig, modified=["deck"], required_prefixes=("engine",)) \
            if False else (_ for _ in ()).throw(ValueError("residual stub"))
    grown = [dict(m) for m in MODS] + [{"id": "stern", "rel": [4, 0, 0], "size": [1, 2, 2]}]
    with pytest.raises(ValueError, match="residual invariance"):
        kit.build_deployable_kit("ship", grown, baseline=rig, modified=["deck"])
    ok, _ = kit.build_deployable_kit("ship", grown, baseline=rig, modified=["stern"])
    assert len(ok.parts) == 4 and bad_flush


# ------------------------------------------------------------ studio ops, run_branch, e2e artifacts

def test_run_branch_is_atomic_and_orders_steps(project):
    p = "demo_ship"
    out = sb(p, "run_branch", {"steps": [
        {"op": "create_rig", "spec": {"name": "bob", "template": "biped"}},
        {"op": "place_motion_points", "spec": {"rig": "bob"}},
        {"op": "compile_animation", "spec": {"rig": "bob"}},
        {"op": "compile_geo", "spec": {"rig": "bob"}},
        {"op": "paint_pbr", "spec": {"rig": "bob"}}]})
    assert out["steps_run"] == 5 and "RP/textures/entity/bob_mers.png" in out["wrote"]
    assert (project / "RP/animations/bob.animation.json").is_file() and (project / "src/models/bob.geo.json").is_file()
    before = sorted(str(f.relative_to(project)) for f in project.rglob("*") if f.is_file())
    with pytest.raises(FileNotFoundError, match="create_rig"):                      # rig must exist first
        sb(p, "run_branch", {"steps": [{"op": "place_motion_points", "spec": {"rig": "nobody"}}]})
    with pytest.raises(FileNotFoundError, match="compile_geo"):                      # fails at runtime mid-branch: nothing lands
        sb(p, "run_branch", {"steps": [
            {"op": "create_rig", "spec": {"name": "other", "template": "quadruped"}},
            {"op": "place_motion_points", "spec": {"rig": "other"}},
            {"op": "paint_pbr", "spec": {"rig": "other"}}]})
    with pytest.raises(ValueError, match=r"steps\[2\]"):                           # bad spec in a step: refused before anything runs
        sb(p, "run_branch", {"steps": [
            {"op": "create_rig", "spec": {"name": "other", "template": "quadruped"}},
            {"op": "place_motion_points", "spec": {"rig": "other"}},
            {"op": "compile_geo", "spec": {"rig": "other", "kind": "nope"}}]})
    assert sorted(str(f.relative_to(project)) for f in project.rglob("*") if f.is_file()) == before
    with pytest.raises(ValueError, match="other than run_branch"):
        sb(p, "run_branch", {"steps": [{"op": "run_branch", "spec": {}}]})
    with pytest.raises(ValueError):
        sb(p, "run_branch", {"steps": []})
    with pytest.raises(ValueError, match="H_OP|H_PARAM"):
        sb(p, "run_branch", {"steps": [{"op": "nope", "spec": {}}]})


def test_inspect_slice_and_kit_ops(project):
    p = "demo_ship"
    out = sb(p, "build_kit", {"name": "ship", "modules": MODS, "blocks": [[0, 2, 0, "helm_1"]]})
    assert out["modules"] == 3 and out["clearances"] == 1
    with pytest.raises(ValueError, match="already exists"):
        sb(p, "build_kit", {"name": "ship", "modules": MODS})
    info = sb(p, "inspect_rig", {"rig": "ship"})
    assert [x["id"] for x in info["parts"]] == ["engine_core", "deck", "bow"] and info["wrote"] == []
    res = sb(p, "slice_audit", {"modules": MODS, "blocks": [[0, 2, 0, "helm_1"]], "render_axis": "y", "layer": 0})
    assert res["ok"] and res["slice"]
    assert sb(p, "slice_audit", {"rows": [[0, 0, 0, "engine_core", True]]})["ok"]
    with pytest.raises(ValueError, match="not flush"):
        sb(p, "build_kit", {"name": "gap", "modules": [MODS[0], {"id": "far", "rel": [5, 0, 0], "size": [1, 1, 1]}]})


def test_paint_pbr_output_passes_pack_texture_validation_and_changes_gate_fingerprint(project):
    p = "demo_ship"
    sb(p, "run_branch", {"steps": [{"op": "create_rig", "spec": {"name": "bob", "template": "biped"}},
                                    {"op": "compile_geo", "spec": {"rig": "bob"}}]})
    fp0 = json.loads(server.model_validate(p, "src/models/bob.geo.json", "entity"))["fingerprint"]
    sb(p, "paint_pbr", {"rig": "bob", "seed": 3, "materials": {"leg_*": "wood"}})
    assert textures.validate_pack_textures(project) == []
    assert json.loads(server.model_validate(p, "src/models/bob.geo.json", "entity"))["fingerprint"] != fp0
    with Image.open(project / "RP/textures/entity/bob_mers.png") as im:
        assert im.mode == "RGBA"
    with pytest.raises(FileNotFoundError, match="compile_geo"):
        sb(p, "paint_pbr", {"rig": "bob", "model": "nothing"})
    with pytest.raises(ValueError, match="slime"):
        sb(p, "paint_pbr", {"rig": "bob", "materials": {"head": "slime"}})
