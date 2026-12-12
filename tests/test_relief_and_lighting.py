"""Relief maps (_heightmap.png / _normal.png, normal XOR heightmap wiring) and lighting & shadow geometry checks."""
import json
from pathlib import Path

import pytest
from PIL import Image

from bedrock_forge_2 import lighting_geometry as lg, pbr_painter, server, sop, worker_manager


def _geo(tmp_path: Path) -> Path:
    bones = [
        {"name": "wall", "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0]}]},
        {"name": "pane", "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [32, 0]}]},
        {"name": "cage", "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 16]}]},
    ]
    geo = {"format_version": "1.12.0", "minecraft:geometry": [{"description": {"identifier": "geometry.relief", "texture_width": 64, "texture_height": 64}, "bones": bones}]}
    p = tmp_path / "relief.geo.json"
    p.write_text(json.dumps(geo), encoding="utf-8")
    return p


MATS = {"wall": "stone", "pane": "glass", "cage": "lantern_cage"}


def test_relief_maps_written_and_texture_set_wires_normal_only(tmp_path):
    rep = pbr_painter.paint_entity_pbr(_geo(tmp_path), tmp_path / "out", "relief", bone_materials=MATS)
    out = tmp_path / "out"
    h, n = Image.open(out / "relief_heightmap.png"), Image.open(out / "relief_normal.png")
    assert h.mode == "L" and n.mode == "RGB" and h.size == n.size == (64, 64)
    ts = json.loads((out / "relief.texture_set.json").read_text())["minecraft:texture_set"]
    assert ts == {"color": "relief", "metalness_emissive_roughness_subsurface": "relief_mers", "normal": "relief_normal"}
    assert "heightmap" not in ts                                   # Bedrock: normal XOR heightmap
    assert rep["relief"] == "normal" and len(rep["files"]) == 5
    # glass (box UV at 32,0; 8x8x8 -> 32x16 px) stays perfectly flat
    glass = [h.getpixel((x, y)) for x in range(34, 62) for y in range(9, 15)]
    assert set(glass) == {128}
    assert n.getpixel((45, 12)) == (128, 128, 255)
    # stone and the cage get real relief
    assert len({h.getpixel((x, y)) for x in range(0, 32) for y in range(0, 16)}) > 2
    cage = {h.getpixel((x, y)) for x in range(0, 32) for y in range(16, 32)}
    assert max(cage) - min(cage) > 40


def test_heightmap_and_none_relief_modes(tmp_path):
    pbr_painter.paint_entity_pbr(_geo(tmp_path), tmp_path / "hm", "r", bone_materials=MATS, relief="heightmap")
    ts = json.loads((tmp_path / "hm" / "r.texture_set.json").read_text())["minecraft:texture_set"]
    assert ts["heightmap"] == "r_heightmap" and "normal" not in ts
    rep = pbr_painter.paint_entity_pbr(_geo(tmp_path), tmp_path / "none", "r", bone_materials=MATS, relief="none")
    ts = json.loads((tmp_path / "none" / "r.texture_set.json").read_text())["minecraft:texture_set"]
    assert "normal" not in ts and "heightmap" not in ts
    assert not (tmp_path / "none" / "r_normal.png").exists() and not (tmp_path / "none" / "r_heightmap.png").exists()
    assert len(rep["files"]) == 3
    with pytest.raises(ValueError):
        pbr_painter.paint_entity_pbr(_geo(tmp_path), tmp_path / "bad", "r", relief="both")


def test_relief_depth_override_flattens_a_material(tmp_path):
    pbr_painter.paint_entity_pbr(_geo(tmp_path), tmp_path / "o", "r", bone_materials=MATS, relief_depth={"stone": 0.0})
    h = Image.open(tmp_path / "o" / "r_heightmap.png")
    assert {h.getpixel((x, y)) for x in range(0, 32) for y in range(0, 16)} == {128}


def test_sobel_normal_conventions_on_a_raised_square():
    h = Image.new("L", (12, 12), 0)
    for y in range(4, 8):
        for x in range(4, 8):
            h.putpixel((x, y), 255)
    dx, gl = pbr_painter.sobel_normal(h, convention="directx"), pbr_painter.sobel_normal(h, convention="opengl")
    assert dx.getpixel((0, 0)) == (128, 128, 255)                  # flat
    assert dx.getpixel((3, 5))[0] < 128                             # left slope faces -X
    assert dx.getpixel((8, 5))[0] > 128                             # right slope faces +X
    assert gl.getpixel((5, 3))[1] > 128 > dx.getpixel((5, 3))[1]    # top slope: OpenGL +Y, DirectX flips green
    assert dx.getpixel((5, 3))[0] == gl.getpixel((5, 3))[0]
    with pytest.raises(ValueError):
        pbr_painter.sobel_normal(h, convention="vulkan")


# ----------------------------------------------------------------------------- lighting & shadow geometry

def _cube(o, s):
    return {"origin": o, "size": s, "uv": [0, 0]}


SOLID_LANTERN = {"minecraft:geometry": [{"description": {"identifier": "geometry.lantern"}, "bones": [{"name": "body", "cubes": [
    _cube([-3, 0, -3], [6, 1, 6]), _cube([-2.5, 1, -2.5], [5, 5, 5]), _cube([-3, 6, -3], [6, 1, 6])]}]}]}
LATTICE_LANTERN = {"minecraft:geometry": [{"description": {"identifier": "geometry.lantern"}, "bones": [{"name": "cage", "cubes": [
    _cube([-3, 0, -3], [6, 1, 6]), _cube([-1, 1, -1], [2, 3, 2]), _cube([-3, 1, -3], [0.5, 5, 0.5]), _cube([2.5, 1, 2.5], [0.5, 5, 0.5]),
    _cube([-0.25, 1, -3], [0.5, 5, 0.5]), _cube([-3, 6, -3], [6, 1, 6]), _cube([-2, 7, -2], [4, 2, 4])]}]}]}


def _block(ident, emission=10, damp=0, ao=0.0, geometry="geometry.lantern", perms=()):
    inst = {"texture": "t"} if ao is None else {"texture": "t", "ambient_occlusion": ao}
    return {"format_version": "1.21.90", "minecraft:block": {"description": {"identifier": ident}, "components": {
        "minecraft:geometry": geometry, "minecraft:material_instances": {"*": inst},
        "minecraft:light_emission": emission, "minecraft:light_dampening": damp},
        "permutations": [{"condition": "1", "components": {"minecraft:light_emission": e}} for e in perms]}}


LL = {"minecraft:local_light_settings": {"x:lantern": {"light_color": "#ffffff", "light_type": "point_light"},
                                         "x:lamp": {"light_color": [255, 200, 100], "light_type": "point_light"}}}


def test_open_lattice_lantern_passes_and_solid_core_fails():
    assert lg.check_light_block(_block("x:lantern"), LATTICE_LANTERN, LL) == {"errors": [], "warnings": []}
    bad = lg.check_light_block(_block("x:lantern"), SOLID_LANTERN, LL)
    assert any("solid core" in e for e in bad["errors"])


@pytest.mark.parametrize("kw,needle", [
    ({"damp": 15}, "light_dampening must be 0"),
    ({"ao": None}, "ambient_occlusion 0.0"),
    ({"ao": 1.0}, "ambient_occlusion 0.0"),
    ({"ao": True}, "ambient_occlusion 0.0"),
    ({"geometry": "minecraft:geometry.full_block"}, "full_block"),
])
def test_fixture_rules_fail_loudly(kw, needle):
    errs = lg.check_light_block(_block("x:lantern", **kw), LATTICE_LANTERN, LL)["errors"]
    assert any(needle in e for e in errs), errs


def test_anti_bleed_warns_above_11_including_permutations():
    assert lg.check_light_block(_block("x:lamp", emission=10, geometry="geometry.lamp", ao=None), None, LL)["warnings"] == []
    for b in (_block("x:lamp", emission=15, geometry="geometry.lamp", ao=None), _block("x:lamp", emission=9, perms=(9, 12), geometry="geometry.lamp", ao=None)):
        w = lg.check_light_block(b, None, LL)["warnings"]
        assert len(w) == 1 and "anti-bleed" in w[0] and "8-11" in w[0]


def test_ordinary_blocks_are_ignored():
    assert lg.check_light_block(_block("x:stone_brick", emission=15, damp=15, ao=None, geometry="geometry.brick"), None, LL) == {"errors": [], "warnings": []}


def test_model_validate_runs_lighting_checks_with_block_file(project):
    (project / "src" / "models" / "lantern.geo.json").write_text(json.dumps(SOLID_LANTERN))
    (project / "BP" / "blocks").mkdir(parents=True, exist_ok=True)
    (project / "BP" / "blocks" / "lantern.json").write_text(json.dumps(_block("x:lantern", emission=15)))
    (project / "RP" / "local_lighting").mkdir(parents=True, exist_ok=True)
    (project / "RP" / "local_lighting" / "local_lighting.json").write_text(json.dumps(LL))
    rep = json.loads(server.model_validate("demo_ship", "src/models/lantern.geo.json", "block",
                                           block_file="BP/blocks/lantern.json",
                                           local_lighting_file="RP/local_lighting/local_lighting.json"))
    assert rep["ok"] is False
    assert any(e.startswith("lighting:") and "solid core" in e for e in rep["errors"])
    assert any(w.startswith("lighting:") and "anti-bleed" in w for w in rep["warnings"])
    plain = json.loads(server.model_validate("demo_ship", "src/models/lantern.geo.json", "block"))
    assert not any(e.startswith("lighting:") for e in plain["errors"])


def test_sop_and_forge_guide_carry_the_lighting_rules(monkeypatch):
    body = sop.load()["vibrant_visuals"]
    for needle in ("open-lattice", "anti-bleed", "two-block", "flicker", "two-layer", "light shaft", "normal", "heightmap"):
        assert needle.lower() in body.lower(), needle
    rules = sop.load()["negative_rules"]
    assert any("normal" in r and "heightmap" in r for r in rules)
    assert any("light_emission" in r for r in rules)
    monkeypatch.setattr(server, "_rag2_search", lambda *a, **k: [])
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, keep_alive=False, **kw: "plan")
    data = json.loads(server.forge_guide(task="lantern lighting"))
    assert data["lighting_geometry_rules"] == lg.RULES
