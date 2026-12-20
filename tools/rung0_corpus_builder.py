#!/usr/bin/env python3
"""Synthetic 20-Pack Rung-0 Regression Corpus Generator & Evaluator.

Pure Python (standard library only). Builds a deterministic, self-contained
20-pack regression corpus in `.forge2/rung0_corpus/` covering clean baselines,
flush contacts, and defect classes across `rig_audit_alpha`, `pbr_audit_alpha`,
and `bp_contract_audit_alpha`.

Evaluates:
  1. `rung0_gate_runner` across all 20 packs -> per-defect-class confusion
     matrix (TP, FP, FN, TN, precision, recall, F1).
  2. Determinism -> builds and evaluates twice, asserting byte-identical
     SHA-256 hashes for BOTH the generated corpus file tree AND the normalized
     evaluation report across 2 consecutive runs.
  3. `rung0_autofix_alpha` (strictly dry-run / ephemeral copy) across all 20
     packs -> full before/after defect reduction table.

Writes `.forge2/rung0_corpus_report.{json,md}`.

Exit codes:
  0 = 100% precision, 100% recall, and 100% deterministic
  2 = precision/recall mismatch or nondeterminism detected
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import rung0_autofix_alpha as af  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402

SCHEMA_VERSION = "rung0_corpus_report/v1"
DEFAULT_CORPUS_DIR = _REPO_ROOT / ".forge2" / "rung0_corpus"
DEFAULT_REPORT_DIR = _REPO_ROOT / ".forge2"

PackMutator = Callable[[Path], None]


# ---------------------------------------------------------------------------
# Pure-stdlib PNG & JSON helpers
# ---------------------------------------------------------------------------

def _write_png_rgb(path: Path, w: int, h: int, rgb: Tuple[int, int, int]) -> None:
    def _chunk(ct: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ct + payload + struct.pack(">I", zlib.crc32(ct + payload) & 0xFFFFFFFF)

    path.parent.mkdir(parents=True, exist_ok=True)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, level=9)) + _chunk(b"IEND", b""))


def _write_png_rgba(path: Path, w: int, h: int, rgba: Tuple[int, int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(af._encode_png_rgba(w, h, [rgba] * (w * h)))


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _add_texture_set(
    root: Path,
    stem: str,
    *,
    subdir: str = "entity",
    size: Tuple[int, int] = (16, 16),
    albedo_rgba: Tuple[int, int, int, int] = (100, 120, 140, 255),
    mers_rgba: Tuple[int, int, int, int] = (64, 0, 204, 255),
    normal_size: Optional[Tuple[int, int]] = None,
    include_heightmap: bool = False,
    wire_relief: str = "normal",
    format_version: str = "1.21.30",
) -> Path:
    tdir = root / "RP" / "textures" / subdir
    _write_png_rgba(tdir / f"{stem}.png", size[0], size[1], albedo_rgba)
    _write_png_rgba(tdir / f"{stem}_mers.png", size[0], size[1], mers_rgba)
    nsz = normal_size or size
    ts_body: Dict[str, Any] = {
        "color": stem,
        "metalness_emissive_roughness_subsurface": f"{stem}_mers",
    }
    if wire_relief in ("normal", "both"):
        _write_png_rgba(tdir / f"{stem}_normal.png", nsz[0], nsz[1], (128, 128, 255, 255))
        ts_body["normal"] = f"{stem}_normal"
    if include_heightmap or wire_relief in ("heightmap", "both"):
        _write_png_rgba(tdir / f"{stem}_heightmap.png", size[0], size[1], (128, 128, 128, 255))
        if wire_relief in ("heightmap", "both"):
            ts_body["heightmap"] = f"{stem}_heightmap"
    ts_path = tdir / f"{stem}.texture_set.json"
    _write_json(ts_path, {"format_version": format_version, "minecraft:texture_set": ts_body})
    return ts_path


# ---------------------------------------------------------------------------
# 20-pack mutation definitions
# ---------------------------------------------------------------------------

def _m_noop(_root: Path) -> None:
    pass


def _m_clean_flush_contacts(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    doc = _read_json(geo_p)
    doc["minecraft:geometry"][0]["bones"].append(
        {
            "name": "arm_group",
            "parent": "root",
            "pivot": [0, 4, 0],
            "rotation": [0, 30, 0],
            "cubes": [
                {"origin": [0, 4, 0], "size": [2, 2, 2], "uv": [0, 32]},
                {"origin": [2, 4, 0], "size": [2, 2, 2], "uv": [8, 32]},
                {"origin": [0, 6, 0], "size": [2, 2, 2], "uv": [16, 32]},
            ],
        }
    )
    _write_json(geo_p, doc)


def _m_clean_multibone_heightmap(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    doc = _read_json(geo_p)
    doc["minecraft:geometry"][0]["bones"].extend(
        [
            {"name": "left_arm", "parent": "root", "pivot": [4, 6, 0], "cubes": [{"origin": [4, 4, 0], "size": [2, 4, 2], "uv": [32, 0]}]},
            {"name": "right_arm", "parent": "root", "pivot": [-4, 6, 0], "cubes": [{"origin": [-6, 4, 0], "size": [2, 4, 2], "uv": [40, 0]},
                                                                           {"origin": [-4, 4, 0], "size": [4, 4, 2], "uv": [40, 8]}]},  # shoulder touches the torso so the joint is attached
        ]
    )
    _write_json(geo_p, doc)
    _add_texture_set(root, "crate", subdir="blocks", wire_relief="heightmap", mers_rgba=(40, 0, 210, 255))
    _write_json(root / "BP" / "blocks" / "crate.json", {"format_version": "1.21.30", "minecraft:block": {"description": {"identifier": "bench:crate"}}})
    _write_json(root / "BP" / "items" / "wrench.json", {"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:wrench"}}})
    lang_p = root / "RP" / "texts" / "en_US.lang"
    lang_p.write_text(
        lang_p.read_text(encoding="utf-8") + "tile.bench:crate.name=Bench Crate\nitem.bench:wrench.name=Bench Wrench\n",
        encoding="utf-8",
    )


def _m_rig_coplanar_zfight(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    doc = _read_json(geo_p)
    doc["minecraft:geometry"][0]["bones"][0]["cubes"].append(
        {"origin": [1, 1, 0], "size": [2, 2, 4], "uv": [0, 16]}
    )
    _write_json(geo_p, doc)


def _m_rig_bone_cycle(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    doc = _read_json(geo_p)
    doc["minecraft:geometry"][0]["bones"].extend(
        [
            {"name": "cyc_a", "parent": "cyc_b", "pivot": [0, 0, 0], "cubes": []},
            {"name": "cyc_b", "parent": "cyc_a", "pivot": [0, 0, 0], "cubes": []},
            {"name": "orphan", "parent": "missing_parent", "pivot": [0, 0, 0], "cubes": []},
            {"name": "dup", "pivot": [0, 0, 0], "cubes": []},
            {"name": "dup", "pivot": [0, 0, 0], "cubes": []},
        ]
    )
    _write_json(geo_p, doc)


def _m_rig_degenerate_cubes(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    doc = _read_json(geo_p)
    doc["minecraft:geometry"][0]["bones"][0]["cubes"].extend(
        [
            {"origin": [20, 0, 0], "size": [4, 0, 4], "uv": [0, 0]},
            {"origin": [30, 0, 0], "size": [0, 0, 4], "uv": [0, 0]},
            {"origin": [40, 0, 0], "size": [2, 2, 2], "pivot": "bad", "rotation": [1, 2], "uv": [0, 0]},
        ]
    )
    _write_json(geo_p, doc)


def _m_rig_pivot_warnings(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    doc = _read_json(geo_p)
    doc["minecraft:geometry"][0]["bones"].extend(
        [
            {"name": "left_leg", "parent": "root", "pivot": [4, -0.4, 0], "cubes": []},  # still below zero, within 0.5 px of the torso
            {"name": "right_leg", "parent": "root", "pivot": [4, 2, 0], "cubes": []},
        ]
    )
    _write_json(geo_p, doc)


def _m_rig_molang_deprecated(root: Path) -> None:
    rc_p = root / "RP" / "render_controllers" / "bot.render_controllers.json"
    rc = _read_json(rc_p)
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [{"*": "!q.is_first_person"}]
    _write_json(rc_p, rc)
    anim_p = root / "RP" / "animations" / "bot.animation.json"
    anim = _read_json(anim_p)
    anim["animations"]["animation.bench_bot.idle"]["bones"] = {"root": {"scale": "query.is_first_person ? 0.5 : 1.0"}}
    _write_json(anim_p, anim)


def _m_rig_molang_malformed(root: Path) -> None:
    rc_p = root / "RP" / "render_controllers" / "bot.render_controllers.json"
    rc = _read_json(rc_p)
    rc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [
        {"head": "qry.life_time > 1"},
        {"body": "q."},
        {"arm": "math.sin(q.anim_time"},
    ]
    _write_json(rc_p, rc)


def _m_pbr_missing_mers(root: Path) -> None:
    (root / "RP" / "textures" / "entity" / "bot_mers.png").unlink()
    ts_p = root / "RP" / "textures" / "entity" / "bot.texture_set.json"
    ts = _read_json(ts_p)
    ts["format_version"] = "1.16.100"
    _write_png_rgba(root / "RP" / "textures" / "entity" / "bot_heightmap.png", 16, 16, (128, 128, 128, 255))
    ts["minecraft:texture_set"]["heightmap"] = "bot_heightmap"
    _write_json(ts_p, ts)


def _m_pbr_non_pot_and_dim_mismatch(root: Path) -> None:
    _add_texture_set(root, "odd_prop", size=(18, 18), mers_rgba=(64, 0, 204, 255))
    _add_texture_set(root, "mismatch_prop", size=(16, 16), normal_size=(32, 32), mers_rgba=(64, 0, 204, 255))


def _m_pbr_clipped_and_matte(root: Path) -> None:
    # Clipped G=255 channel only (stays matte-legal so autofix leaves clip finding visible).
    _add_texture_set(root, "clipped_em", mers_rgba=(40, 255, 204, 255))
    # Glossy + over-metal violation (fixed cleanly by autofix clamping).
    _add_texture_set(root, "glossy_metal", mers_rgba=(210, 0, 40, 255))


def _m_pbr_zero_and_wrong_mode(root: Path) -> None:
    _add_texture_set(root, "pure_zero", mers_rgba=(0, 0, 0, 0))
    _add_texture_set(root, "zero_rough", mers_rgba=(40, 0, 0, 255))
    _add_texture_set(root, "rgb_mode", mers_rgba=(40, 0, 204, 255))
    _write_png_rgb(root / "RP" / "textures" / "entity" / "rgb_mode_mers.png", 16, 16, (40, 0, 204))
    (root / "RP" / "textures" / "entity" / "corrupt_mers.png").write_bytes(b"not-a-png")


def _m_pbr_atlas_and_blocks(root: Path) -> None:
    _write_json(
        root / "RP" / "textures" / "terrain_texture.json",
        {"texture_data": {"missing_tile": {"textures": "textures/blocks/does_not_exist"}}},
    )
    _write_json(
        root / "RP" / "blocks.json",
        {"format_version": [1, 1, 0], "bench:ghost_block": {"textures": "undefined_key"}},
    )
    _write_json(
        root / "RP" / "textures" / "entity" / "no_color.texture_set.json",
        {"format_version": "1.21.30", "minecraft:texture_set": {"metalness_emissive_roughness_subsurface": [10, 0, 200, 255]}},
    )
    _add_texture_set(root, "dual_pbr", mers_rgba=(40, 0, 204, 255))
    _write_png_rgba(root / "RP" / "textures" / "entity" / "dual_pbr_mer.png", 16, 16, (40, 0, 204, 255))
    dm_ts_p = root / "RP" / "textures" / "entity" / "dual_pbr.texture_set.json"
    dm_ts = _read_json(dm_ts_p)
    dm_ts["minecraft:texture_set"]["metalness_emissive_roughness"] = "dual_pbr_mer"
    _write_json(dm_ts_p, dm_ts)


def _m_bp_broken_manifest_links(root: Path) -> None:
    bp_p = root / "BP" / "manifest.json"
    bp = _read_json(bp_p)
    bp["format_version"] = 1
    bp["header"]["min_engine_version"] = [1, 2]
    bp["modules"][0]["version"] = [1, 0, 1]
    bp["dependencies"][0]["uuid"] = "99999999-9999-4999-8999-999999999999"
    bp["dependencies"][0]["version"] = [2, 0, 0]
    bp["dependencies"][1]["version"] = "1.14.0-beta"
    _write_json(bp_p, bp)


def _m_bp_duplicate_and_invalid_uuids(root: Path) -> None:
    dup_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    bp_p = root / "BP" / "manifest.json"
    rp_p = root / "RP" / "manifest.json"
    bp = _read_json(bp_p)
    rp = _read_json(rp_p)
    bad_bp_hdr = "1320010e-9ca7-5a64-ab8a-27bff41a8245"
    bad_rp_hdr = "f30e3a9f-98ad-57cc-b5c3-25905cae41ee"
    bp["header"]["uuid"] = bad_bp_hdr
    bp["modules"][0]["uuid"] = dup_uuid
    bp["dependencies"][0]["uuid"] = bad_rp_hdr
    rp["header"]["uuid"] = bad_rp_hdr
    rp["modules"][0]["uuid"] = dup_uuid
    rp["dependencies"] = [{"uuid": bad_bp_hdr, "version": [1, 0, 0]}]
    _write_json(bp_p, bp)
    _write_json(rp_p, rp)


def _m_bp_dangling_entity_refs(root: Path) -> None:
    ent_p = root / "RP" / "entity" / "bot.entity.json"
    ent = _read_json(ent_p)
    desc = ent["minecraft:client_entity"]["description"]
    desc["identifier"] = "BadId"
    desc["geometry"]["missing"] = "geometry.nope"
    desc["textures"]["missing"] = "textures/entity/nope"
    desc["render_controllers"].append("controller.render.nope")
    desc["animations"]["bad_anim"] = "animation.bench_bot.nope"
    desc["animations"]["bad_ctrl"] = "controller.animation.bench_bot.nope"
    desc["scripts"]["animate"].append("undeclared_key")
    _write_json(ent_p, ent)


def _m_bp_empty_anim_controllers(root: Path) -> None:
    ctrl_p = root / "RP" / "animation_controllers" / "bot.animation_controllers.json"
    doc = _read_json(ctrl_p)
    doc["animation_controllers"]["controller.animation.bench_bot.empty"] = {"states": {}}
    doc["animation_controllers"]["controller.animation.bench_bot.main"]["states"]["blank"] = {}
    doc["animation_controllers"]["controller.animation.bench_bot.main"]["states"]["default"]["transitions"] = [
        {"nonexistent_state": "1.0"}
    ]
    _write_json(ctrl_p, doc)


def _m_bp_lang_defects(root: Path) -> None:
    _write_json(root / "BP" / "blocks" / "lamp.json", {"format_version": "1.21.30", "minecraft:block": {"description": {"identifier": "bench:lamp"}}})
    _write_json(root / "BP" / "items" / "key.json", {"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:key"}}})
    lang_p = root / "RP" / "texts" / "en_US.lang"
    lang_p.write_text(
        "entity.bench:bot.name=Bench Bot\nentity.bench:bot.name=Bench Bot Dup\nitem.spawn_egg.entity.bench:bot.name=Spawn Bench Bot\n",
        encoding="utf-8",
    )


def _m_mixed_multi_defect(root: Path) -> None:
    # Auto-fixable defects (all 4 classes):
    bp_p = root / "BP" / "manifest.json"
    rp_p = root / "RP" / "manifest.json"
    bp = _read_json(bp_p)
    rp = _read_json(rp_p)
    bad_bp = "1320010e-9ca7-5a64-ab8a-27bff41a8245"
    bad_rp = "f30e3a9f-98ad-57cc-b5c3-25905cae41ee"
    bp["header"]["uuid"] = bad_bp
    bp["dependencies"][0]["uuid"] = bad_rp
    rp["header"]["uuid"] = bad_rp
    rp["dependencies"] = [{"uuid": bad_bp, "version": [1, 0, 0]}]
    _write_json(bp_p, bp)
    _write_json(rp_p, rp)
    _m_rig_molang_deprecated(root)
    _add_texture_set(root, "shiny_trim", mers_rgba=(200, 0, 45, 255))
    _write_json(root / "BP" / "items" / "badge.json", {"format_version": "1.21.30", "minecraft:item": {"description": {"identifier": "bench:badge"}}})
    # Manual non-autofixable defects:
    _m_rig_coplanar_zfight(root)
    _add_texture_set(root, "odd_badge", size=(18, 18), mers_rgba=(40, 0, 204, 255))
    ent_p = root / "RP" / "entity" / "bot.entity.json"
    ent = _read_json(ent_p)
    ent["minecraft:client_entity"]["description"]["geometry"]["ghost"] = "geometry.ghost"
    _write_json(ent_p, ent)
    ctrl_p = root / "RP" / "animation_controllers" / "bot.animation_controllers.json"
    ctrl = _read_json(ctrl_p)
    ctrl["animation_controllers"]["controller.animation.bench_bot.main"]["states"]["idle_empty"] = {}
    _write_json(ctrl_p, ctrl)


CORPUS_SPECS: Tuple[Tuple[str, str, Tuple[str, ...], PackMutator], ...] = (
    ("01_clean_baseline", "Clean baseline BP/RP pack", (), _m_noop),
    ("02_clean_flush_contacts", "Clean rotated abutting flush contacts", (), _m_clean_flush_contacts),
    ("03_clean_multibone_heightmap", "Clean mirrored rig, heightmap relief, block/item/lang", (), _m_clean_multibone_heightmap),
    ("04_rig_coplanar_zfight", "Coplanar overlapping faces Z-fight", ("COPLANAR_Z_FIGHT",), _m_rig_coplanar_zfight),
    ("05_rig_bone_cycle", "Bone parent cycle, orphan parent, duplicate bone", ("BONE_PARENT_CYCLE", "DUPLICATE_BONE_NAME", "ORPHAN_BONE_PARENT"), _m_rig_bone_cycle),
    ("06_rig_degenerate_cubes", "Zero-volume, degenerate, invalid pivot & rotation", ("DEGENERATE_CUBE", "INVALID_PIVOT", "INVALID_ROTATION", "ZERO_VOLUME_CUBE"), _m_rig_degenerate_cubes),
    ("07_rig_pivot_warnings", "Negative Y pivot & inverted mirror pivot", ("INVERTED_MIRROR_PIVOT", "NEGATIVE_Y_PIVOT"), _m_rig_pivot_warnings),
    ("08_rig_molang_deprecated", "Deprecated q.is_first_person / query.is_first_person", ("DEPRECATED_MOLANG_QUERY",), _m_rig_molang_deprecated),
    ("09_rig_molang_malformed", "Malformed Molang prefix, trailing dot, unbalanced parens", ("MALFORMED_MOLANG_QUERY",), _m_rig_molang_malformed),
    ("10_pbr_missing_mers", "Missing MERS PNG, dual normal+heightmap, old format_version", ("MISSING_TEXTURE_FILE", "PBR_DUAL_NORMAL_HEIGHT_CONFLICT", "TEXTURE_SET_VERSION_MISMATCH"), _m_pbr_missing_mers),
    ("11_pbr_non_pot_and_dim_mismatch", "Non-POT 18x18 texture & 16x16 vs 32x32 mismatch", ("NON_POW2_TEXTURE", "TEXTURE_DIMENSION_MISMATCH"), _m_pbr_non_pot_and_dim_mismatch),
    ("12_pbr_clipped_and_matte", "Clipped G=255 MERS & matte-violating glossy/over-metal MERS", ("MERS_CLIPPED_CHANNEL", "MERS_MATTE_VIOLATION"), _m_pbr_clipped_and_matte),
    ("13_pbr_zero_and_wrong_mode", "Pure-zero MERS, zero roughness, RGB mode, corrupt PNG", ("CORRUPT_PNG", "MERS_MATTE_VIOLATION", "MERS_PURE_ZERO_IMAGE", "MERS_WRONG_MODE", "MERS_ZERO_ROUGHNESS"), _m_pbr_zero_and_wrong_mode),
    ("14_pbr_atlas_and_blocks", "Missing atlas/block key, missing color, inline MERS, MERS+MER", ("CONFLICTING_MERS_KEYS", "MISSING_ATLAS_TEXTURE", "MISSING_BLOCK_TEXTURE_KEY", "MISSING_COLOR_REF", "UNIFORM_INLINE_MERS"), _m_pbr_atlas_and_blocks),
    ("15_bp_broken_manifest_links", "Broken dep UUID/ver, missing RP dep, beta script, old format, invalid semver, mod ver mismatch", ("BROKEN_PACK_DEPENDENCY", "INVALID_MANIFEST_FORMAT_VERSION", "INVALID_SEMVER", "MISSING_RP_DEPENDENCY", "MODULE_VERSION_MISMATCH", "UNSTABLE_SCRIPT_MODULE"), _m_bp_broken_manifest_links),
    ("16_bp_duplicate_and_invalid_uuids", "Invalid UUIDv5 linked across BP/RP plus duplicate valid UUIDv4", ("DUPLICATE_MANIFEST_UUID", "INVALID_MANIFEST_UUID"), _m_bp_duplicate_and_invalid_uuids),
    ("17_bp_dangling_entity_refs", "Dangling geo/tex/rc/anim/ctrl/animate refs & invalid identifier", ("DANGLING_ANIMATION_CONTROLLER_REF", "DANGLING_ANIMATION_REF", "DANGLING_GEOMETRY_REF", "DANGLING_RENDER_CONTROLLER_REF", "DANGLING_SCRIPT_ANIMATE_KEY", "INVALID_IDENTIFIER", "MISSING_ENTITY_TEXTURE"), _m_bp_dangling_entity_refs),
    ("18_bp_empty_anim_controllers", "Empty controller, empty state, dead transition target", ("DEAD_CONTROLLER_TRANSITION", "EMPTY_ANIMATION_CONTROLLER", "EMPTY_CONTROLLER_STATE"), _m_bp_empty_anim_controllers),
    ("19_bp_lang_defects", "Missing block/item lang keys & duplicate lang key", ("DUPLICATE_LANG_KEY", "MISSING_LANG_KEY"), _m_bp_lang_defects),
    ("20_mixed_multi_defect", "Mixed pack: all 4 auto-fixable classes + 4 manual defects", ("COPLANAR_Z_FIGHT", "DANGLING_GEOMETRY_REF", "DEPRECATED_MOLANG_QUERY", "EMPTY_CONTROLLER_STATE", "INVALID_MANIFEST_UUID", "MERS_MATTE_VIOLATION", "MISSING_LANG_KEY", "NON_POW2_TEXTURE"), _m_mixed_multi_defect),
)


# ---------------------------------------------------------------------------
# Builder, tree hashing, evaluation & confusion matrix
# ---------------------------------------------------------------------------

def _hash_directory_tree(root: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(hashlib.sha256(path.read_bytes()).digest())
        h.update(b"\n")
    return h.hexdigest()


def build_corpus(corpus_dir: Path) -> Dict[str, Any]:
    """Generate all 20 deterministic synthetic packs and `corpus_manifest.json`."""
    if corpus_dir.exists():
        shutil.rmtree(corpus_dir)
    corpus_dir.mkdir(parents=True, exist_ok=True)

    entries: List[Dict[str, Any]] = []
    for pack_id, description, expected_codes, mutator in CORPUS_SPECS:
        pdir = corpus_dir / pack_id
        r0._create_clean_fixture(pdir)
        mutator(pdir)
        entries.append(
            {
                "pack_id": pack_id,
                "description": description,
                "expected_codes": sorted(expected_codes),
            }
        )

    manifest = {
        "schema": "rung0_corpus_manifest/v1",
        "pack_count": len(entries),
        "packs": entries,
    }
    _write_json(corpus_dir / "corpus_manifest.json", manifest)
    return manifest


def _evaluate_corpus_once(corpus_dir: Path) -> Dict[str, Any]:
    manifest = _read_json(corpus_dir / "corpus_manifest.json")
    pack_results: List[Dict[str, Any]] = []
    all_classes: Set[str] = set()
    observed_by_pack: Dict[str, Set[str]] = {}
    expected_by_pack: Dict[str, Set[str]] = {}
    autofix_rows: List[Dict[str, Any]] = []
    timings_ms: List[float] = []

    for entry in manifest["packs"]:
        pid = entry["pack_id"]
        expected = set(entry["expected_codes"])
        pdir = corpus_dir / pid

        t0 = time.perf_counter()
        verdict = r0.run_rung0_gate(pdir)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        timings_ms.append(elapsed_ms)

        flat = af._flatten_findings(verdict)
        observed = {f["code"] for f in flat}
        all_classes.update(expected)
        all_classes.update(observed)
        expected_by_pack[pid] = expected
        observed_by_pack[pid] = observed

        af_res = af.autofix_pack(pdir, dry_run=True, seed_prefix=f"corpus:{pid}")
        d = af_res["delta"]

        pack_results.append(
            {
                "pack_id": pid,
                "description": entry["description"],
                "expected_codes": sorted(expected),
                "observed_codes": sorted(observed),
                "false_positives": sorted(observed - expected),
                "false_negatives": sorted(expected - observed),
                "exact_match": expected == observed,
                "status": verdict["status"],
                "findings_total": len(flat),
                "elapsed_ms": elapsed_ms,
            }
        )
        autofix_rows.append(
            {
                "pack_id": pid,
                "status_before": d["status_before"],
                "status_after": d["status_after"],
                "findings_before": d["findings_before"],
                "findings_after": d["findings_after"],
                "fail_before": d["fail_before"],
                "fail_after": d["fail_after"],
                "warn_before": d["warn_before"],
                "warn_after": d["warn_after"],
                "fixed_count": d["fixed_count"],
                "remaining_count": d["remaining_count"],
                "patches_generated": d["patches_generated"],
                "patch_manifest_sha256": af_res["patch_manifest_sha256"],
            }
        )

    n_packs = len(manifest["packs"])
    confusion: List[Dict[str, Any]] = []
    tot_tp = tot_fp = tot_fn = 0
    for code in sorted(all_classes):
        tp = fp = fn = tn = 0
        for entry in manifest["packs"]:
            pid = entry["pack_id"]
            in_exp = code in expected_by_pack[pid]
            in_obs = code in observed_by_pack[pid]
            if in_exp and in_obs:
                tp += 1
            elif not in_exp and in_obs:
                fp += 1
            elif in_exp and not in_obs:
                fn += 1
            else:
                tn += 1
        tot_tp += tp
        tot_fp += fp
        tot_fn += fn
        prec = tp / (tp + fp) if (tp + fp) else 1.0
        rec = tp / (tp + fn) if (tp + fn) else 1.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 1.0
        confusion.append(
            {
                "defect_code": code,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
                "precision": round(prec, 4),
                "recall": round(rec, 4),
                "f1": round(f1, 4),
            }
        )

    micro_p = tot_tp / (tot_tp + tot_fp) if (tot_tp + tot_fp) else 1.0
    micro_r = tot_tp / (tot_tp + tot_fn) if (tot_tp + tot_fn) else 1.0
    micro_f1 = (2 * micro_p * micro_r / (micro_p + micro_r)) if (micro_p + micro_r) else 1.0

    # Deterministic payload (excludes volatile wall-clock timings).
    det_payload = {
        "packs": [{k: v for k, v in r.items() if k != "elapsed_ms"} for r in pack_results],
        "confusion_matrix": confusion,
        "autofix_table": autofix_rows,
    }
    eval_sha256 = hashlib.sha256(json.dumps(det_payload, sort_keys=True).encode("utf-8")).hexdigest()

    sorted_t = sorted(timings_ms)
    p95_idx = min(len(sorted_t) - 1, max(0, int(round(0.95 * len(sorted_t) + 0.5)) - 1)) if sorted_t else 0

    return {
        "n_packs": n_packs,
        "defect_classes_covered": len(confusion),
        "exact_pack_matches": sum(1 for r in pack_results if r["exact_match"]),
        "micro_precision": round(micro_p, 4),
        "micro_recall": round(micro_r, 4),
        "micro_f1": round(micro_f1, 4),
        "tot_tp": tot_tp,
        "tot_fp": tot_fp,
        "tot_fn": tot_fn,
        "eval_sha256": eval_sha256,
        "latency_ms": {
            "min": round(min(timings_ms), 3) if timings_ms else 0.0,
            "mean": round(sum(timings_ms) / max(1, len(timings_ms)), 3),
            "p95": round(sorted_t[p95_idx], 3) if sorted_t else 0.0,
            "max": round(max(timings_ms), 3) if timings_ms else 0.0,
            "total": round(sum(timings_ms), 3),
        },
        "packs": pack_results,
        "confusion_matrix": confusion,
        "autofix_table": autofix_rows,
    }


def _render_markdown(report: Dict[str, Any]) -> str:
    s = report["summary"]
    det = report["determinism"]
    lat = report["latency_ms"]
    lines: List[str] = [
        "# Rung-0 20-Pack Regression Corpus Report",
        "",
        f"- **Schema:** `{report['schema']}`",
        f"- **Status:** **{report['status']}**",
        f"- **Packs evaluated:** {s['pack_count']} (exact matches: {s['exact_pack_matches']}/{s['pack_count']})",
        f"- **Defect classes covered:** {s['defect_classes_covered']}",
        f"- **Micro Precision / Recall / F1:** {s['micro_precision']:.4f} / {s['micro_recall']:.4f} / {s['micro_f1']:.4f} (TP={s['total_tp']}, FP={s['total_fp']}, FN={s['total_fn']})",
        f"- **Determinism:** tree match=`{det['corpus_tree_match']}`, eval match=`{det['eval_report_match']}`",
        f"  - Corpus tree SHA-256: `{det['corpus_tree_sha256_run1']}`",
        f"  - Evaluation SHA-256: `{det['eval_sha256_run1']}`",
        f"- **Gate latency:** min={lat['min']:.3f} ms, mean={lat['mean']:.3f} ms, p95={lat['p95']:.3f} ms, max={lat['max']:.3f} ms",
        f"- **Autofix total reduction:** {s['autofix_findings_before']} -> {s['autofix_findings_after']} findings ({s['autofix_fixed_total']} fixed, {s['autofix_patches_total']} patches)",
        "",
        "## Confusion Matrix (Per Defect Class)",
        "",
        "| Defect Code | TP | FP | FN | TN | Precision | Recall | F1 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["confusion_matrix"]:
        lines.append(
            f"| `{row['defect_code']}` | {row['tp']} | {row['fp']} | {row['fn']} | {row['tn']} | {row['precision']:.4f} | {row['recall']:.4f} | {row['f1']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## Autofix Before / After Reduction Table",
            "",
            "| Pack | Status Before -> After | Findings Before | Findings After | Fixed | Remaining | Patches |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in report["autofix_table"]:
        lines.append(
            f"| `{row['pack_id']}` | {row['status_before']} -> {row['status_after']} | {row['findings_before']} | {row['findings_after']} | {row['fixed_count']} | {row['remaining_count']} | {row['patches_generated']} |"
        )
    lines.append("")
    return "\n".join(lines)


def build_and_evaluate(
    corpus_dir: Path = DEFAULT_CORPUS_DIR,
    report_dir: Path = DEFAULT_REPORT_DIR,
) -> Dict[str, Any]:
    """Build 20-pack corpus twice, check determinism, evaluate confusion matrix + autofix."""
    build_corpus(corpus_dir)
    tree_hash_1 = _hash_directory_tree(corpus_dir)
    ev1 = _evaluate_corpus_once(corpus_dir)

    with tempfile.TemporaryDirectory(prefix="forge2_corpus_det_") as tmp:
        corpus_dir_2 = Path(tmp) / "rung0_corpus"
        build_corpus(corpus_dir_2)
        tree_hash_2 = _hash_directory_tree(corpus_dir_2)
        ev2 = _evaluate_corpus_once(corpus_dir_2)

    tree_match = tree_hash_1 == tree_hash_2
    eval_match = ev1["eval_sha256"] == ev2["eval_sha256"]
    perfect_pr = (ev1["tot_fp"] == 0 and ev1["tot_fn"] == 0 and ev1["exact_pack_matches"] == ev1["n_packs"])
    overall_ok = tree_match and eval_match and perfect_pr

    af_before = sum(r["findings_before"] for r in ev1["autofix_table"])
    af_after = sum(r["findings_after"] for r in ev1["autofix_table"])
    af_fixed = sum(r["fixed_count"] for r in ev1["autofix_table"])
    af_patches = sum(r["patches_generated"] for r in ev1["autofix_table"])

    report: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": "PASS" if overall_ok else "FAIL",
        "corpus_dir": str(corpus_dir),
        "summary": {
            "pack_count": ev1["n_packs"],
            "exact_pack_matches": ev1["exact_pack_matches"],
            "defect_classes_covered": ev1["defect_classes_covered"],
            "micro_precision": ev1["micro_precision"],
            "micro_recall": ev1["micro_recall"],
            "micro_f1": ev1["micro_f1"],
            "total_tp": ev1["tot_tp"],
            "total_fp": ev1["tot_fp"],
            "total_fn": ev1["tot_fn"],
            "autofix_findings_before": af_before,
            "autofix_findings_after": af_after,
            "autofix_fixed_total": af_fixed,
            "autofix_patches_total": af_patches,
        },
        "determinism": {
            "corpus_tree_match": tree_match,
            "corpus_tree_sha256_run1": tree_hash_1,
            "corpus_tree_sha256_run2": tree_hash_2,
            "eval_report_match": eval_match,
            "eval_sha256_run1": ev1["eval_sha256"],
            "eval_sha256_run2": ev2["eval_sha256"],
        },
        "latency_ms": ev1["latency_ms"],
        "packs": ev1["packs"],
        "confusion_matrix": ev1["confusion_matrix"],
        "autofix_table": ev1["autofix_table"],
    }

    report_dir.mkdir(parents=True, exist_ok=True)
    _write_json(report_dir / "rung0_corpus_report.json", report)
    (report_dir / "rung0_corpus_report.md").write_text(_render_markdown(report), encoding="utf-8")
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build and evaluate the 20-pack synthetic rung-0 regression corpus."
    )
    parser.add_argument(
        "--corpus-dir",
        type=Path,
        default=DEFAULT_CORPUS_DIR,
        help="Destination directory for the 20 synthetic packs (default: .forge2/rung0_corpus).",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=DEFAULT_REPORT_DIR,
        help="Destination directory for rung0_corpus_report.{json,md} (default: .forge2).",
    )
    args = parser.parse_args(argv)

    try:
        report = build_and_evaluate(args.corpus_dir, args.report_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(json.dumps({"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}, indent=2) + "\n")
        return 3

    sys.stdout.write(
        json.dumps(
            {
                "schema": SCHEMA_VERSION,
                "status": report["status"],
                "corpus_dir": report["corpus_dir"],
                "json_report": str(args.report_dir / "rung0_corpus_report.json"),
                "md_report": str(args.report_dir / "rung0_corpus_report.md"),
                "summary": report["summary"],
                "determinism": report["determinism"],
                "latency_ms": report["latency_ms"],
            },
            indent=2,
        )
        + "\n"
    )
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
