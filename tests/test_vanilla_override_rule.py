"""NEVER override vanilla texture sets without a shipped color texture."""
import json
from PIL import Image
from bedrock_forge_2 import sop, textures


def _set(root, color_png):
    d = root / "RP" / "textures" / "blocks"
    d.mkdir(parents=True)
    (d / "tuff.texture_set.json").write_text(json.dumps({"format_version": "1.21.30", "minecraft:texture_set": {
        "color": "tuff", "metalness_emissive_roughness_subsurface": "tuff_mers"}}))
    Image.new("RGBA", (16, 16), (0, 0, 0, 0)).save(d / "tuff_mers.png")
    if color_png:
        Image.new("RGBA", (16, 16), (90, 90, 90, 255)).save(d / "tuff.png")


def test_override_without_color_is_refused(tmp_path):
    _set(tmp_path, False)
    errs = textures.validate_pack_textures(tmp_path)
    assert any("missing 'color' texture" in e and "NEVER override vanilla" in e for e in errs)


def test_set_with_shipped_color_passes(tmp_path):
    _set(tmp_path, True)
    assert not [e for e in textures.validate_pack_textures(tmp_path) if "color" in e]


def test_rule_in_sop():
    assert "NEVER override vanilla `.texture_set.json` files without a shipped" in open(sop.__file__.replace("src/bedrock_forge_2/sop.py", "SOP.md").replace("src\\bedrock_forge_2\\sop.py", "SOP.md"), encoding="utf-8").read()
