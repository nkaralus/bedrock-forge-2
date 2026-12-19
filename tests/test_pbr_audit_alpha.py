"""Comprehensive pytest suite for tools/pbr_audit_alpha.py and tools/rung0_gate_runner.py."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
PBR_SCRIPT = TOOLS_DIR / "pbr_audit_alpha.py"
RUNNER_SCRIPT = TOOLS_DIR / "rung0_gate_runner.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import pbr_audit_alpha as pa  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402


# ---------------------------------------------------------------------------
# Pure-stdlib PNG writer helper for fixtures
# ---------------------------------------------------------------------------

def _chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def _write_png(
    path: Path,
    width: int,
    height: int,
    color_type: int = 6,
    pixel: Tuple[int, ...] = (120, 100, 80, 255),
    pixels: List[Tuple[int, ...]] | None = None,
    filter_type: int = 0,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    ch = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    rows: List[bytes] = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            px = pixels[y * width + x] if pixels is not None else pixel
            row.extend(px[:ch])
        if filter_type == 1 and ch > 0:  # Sub filter
            filt = bytearray(len(row))
            for i in range(len(row)):
                left = row[i - ch] if i >= ch else 0
                filt[i] = (row[i] - left) & 0xFF
            rows.append(b"\x01" + bytes(filt))
        else:
            rows.append(b"\x00" + bytes(row))
    idat = zlib.compress(b"".join(rows))
    data = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.write_bytes(data)
    return path


def _build_clean_rp(root: Path, *, with_geo: bool = False) -> Path:
    rp = root / "RP"
    bdir = rp / "textures" / "blocks"
    idir = rp / "textures" / "items"
    bdir.mkdir(parents=True, exist_ok=True)
    idir.mkdir(parents=True, exist_ok=True)

    _write_png(bdir / "hull.png", 16, 16, 6, (110, 120, 130, 255), filter_type=1)
    # Matte MERS: R=64 (<=112), G=0, B=204 (>=168, <255), A=255
    _write_png(bdir / "hull_mers.png", 16, 16, 6, (64, 0, 204, 255))
    _write_png(bdir / "hull_normal.png", 16, 16, 2, (128, 128, 255))
    (bdir / "hull.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "hull",
                    "metalness_emissive_roughness_subsurface": "hull_mers",
                    "normal": "hull_normal",
                },
            }
        ),
        encoding="utf-8",
    )

    _write_png(idir / "wrench.png", 16, 16, 6, (90, 95, 105, 255))
    (rp / "textures" / "terrain_texture.json").write_text(
        json.dumps(
            {
                "resource_pack_name": "test",
                "texture_name": "atlas.terrain",
                "texture_data": {"hull_block": {"textures": "textures/blocks/hull"}},
            }
        ),
        encoding="utf-8",
    )
    (rp / "textures" / "item_texture.json").write_text(
        json.dumps(
            {
                "resource_pack_name": "test",
                "texture_name": "atlas.items",
                "texture_data": {"wrench": {"textures": ["textures/items/wrench"]}},
            }
        ),
        encoding="utf-8",
    )
    (rp / "blocks.json").write_text(
        json.dumps({"format_version": "1.21.30", "test:hull_block": {"textures": "hull_block"}}),
        encoding="utf-8",
    )

    if with_geo:
        mdir = rp / "models" / "entity"
        mdir.mkdir(parents=True, exist_ok=True)
        (mdir / "crate.geo.json").write_text(
            json.dumps(
                {
                    "format_version": "1.12.0",
                    "minecraft:geometry": [
                        {
                            "description": {"identifier": "geometry.crate", "texture_width": 64, "texture_height": 64},
                            "bones": [
                                {
                                    "name": "root",
                                    "pivot": [0, 0, 0],
                                    "cubes": [
                                        {"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]},
                                        {"origin": [4, 0, 0], "size": [4, 4, 4], "uv": [16, 0]},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
    return rp


def _codes(report: Dict[str, Any]) -> List[str]:
    return [f["code"] for f in report["findings"]]


# ---------------------------------------------------------------------------
# Clean & texture_set contract tests
# ---------------------------------------------------------------------------

def test_clean_pbr_pack_passes(tmp_path: Path):
    rp = _build_clean_rp(tmp_path)
    report = pa.audit_pack_pbr(rp)
    assert report["schema"] == "pbr_audit_alpha/v1"
    assert report["status"] == "CLEAN"
    assert report["findings"] == []
    assert report["summary"]["texture_sets_scanned"] == 1
    assert report["summary"]["mers_maps_scanned"] == 1
    assert report["summary"]["atlas_refs_checked"] == 2
    assert report["summary"]["block_texture_keys_checked"] == 1


def test_missing_color_and_mers_files_fail(tmp_path: Path):
    bdir = tmp_path / "textures" / "blocks"
    bdir.mkdir(parents=True)
    (bdir / "ghost.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "ghost",
                    "metalness_emissive_roughness_subsurface": "ghost_mers",
                },
            }
        ),
        encoding="utf-8",
    )
    report = pa.audit_pack_pbr(tmp_path)
    assert report["status"] == "FAIL"
    assert _codes(report).count("MISSING_TEXTURE_FILE") == 2


def test_missing_color_key_fails(tmp_path: Path):
    bdir = tmp_path / "textures" / "blocks"
    bdir.mkdir(parents=True)
    (bdir / "nocolor.texture_set.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:texture_set": {"normal": "n"}}),
        encoding="utf-8",
    )
    report = pa.audit_pack_pbr(tmp_path)
    assert report["status"] == "FAIL"
    assert "MISSING_COLOR_REF" in _codes(report)


def test_dual_relief_and_conflicting_mers_keys_and_old_version(tmp_path: Path):
    bdir = tmp_path / "textures" / "blocks"
    _write_png(bdir / "a.png", 16, 16, 6, (100, 100, 100, 255))
    _write_png(bdir / "a_mers.png", 16, 16, 6, (40, 0, 200, 255))
    _write_png(bdir / "a_mer.png", 16, 16, 2, (40, 0, 200))
    _write_png(bdir / "a_normal.png", 16, 16, 2, (128, 128, 255))
    _write_png(bdir / "a_heightmap.png", 16, 16, 0, (128,))
    (bdir / "a.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.16.100",
                "minecraft:texture_set": {
                    "color": "a",
                    "metalness_emissive_roughness_subsurface": "a_mers",
                    "metalness_emissive_roughness": "a_mer",
                    "normal": "a_normal",
                    "heightmap": "a_heightmap",
                },
            }
        ),
        encoding="utf-8",
    )
    codes = set(_codes(pa.audit_pack_pbr(tmp_path)))
    assert "PBR_DUAL_NORMAL_HEIGHT_CONFLICT" in codes
    assert "CONFLICTING_MERS_KEYS" in codes
    assert "TEXTURE_SET_VERSION_MISMATCH" in codes


# ---------------------------------------------------------------------------
# Dimension, mode & power-of-two checks
# ---------------------------------------------------------------------------

def test_dimension_mismatch_and_non_pow2_and_wrong_mers_mode(tmp_path: Path):
    bdir = tmp_path / "textures" / "blocks"
    _write_png(bdir / "m.png", 10, 10, 6, (100, 100, 100, 255))
    # RGB (non-RGBA) and mismatched 16x16
    _write_png(bdir / "m_mers.png", 16, 16, 2, (40, 0, 200))
    # Sibling unreferenced heightmap mismatched 8x8
    _write_png(bdir / "m_heightmap.png", 8, 8, 0, (128,))
    (bdir / "m.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "m",
                    "metalness_emissive_roughness_subsurface": "m_mers",
                },
            }
        ),
        encoding="utf-8",
    )
    report = pa.audit_pack_pbr(tmp_path)
    codes = set(_codes(report))
    assert report["status"] == "FAIL"
    assert "TEXTURE_DIMENSION_MISMATCH" in codes
    assert "MERS_WRONG_MODE" in codes
    assert "NON_POW2_TEXTURE" in codes

    no_pow2 = pa.audit_pack_pbr(tmp_path, check_pow2=False)
    assert "NON_POW2_TEXTURE" not in _codes(no_pow2)


# ---------------------------------------------------------------------------
# MERS pixel sanity & matte law checks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mers_px, expected_code, expected_status",
    [
        ((0, 0, 0, 0), "MERS_PURE_ZERO_IMAGE", "FAIL"),
        ((50, 0, 0, 255), "MERS_ZERO_ROUGHNESS", "FAIL"),
        ((50, 255, 200, 255), "MERS_CLIPPED_CHANNEL", "WARN"),
        ((255, 0, 200, 255), "MERS_CLIPPED_CHANNEL", "WARN"),
        ((50, 0, 255, 255), "MERS_CLIPPED_CHANNEL", "WARN"),
        ((40, 0, 120, 255), "MERS_MATTE_VIOLATION", "WARN"),
        ((180, 0, 200, 255), "MERS_MATTE_VIOLATION", "WARN"),
    ],
)
def test_mers_pixel_sanity(tmp_path: Path, mers_px, expected_code, expected_status):
    bdir = tmp_path / "textures" / "blocks"
    _write_png(bdir / "s.png", 8, 8, 6, (120, 110, 100, 255))
    _write_png(bdir / "s_mers.png", 8, 8, 6, mers_px)
    (bdir / "s.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "s",
                    "metalness_emissive_roughness_subsurface": "s_mers",
                },
            }
        ),
        encoding="utf-8",
    )
    report = pa.audit_pack_pbr(tmp_path)
    assert report["status"] == expected_status
    assert expected_code in _codes(report)


def test_translucent_albedo_exempt_from_matte_violation(tmp_path: Path):
    bdir = tmp_path / "textures" / "blocks"
    # Glass pixel (alpha=128) paired with glossy MERS (B=20) should be skipped by matte law
    _write_png(bdir / "glass.png", 4, 4, 6, (180, 220, 255, 128))
    _write_png(bdir / "glass_mers.png", 4, 4, 6, (0, 0, 20, 255))
    (bdir / "glass.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "glass",
                    "metalness_emissive_roughness_subsurface": "glass_mers",
                },
            }
        ),
        encoding="utf-8",
    )
    assert pa.audit_pack_pbr(tmp_path)["status"] == "CLEAN"


def test_skip_matte_check_allows_glossy_metal(tmp_path: Path):
    bdir = tmp_path / "textures" / "blocks"
    _write_png(bdir / "chrome.png", 4, 4, 6, (210, 210, 220, 255))
    _write_png(bdir / "chrome_mers.png", 4, 4, 6, (180, 0, 80, 255))
    (bdir / "chrome.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "chrome",
                    "metalness_emissive_roughness_subsurface": "chrome_mers",
                },
            }
        ),
        encoding="utf-8",
    )
    assert pa.audit_pack_pbr(tmp_path)["status"] == "WARN"
    assert pa.audit_pack_pbr(tmp_path, check_matte=False)["status"] == "CLEAN"


# ---------------------------------------------------------------------------
# Atlas & blocks.json checks
# ---------------------------------------------------------------------------

def test_broken_atlas_and_blocks_json_keys_fail(tmp_path: Path):
    rp = _build_clean_rp(tmp_path)
    (rp / "textures" / "terrain_texture.json").write_text(
        json.dumps({"texture_data": {"missing_tex": {"textures": "textures/blocks/does_not_exist"}}}),
        encoding="utf-8",
    )
    (rp / "textures" / "item_texture.json").write_text(
        json.dumps({"texture_data": {"missing_item": {"textures": [{"path": "textures/items/nope"}]}}}),
        encoding="utf-8",
    )
    (rp / "blocks.json").write_text(
        json.dumps({"format_version": "1.21.30", "test:bad_block": {"textures": {"up": "no_such_key"}}}),
        encoding="utf-8",
    )
    report = pa.audit_pack_pbr(rp)
    assert report["status"] == "FAIL"
    assert _codes(report).count("MISSING_ATLAS_TEXTURE") == 2
    assert "MISSING_BLOCK_TEXTURE_KEY" in _codes(report)


# ---------------------------------------------------------------------------
# Combined rung0_gate_runner + CLI exit codes
# ---------------------------------------------------------------------------

def test_rung0_gate_runner_clean_warn_fail_and_error(tmp_path: Path):
    # CLEAN project root (RP/ with clean geo + clean PBR)
    clean_root = tmp_path / "clean_proj"
    _build_clean_rp(clean_root, with_geo=True)
    p_clean = subprocess.run(
        [sys.executable, str(RUNNER_SCRIPT), str(clean_root)],
        capture_output=True,
        text=True,
    )
    assert p_clean.returncode == 0
    verdict = json.loads(p_clean.stdout)
    assert verdict["schema"] == "rung0_gate_runner/v1"
    assert verdict["status"] == "CLEAN"
    assert set(verdict["routing_verdicts"]) == {
        "model_validate",
        "render_rig_views",
        "studio_build.paint_pbr",
        "package_pack",
        "project_init",
    }
    assert all(v["rung"] == 0 and v["pass"] is True for v in verdict["routing_verdicts"].values())

    # WARN project root (deprecated !q.is_first_person RC)
    warn_root = tmp_path / "warn_proj"
    warn_rp = _build_clean_rp(warn_root, with_geo=True)
    rc_dir = warn_rp / "render_controllers"
    rc_dir.mkdir(parents=True)
    (rc_dir / "crate.render_controllers.json").write_text(
        json.dumps(
            {
                "format_version": "1.8.0",
                "render_controllers": {
                    "controller.render.crate": {"part_visibility": [{"canopy": "!q.is_first_person"}]}
                },
            }
        ),
        encoding="utf-8",
    )
    p_warn = subprocess.run(
        [sys.executable, str(RUNNER_SCRIPT), str(warn_root)],
        capture_output=True,
        text=True,
    )
    assert p_warn.returncode == 1
    w_verdict = json.loads(p_warn.stdout)
    assert w_verdict["status"] == "WARN"
    assert w_verdict["routing_verdicts"]["model_validate"]["status"] == "WARN"
    assert w_verdict["routing_verdicts"]["studio_build.paint_pbr"]["status"] == "CLEAN"

    # FAIL project root (clean geo, broken PBR missing color PNG)
    fail_root = tmp_path / "fail_proj"
    fail_rp = _build_clean_rp(fail_root, with_geo=True)
    (fail_rp / "textures" / "blocks" / "hull_mers.png").unlink()
    p_fail = subprocess.run(
        [sys.executable, str(RUNNER_SCRIPT), str(fail_root)],
        capture_output=True,
        text=True,
    )
    assert p_fail.returncode == 2
    f_verdict = json.loads(p_fail.stdout)
    assert f_verdict["status"] == "FAIL"
    assert f_verdict["routing_verdicts"]["model_validate"]["pass"] is True
    assert f_verdict["routing_verdicts"]["studio_build.paint_pbr"]["pass"] is False

    # Standalone PBR CLI error code 3 on missing directory
    p_err = subprocess.run(
        [sys.executable, str(PBR_SCRIPT), str(tmp_path / "missing_rp")],
        capture_output=True,
        text=True,
    )
    assert p_err.returncode == 3

    # Determinism check
    assert json.dumps(r0.run_rung0_gate(clean_root)) == json.dumps(r0.run_rung0_gate(clean_root))
