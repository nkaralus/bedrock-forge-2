"""matte_mers_from_albedo: deterministic matte MERS derived from an existing albedo (no wet / glossy look)."""
from PIL import Image

from bedrock_forge_2 import pbr_painter as pp


def _albedo():
    im = Image.new("RGBA", (16, 16), (92, 62, 38, 255))             # dark wood brown: not metal
    for x in range(16):
        im.putpixel((x, 4), (214, 160, 44, 255))                       # brass band
        im.putpixel((x, 9), (120, 124, 130, 255))                      # steel plate row
        im.putpixel((x, 12), (24, 16, 10, 255))                        # deep crevice row
    im.putpixel((3, 14), (40, 120, 200, 120))                          # translucent pixel
    return im


def _glossy_base():
    return Image.new("RGBA", (16, 16), (200, 40, 30, 77))              # glossy generic placeholder with emissive + subsurface


def test_matte_floor_and_metal_cap_on_every_opaque_pixel():
    al = _albedo()
    out = pp.matte_mers_from_albedo(al, _glossy_base())
    law = pp.audit_matte(out, al)
    assert law["ok"], law
    assert law["pixels"] == 16 * 16 - 1
    assert pp.audit_matte(_glossy_base(), al)["ok"] is False        # the placeholder it replaces fails the same law


def test_metal_follows_albedo_and_wood_stays_dielectric():
    out = pp.matte_mers_from_albedo(_albedo())
    assert out.getpixel((5, 4))[0] > 40                                 # brass has satin metalness
    assert out.getpixel((5, 9))[0] > 20                                 # steel plate too
    assert out.getpixel((5, 7))[0] == 0                                 # wood is dielectric
    assert out.getpixel((5, 4))[0] <= pp.MATTE_METAL_CAP


def test_crevices_are_rougher_than_bevels_and_metal_is_smoother_than_wood():
    out = pp.matte_mers_from_albedo(_albedo())
    assert out.getpixel((5, 12))[2] > out.getpixel((5, 7))[2]           # crevice rougher than plain wood
    assert out.getpixel((5, 5))[2] >= pp.MATTE_ROUGH_FLOOR


def test_emissive_subsurface_and_translucent_pixels_are_preserved():
    base = _glossy_base()
    out = pp.matte_mers_from_albedo(_albedo(), base)
    assert out.getpixel((5, 7))[1] == 40 and out.getpixel((5, 7))[3] == 77
    assert out.getpixel((3, 14)) == base.getpixel((3, 14))               # translucent pixel untouched


def test_deterministic_and_idempotent():
    al = _albedo()
    a = pp.matte_mers_from_albedo(al, _glossy_base())
    assert a.tobytes() == pp.matte_mers_from_albedo(al, _glossy_base()).tobytes()
    assert pp.matte_mers_from_albedo(al, a).tobytes() == a.tobytes()


def test_base_of_other_size_is_ignored():
    out = pp.matte_mers_from_albedo(_albedo(), Image.new("RGBA", (8, 8), (9, 9, 9, 9)))
    assert out.size == (16, 16) and out.getpixel((5, 7))[1] == 0 and out.getpixel((5, 7))[3] == 255
