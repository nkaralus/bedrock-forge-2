import copy

from PIL import Image

from bedrock_forge_2 import geometry, render


def test_valid_block_passes(block):
    r = geometry.validate(block, "block")
    assert r.ok and r.cubes == 6 and r.bounds == {"w": 16, "h": 12, "d": 16}


def test_bounds_uv_overlap_and_floating_are_errors(block):
    big = copy.deepcopy(block)
    big["minecraft:geometry"][0]["bones"][0]["cubes"][0]["size"] = [40, 8, 16]
    assert any("exceed 30" in e for e in geometry.validate(big, "block").errors)
    assert geometry.validate(big, "entity").ok or "UV" in " ".join(geometry.validate(big, "entity").errors)

    ov = copy.deepcopy(block)
    ov["minecraft:geometry"][0]["bones"][0]["cubes"][2]["uv"] = [64, 0]
    assert any("overlap" in e for e in geometry.validate(ov).errors)

    fl = copy.deepcopy(block)
    fl["minecraft:geometry"][0]["bones"][0]["cubes"][5]["origin"] = [30, 40, 30]
    assert any("floating" in e for e in geometry.validate(fl, "entity").errors)


def test_bad_structure_reports_not_crashes():
    assert not geometry.validate({}).ok
    assert not geometry.validate({"minecraft:geometry": [{"description": {}, "bones": [{"cubes": [{}]}]}]}).ok


def test_render_sheet_is_2x2_with_bbox(block, tmp_path):
    info = render.render_sheet(block, tmp_path / "s.png")
    assert info["bbox"] == {"w": 16, "h": 12, "d": 16} and len(info["views"]) == 4
    assert Image.open(tmp_path / "s.png").size == (640, 640)
