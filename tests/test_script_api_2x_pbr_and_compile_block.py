"""Script API 2.10.0 / server-ui 2.2.0 / engine [1, 26, 50] project path, the RP pbr capability flag, the 1.x legacy profile,
and studio_build op compile_block."""
import json

import pytest
from PIL import Image

from bedrock_forge_2 import api_profile, pack, preflight, server, studio, textures, test_manual as tm


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def manifest(env, name, side):
    return json.loads((env / "projects" / name / side / "manifest.json").read_text())


# ------------------------------------------------------------------ script API profile
def test_default_project_emits_2x_dependencies_and_engine(env):
    server.project_init("two_x", "Two X", telemetry=True)
    bp, rp = manifest(env, "two_x", "BP"), manifest(env, "two_x", "RP")
    assert {"module_name": "@minecraft/server", "version": "2.10.0"} in bp["dependencies"]
    assert {"module_name": "@minecraft/server-ui", "version": "2.2.0"} in bp["dependencies"]
    assert bp["header"]["min_engine_version"] == rp["header"]["min_engine_version"] == [1, 26, 50]
    assert pack.MANIFEST_ENGINE == [1, 26, 50]
    assert preflight.check_script_versions(env / "projects" / "two_x") == []   # server 2.10.0 needs engine >= 1.26.50: satisfied
    assert preflight.API_MIN_ENGINE[("@minecraft/server", "2.10.0")] == (1, 26, 50) and preflight.API_MIN_ENGINE[("@minecraft/server-ui", "2.2.0")] == (1, 26, 50)


def test_plain_project_without_telemetry_still_gets_the_2x_engine_but_no_script_module(env):
    server.project_init("plain_two")
    bp = manifest(env, "plain_two", "BP")
    assert bp["header"]["min_engine_version"] == [1, 26, 50]
    assert not any(m["type"] == "script" for m in bp["modules"]) and "capabilities" not in manifest(env, "plain_two", "RP")


def test_legacy_profile_is_still_selectable_and_unchanged(env):
    server.project_init("legacy_one", telemetry=True, script_api="1.13.0")
    bp = manifest(env, "legacy_one", "BP")
    assert {"module_name": "@minecraft/server", "version": "1.13.0"} in bp["dependencies"]
    assert {"module_name": "@minecraft/server-ui", "version": "1.3.0"} in bp["dependencies"]
    assert bp["header"]["min_engine_version"] == [1, 21, 30] == manifest(env, "legacy_one", "RP")["header"]["min_engine_version"]


def test_unknown_script_api_is_refused():
    with pytest.raises(ValueError):
        api_profile.profile("3.0.0")


def test_existing_1x_manifest_keeps_its_line_when_scripting_is_re_ensured(env):
    server.project_init("keep_legacy", telemetry=True, script_api="1.13.0")
    bp = manifest(env, "keep_legacy", "BP")
    again = tm.ensure_scripting(bp, "00000000-0000-0000-0000-000000000001")
    assert again == bp   # idempotent: no 2.x dependency or engine bump is mixed into a 1.x project
    assert api_profile.profile_for_manifest(bp)["server"] == "1.13.0"
    fresh = tm.ensure_scripting(pack.manifests("x", "X")["BP/manifest.json"], "00000000-0000-0000-0000-000000000002")
    assert {"module_name": "@minecraft/server", "version": "2.10.0"} in fresh["dependencies"] and fresh["header"]["min_engine_version"] == [1, 26, 50]


def test_manual_script_is_2x_safe(env):
    server.project_init("js_check", telemetry=True)
    js = (env / "projects" / "js_check" / "BP" / "scripts" / "forge_manual.js").read_text()
    assert "1.13.0" not in js and "1.3.0" not in js
    assert js.count(".catch(formFailed)") == 3 and js.count(".show(") == 3   # every form show() is guarded
    tel = (env / "projects" / "js_check" / "BP" / "scripts" / "forge_telemetry.js").read_text()
    assert "worldInitialize" not in tel and "worldInitialize" not in js and "-beta" not in tel + js


# ------------------------------------------------------------------ pbr capability
def test_pbr_flag_adds_the_capability_to_the_rp_only(env):
    server.project_init("pbr_on", pbr=True)
    assert manifest(env, "pbr_on", "RP")["capabilities"] == ["pbr"]
    assert "capabilities" not in manifest(env, "pbr_on", "BP")


def test_project_init_and_manifests_never_write_global_lighting_fog_or_sky(env):
    server.project_init("quiet", telemetry=True, pbr=True)
    root = env / "projects" / "quiet"
    files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    assert not [f for f in files if any(k in f for k in ("lighting", "fog", "sky", "pbr/global", "color_grading", "atmospheric"))]
    assert set(pack.manifests("a", "A", pbr=True)) == {"RP/manifest.json", "BP/manifest.json"}


# ------------------------------------------------------------------ compile_block
@pytest.fixture
def proj(env):
    server.project_init("blk_pack", "Blk Pack", telemetry=True, pbr=True)
    return env / "projects" / "blk_pack"


def test_compile_block_writes_block_lang_texture_and_registers_terrain(proj):
    out = sb("blk_pack", "compile_block", {"id": "cora_nav_pad", "name": "Cora Nav-Pad", "namespace": "airship2"})
    assert out["identifier"] == "airship2:cora_nav_pad" and out["format_version"] == "1.26.50" and out["pbr"] is False
    doc = json.loads((proj / "BP/blocks/cora_nav_pad.json").read_text())
    assert doc["format_version"] == "1.26.50"
    d = doc["minecraft:block"]
    assert d["description"] == {"identifier": "airship2:cora_nav_pad", "menu_category": {"category": "construction"}}
    assert d["components"]["minecraft:display_name"] == "tile.airship2:cora_nav_pad.name"
    assert d["components"]["minecraft:material_instances"]["*"] == {"texture": "airship2_cora_nav_pad", "render_method": "opaque"}
    assert d["components"]["minecraft:geometry"] == {"identifier": "minecraft:geometry.full_block"}
    assert "tile.airship2:cora_nav_pad.name=Cora Nav-Pad" in (proj / "RP/texts/en_US.lang").read_text().splitlines()
    tt = json.loads((proj / "RP/textures/terrain_texture.json").read_text())
    assert tt["texture_data"]["airship2_cora_nav_pad"] == {"textures": "textures/blocks/airship2_cora_nav_pad"}
    with Image.open(proj / "RP/textures/blocks/airship2_cora_nav_pad.png") as im:
        im = im.convert("RGBA")
        assert im.size == (16, 16) and {p[3] for p in im.getdata()} == {255} and len({p[:3] for p in im.getdata()}) > 20   # opaque and not a flat fill


def test_compile_block_is_deterministic_and_keeps_an_existing_texture(proj):
    sb("blk_pack", "compile_block", {"id": "a_block", "namespace": "airship2"})
    first = (proj / "RP/textures/blocks/airship2_a_block.png").read_bytes()
    sb("blk_pack", "compile_block", {"id": "a_block", "namespace": "airship2", "overwrite": True})
    assert (proj / "RP/textures/blocks/airship2_a_block.png").read_bytes() == first
    (proj / "RP/textures/blocks/airship2_a_block.png").write_bytes(b"\x89PNG-hand-painted")   # an artist's texture is never replaced
    sb("blk_pack", "compile_block", {"id": "a_block", "namespace": "airship2", "overwrite": True})
    assert (proj / "RP/textures/blocks/airship2_a_block.png").read_bytes() == b"\x89PNG-hand-painted"


def test_compile_block_refuses_bad_input_and_does_not_clobber(proj):
    sb("blk_pack", "compile_block", {"id": "one", "namespace": "airship2"})
    bad = [{"id": "one", "namespace": "airship2"},                        # exists, no overwrite
           {"id": "Bad Name"}, {"id": "two", "namespace": "minecraft"}, {"id": "two", "namespace": "Bad-NS"},
           {"id": "two", "category": "weapons"}, {"id": "two", "geometry": "../evil"}, {"id": "two", "texture": "Has Space"},
           {"id": "two", "pbr": True, "emissive": 161}, {"id": "two", "emissive": -1}, {"id": "two", "color": [1, 2]},
           {"id": "two", "format_version": "latest"}, {"id": "two", "render_method": "glow"}, {"id": "two", "destroy_seconds": True},
           {"id": "two", "source": "../outside.png"}, {"id": "two", "source": "nope.png"}]
    for spec in bad:
        with pytest.raises(Exception):
            server.studio_build("compile_block", spec, "blk_pack")
    assert not (proj / "BP/blocks/two.json").exists()


def test_compile_block_pbr_writes_mers_and_texture_set_with_the_emissive_ceiling(proj):
    sb("blk_pack", "compile_block", {"id": "kiln", "namespace": "airship2", "pbr": True, "metalness": 40, "roughness": 200, "emissive": 150, "light_emission": 3, "category": "equipment", "group": "itemGroup.name.stone"})
    ts = json.loads((proj / "RP/textures/blocks/airship2_kiln.texture_set.json").read_text())
    assert ts == {"format_version": "1.21.30", "minecraft:texture_set": {"color": "airship2_kiln", "metalness_emissive_roughness_subsurface": "airship2_kiln_mers"}}
    with Image.open(proj / "RP/textures/blocks/airship2_kiln_mers.png") as im:
        px = list(im.convert("RGBA").getdata())
    assert im.size == (16, 16) and max(p[1] for p in px) == 150 and sum(1 for p in px if p[1]) == 16 and {p[0] for p in px} == {40} and {p[2] for p in px} == {200}
    d = json.loads((proj / "BP/blocks/kiln.json").read_text())["minecraft:block"]
    assert d["components"]["minecraft:light_emission"] == 3 and d["description"]["menu_category"] == {"category": "equipment", "group": "itemGroup.name.stone"}
    assert textures.validate_pack_textures(proj) == []


def test_compiled_blocks_pass_preflight_lang_texture_and_menu_checks_and_join_the_test_manual(proj):
    sb("blk_pack", "compile_block", {"id": "cora_nav_pad", "name": "Cora Nav-Pad", "namespace": "airship2", "pbr": True, "emissive": 130})
    sb("blk_pack", "compile_block", {"id": "bog_iron_kiln", "name": "Bog Iron Kiln", "namespace": "airship2"})
    errs = preflight.check_lang(proj) + preflight.check_textures(proj) + preflight.check_menu_category(proj) + preflight.check_texture_sets(proj)
    assert errs == []
    names = sorted(p.name for p in (proj / "BP/blocks").glob("*.json"))
    assert names == ["bog_iron_kiln.json", "cora_nav_pad.json"]


def test_compile_block_in_a_branch_and_targets_are_exact(proj):
    assert studio.targets("compile_block", {"id": "x1", "namespace": "airship2"}) == ["BP/blocks/x1.json", "RP/textures/blocks/airship2_x1.png", "RP/textures/terrain_texture.json", "RP/texts/en_US.lang"]
    assert studio.targets("compile_block", {"id": "x1", "pbr": True, "texture": "tex_x1"})[-2:] == ["RP/textures/blocks/tex_x1_mers.png", "RP/textures/blocks/tex_x1.texture_set.json"]
    out = sb("blk_pack", "run_branch", {"steps": [{"op": "compile_block", "spec": {"id": "br_a", "namespace": "airship2"}}, {"op": "compile_block", "spec": {"id": "br_b", "namespace": "airship2"}}]})
    assert out["steps_run"] == 2
    lang = (proj / "RP/texts/en_US.lang").read_text()
    assert "tile.airship2:br_a.name=" in lang and "tile.airship2:br_b.name=" in lang
    tt = json.loads((proj / "RP/textures/terrain_texture.json").read_text())["texture_data"]
    assert {"airship2_br_a", "airship2_br_b"} <= set(tt)
