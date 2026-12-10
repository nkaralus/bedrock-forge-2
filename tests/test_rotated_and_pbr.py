import json
from pathlib import Path

from PIL import Image

from bedrock_forge_2 import geometry, render, textures


def _make_model(bones: list) -> dict:
    return {
        "format_version": "1.12.0",
        "minecraft:geometry": [
            {
                "description": {
                    "identifier": "geometry.skyforge.test_rot",
                    "texture_width": 64,
                    "texture_height": 64,
                },
                "bones": bones,
            }
        ],
    }


def test_rotated_cubes_connect_and_detach(tmp_path: Path) -> None:
    # Base cube at [0..4, 0..2, 0..4]; strut at [0..2, 6..10, 0..2] rotated -90 deg around [0, 4, 0]
    # moves into y=[2..4], touching the base!
    connected = _make_model([
        {"name": "base", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 2, 4], "uv": [0, 0]}]},
        {"name": "arm", "parent": "base", "pivot": [0, 4, 0], "rotation": [0, 0, -90],
         "cubes": [{"origin": [0, 4, 0], "size": [2, 4, 2], "uv": [0, 10]}]},
    ])
    rep_ok = geometry.validate(connected, "entity")
    assert rep_ok.ok, rep_ok.errors

    # Rotate +90 deg around [0, 4, 0] -> moves away from base, floating!
    detached = _make_model([
        {"name": "base", "pivot": [0, 0, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 2, 4], "uv": [0, 0]}]},
        {"name": "arm", "parent": "base", "pivot": [0, 4, 0], "rotation": [0, 0, 90],
         "cubes": [{"origin": [0, 6, 0], "size": [2, 4, 2], "uv": [0, 10]}]},
    ])
    rep_bad = geometry.validate(detached, "entity")
    assert not rep_bad.ok
    assert any("floating" in e for e in rep_bad.errors)

    sheet_path = tmp_path / "rot_sheet.png"
    res = render.render_sheet(connected, sheet_path)
    assert sheet_path.is_file()
    assert "ISO (3/4 view)" in res["views"]


def test_pbr_texture_set_and_binary_alpha(tmp_path: Path) -> None:
    tex_dir = tmp_path / "RP" / "textures" / "blocks"
    tex_dir.mkdir(parents=True)

    # Valid binary-alpha color + 4-channel RGBA _mers.png
    Image.new("RGBA", (16, 16), (200, 120, 40, 255)).save(tex_dir / "brass.png")
    Image.new("RGBA", (16, 16), (255, 0, 64, 0)).save(tex_dir / "brass_mers.png")
    (tex_dir / "brass.texture_set.json").write_text(json.dumps({
        "format_version": "1.21.30",
        "minecraft:texture_set": {
            "color": "brass",
            "metalness_emissive_roughness_subsurface": "brass_mers",
        },
    }), encoding="utf-8")

    assert textures.validate_pack_textures(tmp_path) == []
    fp1 = textures.texture_fingerprint(tmp_path)
    assert len(fp1) == 16

    # Dirty partial alpha (128) -> must fail 1.21.30 binary-alpha rule
    Image.new("RGBA", (16, 16), (200, 120, 40, 128)).save(tex_dir / "brass.png")
    errs_alpha = textures.validate_pack_textures(tmp_path)
    assert any("binary-alpha" in e for e in errs_alpha)
    assert textures.texture_fingerprint(tmp_path) != fp1

    # Restore clean alpha, test mismatched dimensions
    Image.new("RGBA", (16, 16), (200, 120, 40, 255)).save(tex_dir / "brass.png")
    Image.new("RGBA", (32, 32), (255, 0, 64, 0)).save(tex_dir / "brass_mers.png")
    errs_dim = textures.validate_pack_textures(tmp_path)
    assert any("mismatched texture dimensions" in e for e in errs_dim)

    # Missing MERS map
    (tex_dir / "brass_mers.png").unlink()
    errs_missing = textures.validate_pack_textures(tmp_path)
    assert any("missing 'metalness_emissive_roughness_subsurface'" in e for e in errs_missing)
