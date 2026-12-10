"""paint_pbr texture_set format, studio_build compile_entity and the package_pack preflight rules that guard both."""
import json

import pytest

from bedrock_forge_2 import entity_wiring as ew, paint, preflight, server


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def build_mob(project="demo_ship", name="bob"):
    sb(project, "create_rig", {"name": name, "template": "biped", "overwrite": True})
    sb(project, "place_motion_points", {"rig": name})
    sb(project, "compile_animation", {"rig": name})
    sb(project, "compile_geo", {"rig": name, "kind": "entity", "identifier": f"geometry.{name}"})
    sb(project, "paint_pbr", {"rig": name})


# ------------------------------------------------------------------ paint_pbr texture_set

def test_texture_set_with_mers_uses_1_21_30(project):
    assert paint.texture_set("x")["format_version"] == "1.21.30"
    build_mob()
    ts = json.loads((project / "RP/textures/entity/bob.texture_set.json").read_text())
    assert ts["format_version"] == "1.21.30" and "metalness_emissive_roughness_subsurface" in ts["minecraft:texture_set"]
    assert preflight.check_texture_sets(project) == []


# ------------------------------------------------------------------ compile_entity

def test_compile_entity_writes_valid_wiring_and_is_deterministic(project):
    build_mob()
    out = sb("demo_ship", "compile_entity", {"rig": "bob", "identifier": "forge:bob", "display_name": "Bob the Bold"})
    assert out["geometry"] == "geometry.bob" and out["material"] == "entity_alphatest" and out["animations"] == ["idle", "walk"]
    bp = json.loads((project / "BP/entities/bob.json").read_text())
    assert bp["minecraft:entity"]["description"]["identifier"] == "forge:bob" and bp["minecraft:entity"]["description"]["is_spawnable"] is True
    cl = json.loads((project / "RP/entity/bob.entity.json").read_text())["minecraft:client_entity"]["description"]
    assert cl["materials"] == {"default": "entity_alphatest"} and cl["geometry"] == {"default": "geometry.bob"}
    assert cl["textures"] == {"default": "textures/entity/bob"} and cl["render_controllers"] == ["controller.render.default"]
    assert cl["animations"]["walk"] == "animation.bob.walk" and (project / "RP/textures/entity/bob.png").is_file()
    lang = (project / "RP/texts/en_US.lang").read_text()
    assert "entity.forge:bob.name=Bob the Bold" in lang and "item.spawn_egg.entity.forge:bob.name=Spawn Bob the Bold" in lang
    assert json.loads((project / "RP/texts/languages.json").read_text()) == ["en_US"]
    before = {p: (project / p).read_bytes() for p in ("BP/entities/bob.json", "RP/entity/bob.entity.json", "RP/texts/en_US.lang")}
    sb("demo_ship", "compile_entity", {"rig": "bob", "identifier": "forge:bob", "display_name": "Bob the Bold"})
    assert before == {p: (project / p).read_bytes() for p in before}                       # idempotent, lang not duplicated
    assert preflight.check_lang(project) == [] and preflight.check_textures(project) == [] and preflight.check_client_entities(project) == []


def test_compile_entity_merges_lang_and_keeps_other_lines(project):
    build_mob()
    (project / "RP/texts").mkdir(parents=True)
    (project / "RP/texts/en_US.lang").write_text("## my pack\nitem.other=Other\nentity.forge:bob.name=old\n")
    sb("demo_ship", "compile_entity", {"rig": "bob", "identifier": "forge:bob"})
    lang = (project / "RP/texts/en_US.lang").read_text()
    assert "## my pack" in lang and "item.other=Other" in lang and sum(l.startswith("entity.forge:bob.name=") for l in lang.splitlines()) == 1 and "=old" not in lang


def test_compile_entity_failure_traps(project):
    sb("demo_ship", "create_rig", {"name": "bob", "template": "biped"})
    with pytest.raises(Exception):
        sb("demo_ship", "compile_entity", {"rig": "bob"})                       # no compiled model
    build_mob()
    for bad in ({"identifier": "minecraft:bob"}, {"identifier": "bob"}, {"identifier": "Forge:Bob"}, {"material": "entity_alpha"},
                {"egg_base": "red"}, {"unknown": 1}):
        with pytest.raises(Exception):
            sb("demo_ship", "compile_entity", {"rig": "bob", **bad})
    assert not (project / "BP/entities/bob.json").exists()                       # nothing written by failed calls


def test_compile_entity_needs_the_painted_texture(project):
    sb("demo_ship", "create_rig", {"name": "bob", "template": "biped"})
    sb("demo_ship", "compile_geo", {"rig": "bob", "kind": "entity"})
    with pytest.raises(Exception, match="paint_pbr"):
        sb("demo_ship", "compile_entity", {"rig": "bob"})


def test_compile_entity_runs_inside_run_branch(project):
    out = sb("demo_ship", "run_branch", {"steps": [{"op": "create_rig", "spec": {"name": "bob", "template": "biped"}},
                                                   {"op": "compile_geo", "spec": {"rig": "bob", "kind": "entity"}},
                                                   {"op": "paint_pbr", "spec": {"rig": "bob"}},
                                                   {"op": "compile_entity", "spec": {"rig": "bob"}}]})
    assert out["steps_run"] == 4 and (project / "RP/entity/bob.entity.json").is_file()


def test_mcp_tool_signature_accepts_every_op():
    import asyncio
    from bedrock_forge_2 import studio
    tool = {t.name: t for t in asyncio.run(server.mcp.list_tools())}["studio_build"]
    allowed = set(tool.input_schema["properties"]["op"]["enum"])
    assert set(studio.OPS) <= allowed, set(studio.OPS) - allowed


# ------------------------------------------------------------------ package_pack preflight

def _w(root, rel, doc):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc))


def test_preflight_rejects_old_mers4_texture_set(tmp_path):
    _w(tmp_path, "RP/textures/entity/a.texture_set.json", {"format_version": "1.16.100",
       "minecraft:texture_set": {"color": "a", "metalness_emissive_roughness_subsurface": "a_mers"}})
    _w(tmp_path, "RP/textures/entity/b.texture_set.json", {"minecraft:texture_set": {"color": "b", "metalness_emissive_roughness_subsurface": "b_mers"}})
    _w(tmp_path, "RP/textures/entity/c.texture_set.json", {"format_version": "1.16.100", "minecraft:texture_set": {"color": "c", "metalness_emissive_roughness": "c_mer"}})
    _w(tmp_path, "RP/textures/entity/d.texture_set.json", {"format_version": "1.21.30", "minecraft:texture_set": {"color": "d", "metalness_emissive_roughness_subsurface": "d_mers"}})
    errs = preflight.check_texture_sets(tmp_path)
    assert len(errs) == 2 and "a.texture_set.json" in errs[0] and "b.texture_set.json" in errs[1] and "1.21.30" in errs[0]


def _client(root, name, materials, controllers=("controller.render.default",)):
    desc = {"identifier": f"forge:{name}", "textures": {"default": "textures/x"}, "geometry": {"default": "geometry.x"},
            "render_controllers": list(controllers)}
    if materials is not None:
        desc["materials"] = materials
    _w(root, f"RP/entity/{name}.entity.json", {"format_version": "1.10.0", "minecraft:client_entity": {"description": desc}})


def test_preflight_rejects_client_entity_material_mistakes(tmp_path):
    _client(tmp_path, "ok", {"default": "entity_alphatest"})
    assert preflight.check_client_entities(tmp_path) == []
    _client(tmp_path, "nomat", None)
    _client(tmp_path, "nodefault", {"body": "entity_alphatest"})
    _client(tmp_path, "alpha", {"default": "entity_alpha"})
    _client(tmp_path, "other_ctrl", None, controllers=("controller.render.zombie",))
    errs = preflight.check_client_entities(tmp_path)
    assert any("nomat" in e and "materials.default" in e for e in errs)
    assert any("nodefault" in e and "materials.default" in e for e in errs)
    assert any("alpha.entity.json" in e and "unknown material 'entity_alpha'" in e for e in errs)
    assert not any("other_ctrl" in e or "ok.entity" in e for e in errs) and len(errs) == 3


def test_preflight_accepts_project_defined_material(tmp_path):
    _w(tmp_path, "RP/materials/entity.material", {"materials": {"version": "1.0.0", "my_glow:entity_alphatest": {}}})
    _client(tmp_path, "glow", {"default": "my_glow"})
    assert preflight.check_client_entities(tmp_path) == []


def test_package_pack_refuses_stale_texture_set(project, rag2=None):
    build_mob()
    ts = project / "RP/textures/entity/bob.texture_set.json"
    d = json.loads(ts.read_text())
    d["format_version"] = "1.16.100"
    ts.write_text(json.dumps(d))
    errs = preflight.run_preflight(project)
    assert any("1.21.30" in e for e in errs)


def test_wiring_helpers():
    assert ew.title("forge_warden") == "Forge Warden"
    assert ew.merge_lang("", {"a": "b"}) == "a=b\n"
    with pytest.raises(ew.EntityError):
        ew.check_identifier("minecraft:x")
