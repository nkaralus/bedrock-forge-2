"""check_mers_zero_under_transparent and check_particle_vapor, ported from Forge 1 (Pillow only)."""
import math

import pytest
from PIL import Image

from bedrock_forge_2 import textures as T


def _puff(size=16, white=255, peak=255, rim=0, clip=False):
    img = Image.new("RGBA", (size, size), (white, white, white, 0))
    c, half = (size - 1) / 2.0, size / 2.0
    for y in range(size):
        for x in range(size):
            r = math.hypot(x - c, y - c) / half
            a = 0 if r >= 1.0 else int(peak * (1.0 - r) ** 1.2)
            if clip and (x in (0, size - 1) or y in (0, size - 1)):
                a = 200
            img.putpixel((x, y), (white, white, white, max(a, rim if r < 1.0 else 0)))
    return img


def test_mers_must_be_zero_under_transparent_diffuse():
    d = Image.new("RGBA", (4, 4), (10, 20, 30, 255))
    d.putpixel((0, 0), (0, 0, 0, 0))
    m = Image.new("RGBA", (4, 4), (200, 0, 150, 0))
    m.putpixel((0, 0), (0, 0, 0, 0))
    assert T.check_mers_zero_under_transparent(d, m) == (True, [])
    m.putpixel((0, 0), (0, 0, 0, 7))
    ok, errs = T.check_mers_zero_under_transparent(d, m)
    assert not ok and "1 non-zero MERS pixels" in errs[0]


def test_mers_size_mismatch_fails_closed():
    ok, errs = T.check_mers_zero_under_transparent(Image.new("RGBA", (4, 4)), Image.new("RGBA", (8, 8)))
    assert not ok and "do not match" in errs[0]


def test_soft_white_puff_passes_the_vapor_gate():
    ok, errs, m = T.check_particle_vapor(_puff(32))
    assert ok, errs
    assert m["ring_alpha"][0] > m["ring_alpha"][-1] and m["border_alpha_max"] <= T.VAPOR_BORDER_ALPHA_MAX


@pytest.mark.parametrize("img,code", [
    (Image.new("RGBA", (16, 16), (255, 255, 255, 0)), "VAPOR_EMPTY"),
    (_puff(32, white=120), "VAPOR_NOT_NEAR_WHITE"),
    (_puff(32, clip=True), "VAPOR_CLIPPED"),
    (Image.new("RGBA", (16, 16), (255, 255, 255, 255)), "VAPOR_FLAT"),
])
def test_vapor_failure_codes(img, code):
    ok, errs, _ = T.check_particle_vapor(img)
    assert not ok and any(e.startswith(code) for e in errs), errs


def test_a_dark_half_opaque_speck_is_soot():
    img = _puff(32)
    img.putpixel((16, 16), (30, 30, 30, 255))
    ok, errs, _ = T.check_particle_vapor(img)
    assert not ok and any(e.startswith("VAPOR_SOOT") for e in errs)


def test_particle_tile_crops_an_atlas_cell_and_refuses_out_of_bounds():
    atlas = Image.new("RGBA", (32, 16), (0, 0, 0, 0))
    assert T.particle_tile_image(atlas, [16, 0, 16, 16]).size == (16, 16)
    with pytest.raises(ValueError):
        T.particle_tile_image(atlas, [24, 0, 16, 16])
