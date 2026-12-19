"""Comprehensive pytest suite for tools/rung0_autofix_alpha.py."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
AUTOFIX_SCRIPT = TOOLS_DIR / "rung0_autofix_alpha.py"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import pbr_audit_alpha as pa  # noqa: E402
import rung0_autofix_alpha as af  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402


def _snapshot_tree(root: Path) -> Dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _write_png_rgba(path: Path, w: int, h: int, pixels) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(af._encode_png_rgba(w, h, pixels))


def test_clean_pack_produces_zero_patches(tmp_path: Path):
    src = tmp_path / "clean"
    r0._create_clean_fixture(src)
    snap = _snapshot_tree(src)

    res = af.autofix_pack(src, dry_run=True)

    assert _snapshot_tree(src) == snap
    assert res["schema"] == "rung0_autofix_alpha/v1"
    assert res["dry_run"] is True
    assert res["written"] is False
    assert res["delta"]["status_before"] == "CLEAN"
    assert res["delta"]["status_after"] == "CLEAN"
    assert res["delta"]["patches_generated"] == 0
    assert res["delta"]["files_modified"] == 0
    assert res["delta"]["fixed_count"] == 0
    assert res["delta"]["remaining_count"] == 0


def test_invalid_manifest_uuid_bidirectional_sync_and_determinism(tmp_path: Path):
    src = tmp_path / "pack_layout"
    r0._create_clean_fixture(src)
    (src / "BP").rename(src / "pack_BP")
    (src / "RP").rename(src / "pack_RP")

    bp_p = src / "pack_BP" / "manifest.json"
    rp_p = src / "pack_RP" / "manifest.json"
    bp = json.loads(bp_p.read_text(encoding="utf-8"))
    rp = json.loads(rp_p.read_text(encoding="utf-8"))

    bad_bp_hdr = "1320010e-9ca7-5a64-ab8a-27bff41a8245"
    bad_bp_mod = "76a81f93-0412-5a1c-85da-06fe58d16388"
    bad_rp_hdr = "f30e3a9f-98ad-57cc-b5c3-25905cae41ee"
    bad_rp_mod = "64fda1c9-96ba-534b-a533-90507a722048"

    bp["header"]["uuid"] = bad_bp_hdr
    bp["modules"][0]["uuid"] = bad_bp_mod
    bp["dependencies"][0]["uuid"] = bad_rp_hdr
    rp["header"]["uuid"] = bad_rp_hdr
    rp["modules"][0]["uuid"] = bad_rp_mod
    rp["dependencies"] = [{"uuid": bad_bp_hdr, "version": [1, 0, 0]}]
    bp_p.write_text(json.dumps(bp, indent=2) + "\n", encoding="utf-8")
    rp_p.write_text(json.dumps(rp, indent=2) + "\n", encoding="utf-8")

    snap_before = _snapshot_tree(src)
    out_dir = tmp_path / "fixed"

    dry1 = af.autofix_pack(src, dry_run=True)
    dry2 = af.autofix_pack(src, dry_run=True)
    assert dry1["patch_manifest_sha256"] == dry2["patch_manifest_sha256"]
    assert _snapshot_tree(src) == snap_before

    applied = af.autofix_pack(src, out_dir=out_dir, dry_run=False)
    assert _snapshot_tree(src) == snap_before
    assert applied["written"] is True
    assert applied["patch_manifest_sha256"] == dry1["patch_manifest_sha256"]
    assert applied["delta"]["findings_before"] == 6
    assert applied["delta"]["findings_after"] == 0
    assert applied["delta"]["status_after"] == "CLEAN"

    fixed_bp = json.loads((out_dir / "pack_BP" / "manifest.json").read_text(encoding="utf-8"))
    fixed_rp = json.loads((out_dir / "pack_RP" / "manifest.json").read_text(encoding="utf-8"))
    assert fixed_bp["dependencies"][0]["uuid"] == fixed_rp["header"]["uuid"]
    assert fixed_rp["dependencies"][0]["uuid"] == fixed_bp["header"]["uuid"]
    all_uuids = [
        fixed_bp["header"]["uuid"],
        fixed_bp["modules"][0]["uuid"],
        fixed_rp["header"]["uuid"],
        fixed_rp["modules"][0]["uuid"],
    ]
    assert len(set(all_uuids)) == 4
    for u in all_uuids:
        assert af._is_valid_uuid4(u)

    # Re-running on fixed copy is a no-op (idempotent).
    rerun = af.autofix_pack(out_dir, dry_run=True)
    assert rerun["delta"]["patches_generated"] == 0
    assert rerun["delta"]["findings_after"] == 0


def test_invalid_manifest_uuid_standalone_dep_and_collision_avoidance(tmp_path: Path):
    src = tmp_path / "standalone_dep"
    r0._create_clean_fixture(src)
    bp_p = src / "BP" / "manifest.json"
    bp = json.loads(bp_p.read_text(encoding="utf-8"))
    bp["dependencies"].append({"uuid": "00000000-0000-1000-8000-000000000000", "version": [1, 0, 0]})
    bp_p.write_text(json.dumps(bp, indent=2) + "\n", encoding="utf-8")

    res = af.autofix_pack(src, dry_run=True)
    assert any(p["code"] == "INVALID_MANIFEST_UUID" and p["op"] == "replace_manifest_uuid" for p in res["patches"])

    # Collision avoidance helper guarantees uniqueness.
    used = set()
    u1 = af._deterministic_uuid4("same-seed", used)
    u2 = af._deterministic_uuid4("same-seed", used)
    assert u1 != u2
    assert af._is_valid_uuid4(u1) and af._is_valid_uuid4(u2)


def test_deprecated_molang_query_rewrite_and_diff(tmp_path: Path):
    src = tmp_path / "molang"
    r0._create_clean_fixture(src)
    rc_p = src / "RP" / "render_controllers" / "bot.render_controllers.json"
    rc = json.loads(rc_p.read_text(encoding="utf-8"))
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [{"*": "!q.is_first_person"}]
    rc_p.write_text(json.dumps(rc, indent=2) + "\n", encoding="utf-8")

    anim_p = src / "RP" / "animations" / "bot.animation.json"
    anim = json.loads(anim_p.read_text(encoding="utf-8"))
    anim["animations"]["animation.bench_bot.idle"]["bones"] = {"root": {"scale": "query.is_first_person ? 0.5 : 1.0"}}
    anim_p.write_text(json.dumps(anim, indent=2) + "\n", encoding="utf-8")

    snap = _snapshot_tree(src)
    out_dir = tmp_path / "molang_fixed"
    res = af.autofix_pack(src, out_dir=out_dir, dry_run=False)

    assert _snapshot_tree(src) == snap
    # Both rig_audit_alpha and bp_contract_audit_alpha report each Molang hit (2 expressions x 2 = 4).
    assert res["delta"]["findings_before"] == 4
    assert res["delta"]["findings_after"] == 0
    assert res["delta"]["fixed_by_code"] == {"DEPRECATED_MOLANG_QUERY": 4}
    rc_diff = res["diffs_by_file"]["RP/render_controllers/bot.render_controllers.json"]
    assert '-          "*": "!q.is_first_person"' in rc_diff
    assert '+          "*": "!variable.is_first_person"' in rc_diff
    assert all(p["safe_rewrite"] is True for p in res["patches"])


def test_clamp_mers_matte_pixels_preserves_emissive_subsurface_and_translucent():
    # Pixel 0: opaque glossy + over-metal (220, 77, 40, 200) -> clamped to (112, 77, 168, 200)
    # Pixel 1: opaque already matte (60, 12, 204, 190) -> unchanged
    # Pixel 2: translucent albedo (alpha=100) -> MERS untouched even if glossy+over-metal
    mers = [(220, 77, 40, 200), (60, 12, 204, 190), (250, 5, 10, 180)]
    albedo = [(255, 255, 255, 255), (128, 128, 128, 255), (10, 20, 30, 100)]

    clamped, stats = af.clamp_mers_matte_pixels(mers, albedo)
    assert clamped == [(112, 77, 168, 200), (60, 12, 204, 190), (250, 5, 10, 180)]
    assert stats["total_opaque_pixels"] == 2
    assert stats["pixels_modified"] == 1
    assert stats["metalness_clamped_pixels"] == 1
    assert stats["roughness_clamped_pixels"] == 1
    assert stats["max_r_delta"] == 108
    assert stats["max_b_delta"] == 128

    # Idempotence: second clamp changes 0 pixels.
    clamped2, stats2 = af.clamp_mers_matte_pixels(clamped, albedo)
    assert clamped2 == clamped
    assert stats2["pixels_modified"] == 0


def test_mers_matte_violation_autofix_roundtrip(tmp_path: Path):
    src = tmp_path / "mers_fix"
    r0._create_clean_fixture(src)
    al_p = src / "RP" / "textures" / "entity" / "bot.png"
    mers_p = src / "RP" / "textures" / "entity" / "bot_mers.png"
    # Mix of opaque glossy+over-metal and translucent cutout pixel.
    al_px = [(120, 120, 120, 255)] * 255 + [(0, 0, 0, 0)]
    mers_px = [(200, 33, 50, 240)] * 255 + [(255, 0, 0, 120)]
    _write_png_rgba(al_p, 16, 16, al_px)
    _write_png_rgba(mers_p, 16, 16, mers_px)

    out_dir = tmp_path / "mers_fixed"
    res = af.autofix_pack(src, out_dir=out_dir, dry_run=False)
    assert res["delta"]["findings_before"] == 1
    assert res["delta"]["findings_after"] == 0
    assert res["delta"]["fixed_by_code"] == {"MERS_MATTE_VIOLATION": 1}

    patch = res["patches"][0]
    d = patch["details"]
    assert d["pixels_modified"] == 255
    assert d["total_opaque_pixels"] == 255
    assert d["bytes_before"] > 0 and d["bytes_after"] > 0
    assert d["sha256_before"] != d["sha256_after"]

    fixed_info = pa._decode_png(out_dir / "RP" / "textures" / "entity" / "bot_mers.png", load_pixels=True)
    assert fixed_info.mode == "RGBA"
    assert fixed_info.pixels is not None
    assert fixed_info.pixels[0] == (112, 33, 168, 240)
    assert fixed_info.pixels[255] == (255, 0, 0, 120)


def test_missing_lang_key_draft_entries_and_idempotence(tmp_path: Path):
    src = tmp_path / "lang"
    r0._create_clean_fixture(src)
    (src / "BP" / "blocks").mkdir(parents=True, exist_ok=True)
    (src / "BP" / "items").mkdir(parents=True, exist_ok=True)
    (src / "BP" / "blocks" / "lamp.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:block": {"description": {"identifier": "bench:brass_lamp"}}}),
        encoding="utf-8",
    )
    (src / "BP" / "items" / "key.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:master_key"}}}),
        encoding="utf-8",
    )
    (src / "RP" / "texts" / "en_US.lang").write_text("", encoding="utf-8")

    out_dir = tmp_path / "lang_fixed"
    res = af.autofix_pack(src, out_dir=out_dir, dry_run=False)
    assert res["delta"]["findings_before"] == 4
    assert res["delta"]["findings_after"] == 0
    assert res["delta"]["status_after"] == "CLEAN"

    lang_text = (out_dir / "RP" / "texts" / "en_US.lang").read_text(encoding="utf-8")
    assert "tile.bench:brass_lamp.name=Brass Lamp" in lang_text
    assert "item.bench:master_key.name=Master Key" in lang_text
    assert "entity.bench:bot.name=Bot" in lang_text
    assert "item.spawn_egg.entity.bench:bot.name=Spawn Bot" in lang_text

    assert af.autofix_pack(out_dir, dry_run=True)["delta"]["patches_generated"] == 0


def test_mixed_pack_codes_filter_and_alias(tmp_path: Path):
    src = tmp_path / "mixed"
    r0._create_clean_fixture(src)
    # Deprecated Molang + missing lang + manual COPLANAR_Z_FIGHT
    rc_p = src / "RP" / "render_controllers" / "bot.render_controllers.json"
    rc = json.loads(rc_p.read_text(encoding="utf-8"))
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [{"*": "!q.is_first_person"}]
    rc_p.write_text(json.dumps(rc), encoding="utf-8")
    (src / "RP" / "texts" / "en_US.lang").write_text("", encoding="utf-8")
    geo_p = src / "RP" / "models" / "entity" / "bot.geo.json"
    geo = json.loads(geo_p.read_text(encoding="utf-8"))
    geo["minecraft:geometry"][0]["bones"][0]["cubes"].append({"origin": [1, 1, 0], "size": [2, 2, 4], "uv": [0, 16]})
    geo_p.write_text(json.dumps(geo), encoding="utf-8")

    # Filter using alias `DEPRECATED_MOLANG` -> only fixes Molang (reported by both rig & bp), leaves lang + Z-fight.
    sub = af.autofix_pack(src, dry_run=True, apply_codes=["DEPRECATED_MOLANG"])
    assert sub["delta"]["fixed_by_code"] == {"DEPRECATED_MOLANG_QUERY": 2}
    assert "MISSING_LANG_KEY" in sub["delta"]["after_by_code"]
    assert "COPLANAR_Z_FIGHT" in sub["delta"]["after_by_code"]

    # Full run -> leaves only manual COPLANAR_Z_FIGHT (2 opposing coplanar faces).
    full = af.autofix_pack(src, dry_run=True)
    assert full["delta"]["findings_before"] == 6
    assert full["delta"]["findings_after"] == 2
    assert {f["code"] for f in full["remaining_findings"]} == {"COPLANAR_Z_FIGHT"}


def test_refuses_in_place_and_inside_source_mutation(tmp_path: Path):
    src = tmp_path / "src"
    r0._create_clean_fixture(src)

    with pytest.raises(ValueError, match="equals source"):
        af.autofix_pack(src, out_dir=src, dry_run=False)

    with pytest.raises(ValueError, match="inside source"):
        af.autofix_pack(src, out_dir=src / "nested", dry_run=False)

    with pytest.raises(ValueError, match="Explicit --out-dir"):
        af.autofix_pack(src, out_dir=None, dry_run=False)


def test_cli_manifest_diff_out_and_error_exit(tmp_path: Path):
    src = tmp_path / "cli_pack"
    r0._create_clean_fixture(src)
    rc_p = src / "RP" / "render_controllers" / "bot.render_controllers.json"
    rc = json.loads(rc_p.read_text(encoding="utf-8"))
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [{"*": "!q.is_first_person"}]
    rc_p.write_text(json.dumps(rc, indent=2) + "\n", encoding="utf-8")

    manifest_out = tmp_path / "out" / "manifest.json"
    diff_out = tmp_path / "out" / "patches.diff"
    proc = subprocess.run(
        [
            sys.executable,
            str(AUTOFIX_SCRIPT),
            str(src),
            "--dry-run",
            "--manifest-out",
            str(manifest_out),
            "--diff-out",
            str(diff_out),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    summary = json.loads(proc.stdout)
    assert summary["dry_run"] is True
    assert summary["written"] is False
    assert manifest_out.is_file()
    assert diff_out.is_file()
    assert "variable.is_first_person" in diff_out.read_text(encoding="utf-8")

    # Missing source pack -> exit 3
    bad = subprocess.run(
        [sys.executable, str(AUTOFIX_SCRIPT), str(tmp_path / "missing")],
        capture_output=True,
        text=True,
    )
    assert bad.returncode == 3

    # Refusing in-place via CLI -> exit 3
    inplace = subprocess.run(
        [sys.executable, str(AUTOFIX_SCRIPT), str(src), "--out-dir", str(src)],
        capture_output=True,
        text=True,
    )
    assert inplace.returncode == 3


def test_seed_prefix_cross_path_uuid_determinism(tmp_path: Path):
    a = tmp_path / "pack_a"
    b = tmp_path / "pack_b"
    for p in (a, b):
        r0._create_clean_fixture(p)
        mf_p = p / "BP" / "manifest.json"
        doc = json.loads(mf_p.read_text(encoding="utf-8"))
        doc["header"]["uuid"] = "1320010e-9ca7-5a64-ab8a-27bff41a8245"
        mf_p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    ra_res = af.autofix_pack(a, dry_run=True, seed_prefix="fixed-seed")
    rb_res = af.autofix_pack(b, dry_run=True, seed_prefix="fixed-seed")
    assert ra_res["patches"][0]["details"]["new_uuid"] == rb_res["patches"][0]["details"]["new_uuid"]


def test_minified_json_and_animation_controller_molang_rewrite(tmp_path: Path):
    src = tmp_path / "mini"
    r0._create_clean_fixture(src)
    ctrl_p = src / "RP" / "animation_controllers" / "bot.animation_controllers.json"
    ctrl = json.loads(ctrl_p.read_text(encoding="utf-8"))
    ctrl["animation_controllers"]["controller.animation.bench_bot.main"]["states"]["default"]["transitions"] = [
        {"default": "!q.is_first_person"}
    ]
    ctrl_p.write_text(json.dumps(ctrl), encoding="utf-8")  # single-line minified

    ent_p = src / "RP" / "entity" / "bot.entity.json"
    ent = json.loads(ent_p.read_text(encoding="utf-8"))
    ent["minecraft:client_entity"]["description"]["scripts"]["pre_animation"] = ["v.fp = query.is_first_person;"]
    ent_p.write_text(json.dumps(ent, indent=4) + "\n", encoding="utf-8")  # 4-space indent

    out_dir = tmp_path / "mini_fixed"
    res = af.autofix_pack(src, out_dir=out_dir, dry_run=False)
    assert res["delta"]["findings_after"] == 0
    assert "variable.is_first_person" in (out_dir / "RP" / "animation_controllers" / "bot.animation_controllers.json").read_text(encoding="utf-8")
    assert "variable.is_first_person" in (out_dir / "RP" / "entity" / "bot.entity.json").read_text(encoding="utf-8")
    # Preserved single-line JSON format on minified file
    assert len((out_dir / "RP" / "animation_controllers" / "bot.animation_controllers.json").read_text(encoding="utf-8").splitlines()) == 1


def test_mers_skipped_on_corrupt_png_without_crash(tmp_path: Path):
    src = tmp_path / "corrupt_mers"
    r0._create_clean_fixture(src)
    # _plan_mers_matte_fixes receives a synthetic finding pointing to an invalid PNG
    bad_png = src / "RP" / "textures" / "entity" / "bad_mers.png"
    bad_png.write_bytes(b"broken")
    patches, files, _diffs, skipped = af._plan_mers_matte_fixes(
        src,
        src / "RP",
        [{"code": "MERS_MATTE_VIOLATION", "location": "textures/entity/bad_mers.png"}],
    )
    assert patches == []
    assert files == {}
    assert len(skipped) == 1
    assert skipped[0]["reason"].startswith("png_decode_error")


def test_mers_matte_clamp_on_rgb_png_upgrades_to_rgba(tmp_path: Path):
    import struct
    import zlib

    def _chunk(ct: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ct + payload + struct.pack(">I", zlib.crc32(ct + payload) & 0xFFFFFFFF)

    src = tmp_path / "rgb_mers"
    r0._create_clean_fixture(src)
    mers_p = src / "RP" / "textures" / "entity" / "bot_mers.png"
    ihdr = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes((200, 10, 40)) * 16 for _ in range(16))
    mers_p.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))

    out_dir = tmp_path / "rgb_mers_fixed"
    res = af.autofix_pack(src, out_dir=out_dir, dry_run=False)
    assert res["delta"]["fixed_by_code"] == {"MERS_MATTE_VIOLATION": 1, "MERS_WRONG_MODE": 1}
    assert res["delta"]["findings_after"] == 0
    fixed_info = pa._decode_png(out_dir / "RP" / "textures" / "entity" / "bot_mers.png", load_pixels=True)
    assert fixed_info.mode == "RGBA"
    assert fixed_info.pixels is not None and fixed_info.pixels[0] == (112, 10, 168, 255)


def test_lang_header_added_once_and_preserves_existing_entries(tmp_path: Path):
    src = tmp_path / "lang_existing"
    r0._create_clean_fixture(src)
    (src / "BP" / "items").mkdir(parents=True, exist_ok=True)
    (src / "BP" / "items" / "one.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:item_one"}}}),
        encoding="utf-8",
    )
    (src / "BP" / "items" / "two.json").write_text(
        json.dumps({"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:item_two"}}}),
        encoding="utf-8",
    )
    lang_p = src / "RP" / "texts" / "en_US.lang"
    lang_p.write_text("entity.bench:bot.name=My Bot\nitem.spawn_egg.entity.bench:bot.name=Spawn My Bot", encoding="utf-8")

    out_dir = tmp_path / "lang_existing_fixed"
    af.autofix_pack(src, out_dir=out_dir, dry_run=False)
    text = (out_dir / "RP" / "texts" / "en_US.lang").read_text(encoding="utf-8")
    assert text.startswith("entity.bench:bot.name=My Bot\n")
    assert text.count("# Auto-generated draft lang entries") == 1
    assert "item.bench:item_one.name=Item One" in text
    assert "item.bench:item_two.name=Item Two" in text

