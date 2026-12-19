#!/usr/bin/env python3
"""Unified Rung-0 Gate Runner (alpha): rig_audit + pbr_audit + bp_contract_audit.

Pure Python (stdlib only). Emits a single combined deterministic JSON verdict
(`rung0_gate_runner/v1`) shaped for `branch_routing` (`model_validate`,
`render_rig_views`, `studio_build.paint_pbr`, `package_pack`, `project_init`)
without modifying `server.py` or `config/branch_routing.json`.

Also supports `--self-bench`, which executes all 3 auditors twice over a
built-in matrix of synthetic clean + broken packs and reports per-stage
wall-clock milliseconds, expected-vs-actual status accuracy, and SHA-256
determinism hashes.

Exit codes:
  0 = CLEAN (or self-bench 100% matched & deterministic)
  1 = WARN
  2 = FAIL (or self-bench mismatch / nondeterminism)
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import bp_contract_audit_alpha as bca  # noqa: E402
import pbr_audit_alpha as pa  # noqa: E402
import rig_audit_alpha as ra  # noqa: E402

SCHEMA_VERSION = "rung0_gate_runner/v1"
SELF_BENCH_SCHEMA = "rung0_self_bench/v1"

_STATUS_RANK = {"CLEAN": 0, "SKIPPED": 0, "WARN": 1, "FAIL": 2}


def _worst_status(*statuses: str) -> str:
    best = "CLEAN"
    for st in statuses:
        if _STATUS_RANK.get(st, 0) > _STATUS_RANK.get(best, 0):
            best = st
    return best


def _discover_rp_root(target: Path) -> Optional[Path]:
    if target.is_file():
        return None
    if (target / "RP").is_dir():
        return target / "RP"
    if (target / "textures").is_dir() or (target / "models").is_dir() or (target / "blocks.json").is_file():
        return target
    return None


def _discover_rig_files(target: Path, rp_root: Optional[Path]) -> Tuple[List[Path], List[Path], List[Path]]:
    if target.is_file():
        return [target], [], []
    search_root = rp_root if rp_root is not None else target
    geos = sorted(search_root.rglob("*.geo.json"))
    rcs = sorted(search_root.rglob("*.render_controllers.json"))
    anims = sorted(search_root.rglob("*.animation.json"))
    return geos, rcs, anims


def _gate_entry(status: str, reason_code: str) -> Dict[str, Any]:
    return {
        "rung": 0,
        "model_tag": "deterministic",
        "pass": status != "FAIL",
        "status": status,
        "defect_code": reason_code,
    }


def run_rung0_gate(
    target: Path,
    *,
    plane_eps: float = 0.002,
    scales: Sequence[float] = (1.0,),
    allow_flat_planes: bool = False,
    check_matte: bool = True,
    check_pow2: bool = True,
    skip_rig: bool = False,
    skip_pbr: bool = False,
    skip_bp: bool = False,
    geo_override: Optional[Path] = None,
    render_controller_paths: Sequence[Path] = (),
    animation_paths: Sequence[Path] = (),
    timings_out: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Run rig, PBR, and BP contract rung-0 audits over a pack root or `.geo.json` file."""
    if not target.exists():
        raise FileNotFoundError(f"Target path does not exist: {target}")

    rp_root = _discover_rp_root(target)
    t_all0 = time.perf_counter()

    # 1. Rig audit stage
    t0 = time.perf_counter()
    rig_reports: List[Dict[str, Any]] = []
    if not skip_rig:
        geos, auto_rcs, auto_anims = _discover_rig_files(target, rp_root)
        if geo_override is not None:
            geos = [geo_override]
        rcs = list(render_controller_paths) if render_controller_paths else auto_rcs
        anims = list(animation_paths) if animation_paths else auto_anims
        for i, geo_path in enumerate(geos):
            rig_reports.append(
                ra.audit_files(
                    geo_path,
                    render_controller_paths=rcs if i == 0 else (),
                    animation_paths=anims if i == 0 else (),
                    plane_eps=plane_eps,
                    scales=scales,
                    allow_flat_planes=allow_flat_planes,
                )
            )
    rig_ms = (time.perf_counter() - t0) * 1000.0

    if rig_reports:
        rig_status = _worst_status(*(r["status"] for r in rig_reports))
        rig_fail = sum(r["summary"]["fail_count"] for r in rig_reports)
        rig_warn = sum(r["summary"]["warn_count"] for r in rig_reports)
        rig_defect_code = next(
            (r["summary"]["defect_code"] for r in rig_reports if r["summary"]["defect_code"] != "CLEAN"),
            "CLEAN",
        )
        rig_primary = next(
            (r["summary"]["primary_code"] for r in rig_reports if r["summary"]["primary_code"] != "CLEAN"),
            "CLEAN",
        )
        rig_section: Dict[str, Any] = {
            "status": rig_status,
            "geos_scanned": len(rig_reports),
            "fail_count": rig_fail,
            "warn_count": rig_warn,
            "defect_code": rig_defect_code,
            "primary_code": rig_primary,
            "reports": rig_reports,
        }
    else:
        rig_status = "SKIPPED"
        rig_fail = rig_warn = 0
        rig_defect_code = rig_primary = "CLEAN"
        rig_section = {
            "status": "SKIPPED",
            "geos_scanned": 0,
            "fail_count": 0,
            "warn_count": 0,
            "defect_code": "CLEAN",
            "primary_code": "CLEAN",
            "reports": [],
        }

    # 2. PBR audit stage
    t0 = time.perf_counter()
    if not skip_pbr and rp_root is not None:
        pbr_section: Dict[str, Any] = pa.audit_pack_pbr(
            rp_root, check_matte=check_matte, check_pow2=check_pow2
        )
        pbr_status = pbr_section["status"]
        pbr_fail = pbr_section["summary"]["fail_count"]
        pbr_warn = pbr_section["summary"]["warn_count"]
    else:
        pbr_status = "SKIPPED"
        pbr_fail = pbr_warn = 0
        pbr_section = {
            "schema": pa.SCHEMA_VERSION,
            "status": "SKIPPED",
            "root": None,
            "summary": {"total_findings": 0, "fail_count": 0, "warn_count": 0, "primary_code": "CLEAN"},
            "findings": [],
        }
    pbr_ms = (time.perf_counter() - t0) * 1000.0

    # 3. BP contract audit stage
    t0 = time.perf_counter()
    has_manifest = target.is_dir() and (
        (target / "BP" / "manifest.json").is_file()
        or (target / "RP" / "manifest.json").is_file()
        or (target / "manifest.json").is_file()
        or (target / "BP").is_dir()
    )
    if not skip_bp and has_manifest:
        bp_section: Dict[str, Any] = bca.audit_bp_contracts(target)
        bp_status = bp_section["status"]
        bp_fail = bp_section["summary"]["fail_count"]
        bp_warn = bp_section["summary"]["warn_count"]
    else:
        bp_status = "SKIPPED"
        bp_fail = bp_warn = 0
        bp_section = {
            "schema": bca.SCHEMA_VERSION,
            "status": "SKIPPED",
            "root": None,
            "summary": {"total_findings": 0, "fail_count": 0, "warn_count": 0, "primary_code": "CLEAN"},
            "findings": [],
        }
    bp_ms = (time.perf_counter() - t0) * 1000.0
    total_ms = (time.perf_counter() - t_all0) * 1000.0

    if timings_out is not None:
        timings_out["rig_ms"] = round(rig_ms, 3)
        timings_out["pbr_ms"] = round(pbr_ms, 3)
        timings_out["bp_ms"] = round(bp_ms, 3)
        timings_out["total_ms"] = round(total_ms, 3)

    overall_status = _worst_status(rig_status, pbr_status, bp_status)
    pbr_code = pbr_section["summary"].get("primary_code", "CLEAN")
    bp_code = bp_section["summary"].get("primary_code", "CLEAN")

    if rig_status == "FAIL":
        overall_code = rig_defect_code if rig_defect_code != "CLEAN" else rig_primary
    elif pbr_status == "FAIL":
        overall_code = pbr_code
    elif bp_status == "FAIL":
        overall_code = bp_code
    elif overall_status == "WARN":
        overall_code = next((c for c in (rig_primary, pbr_code, bp_code) if c != "CLEAN"), "CLEAN")
    else:
        overall_code = "CLEAN"

    routing_verdicts = {
        "model_validate": _gate_entry(rig_status, rig_defect_code),
        "render_rig_views": _gate_entry(rig_status, rig_defect_code),
        "studio_build.paint_pbr": _gate_entry(pbr_status, pbr_code),
        "package_pack": _gate_entry(overall_status, overall_code),
        "project_init": _gate_entry(bp_status, bp_code),
    }

    return {
        "schema": SCHEMA_VERSION,
        "status": overall_status,
        "target": str(target),
        "summary": {
            "total_fail": rig_fail + pbr_fail + bp_fail,
            "total_warn": rig_warn + pbr_warn + bp_warn,
            "rig_status": rig_status,
            "pbr_status": pbr_status,
            "bp_status": bp_status,
            "defect_code": overall_code,
        },
        "routing_verdicts": routing_verdicts,
        "rig_audit": rig_section,
        "pbr_audit": pbr_section,
        "bp_contract_audit": bp_section,
    }


# ---------------------------------------------------------------------------
# Built-in --self-bench synthetic matrix
# ---------------------------------------------------------------------------

def _bench_png(path: Path, w: int, h: int, rgba: Tuple[int, int, int, int]) -> None:
    def _chunk(ct: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ct + payload + struct.pack(">I", zlib.crc32(ct + payload) & 0xFFFFFFFF)

    path.parent.mkdir(parents=True, exist_ok=True)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(rgba) * w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))


def _create_clean_fixture(root: Path) -> None:
    bp_hdr_uuid = "11111111-1111-4111-8111-111111111111"
    bp_mod_uuid = "22222222-2222-4222-8222-222222222222"
    rp_hdr_uuid = "33333333-3333-4333-8333-333333333333"
    rp_mod_uuid = "44444444-4444-4444-8444-444444444444"

    (root / "BP").mkdir(parents=True, exist_ok=True)
    (root / "RP").mkdir(parents=True, exist_ok=True)
    (root / "BP" / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 2,
                "header": {"name": "bench_bp", "uuid": bp_hdr_uuid, "version": [1, 0, 0], "min_engine_version": [1, 21, 30]},
                "modules": [{"type": "data", "uuid": bp_mod_uuid, "version": [1, 0, 0]}],
                "dependencies": [
                    {"uuid": rp_hdr_uuid, "version": [1, 0, 0]},
                    {"module_name": "@minecraft/server", "version": "1.14.0"},
                ],
            }
        ),
        encoding="utf-8",
    )
    (root / "RP" / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 2,
                "header": {"name": "bench_rp", "uuid": rp_hdr_uuid, "version": [1, 0, 0], "min_engine_version": [1, 21, 30]},
                "modules": [{"type": "resources", "uuid": rp_mod_uuid, "version": [1, 0, 0]}],
            }
        ),
        encoding="utf-8",
    )

    # Geometry (clean abutting cubes)
    (root / "RP" / "models" / "entity").mkdir(parents=True, exist_ok=True)
    (root / "RP" / "models" / "entity" / "bot.geo.json").write_text(
        json.dumps(
            {
                "format_version": "1.12.0",
                "minecraft:geometry": [
                    {
                        "description": {"identifier": "geometry.bench_bot", "texture_width": 64, "texture_height": 64},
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

    # PBR textures (matte MERS)
    _bench_png(root / "RP" / "textures" / "entity" / "bot.png", 16, 16, (100, 120, 140, 255))
    _bench_png(root / "RP" / "textures" / "entity" / "bot_mers.png", 16, 16, (64, 0, 204, 255))
    _bench_png(root / "RP" / "textures" / "entity" / "bot_normal.png", 16, 16, (128, 128, 255, 255))
    (root / "RP" / "textures" / "entity" / "bot.texture_set.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:texture_set": {
                    "color": "bot",
                    "metalness_emissive_roughness_subsurface": "bot_mers",
                    "normal": "bot_normal",
                },
            }
        ),
        encoding="utf-8",
    )

    # Render controller, animation, animation controller, client entity, BP entity, lang
    (root / "RP" / "render_controllers").mkdir(parents=True, exist_ok=True)
    (root / "RP" / "render_controllers" / "bot.render_controllers.json").write_text(
        json.dumps(
            {
                "format_version": "1.8.0",
                "render_controllers": {
                    "controller.render.bench_bot": {
                        "geometry": "Geometry.default",
                        "materials": [{"*": "Material.default"}],
                        "part_visibility": [{"*": "!variable.is_first_person"}],
                        "textures": ["Texture.default"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (root / "RP" / "animations").mkdir(parents=True, exist_ok=True)
    (root / "RP" / "animations" / "bot.animation.json").write_text(
        json.dumps(
            {
                "format_version": "1.8.0",
                "animations": {"animation.bench_bot.idle": {"loop": True}},
            }
        ),
        encoding="utf-8",
    )
    (root / "RP" / "animation_controllers").mkdir(parents=True, exist_ok=True)
    (root / "RP" / "animation_controllers" / "bot.animation_controllers.json").write_text(
        json.dumps(
            {
                "format_version": "1.10.0",
                "animation_controllers": {
                    "controller.animation.bench_bot.main": {
                        "initial_state": "default",
                        "states": {"default": {"animations": ["idle"]}},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (root / "RP" / "entity").mkdir(parents=True, exist_ok=True)
    (root / "RP" / "entity" / "bot.entity.json").write_text(
        json.dumps(
            {
                "format_version": "1.10.0",
                "minecraft:client_entity": {
                    "description": {
                        "identifier": "bench:bot",
                        "geometry": {"default": "geometry.bench_bot"},
                        "textures": {"default": "textures/entity/bot"},
                        "render_controllers": ["controller.render.bench_bot"],
                        "animations": {
                            "idle": "animation.bench_bot.idle",
                            "main": "controller.animation.bench_bot.main",
                        },
                        "scripts": {"animate": ["main"]},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (root / "BP" / "entities").mkdir(parents=True, exist_ok=True)
    (root / "BP" / "entities" / "bot.json").write_text(
        json.dumps(
            {
                "format_version": "1.21.30",
                "minecraft:entity": {"description": {"identifier": "bench:bot", "is_spawnable": True}},
            }
        ),
        encoding="utf-8",
    )
    (root / "RP" / "texts").mkdir(parents=True, exist_ok=True)
    (root / "RP" / "texts" / "en_US.lang").write_text(
        "entity.bench:bot.name=Bench Bot\nitem.spawn_egg.entity.bench:bot.name=Spawn Bench Bot\n",
        encoding="utf-8",
    )


def _normalize_for_hash(obj: Any, base_str: str) -> Any:
    if isinstance(obj, str):
        return obj.replace(base_str, "<FIXTURE>").replace(base_str.replace("\\", "/"), "<FIXTURE>")
    if isinstance(obj, list):
        return [_normalize_for_hash(x, base_str) for x in obj]
    if isinstance(obj, dict):
        return {k: _normalize_for_hash(v, base_str) for k, v in obj.items()}
    return obj


def run_self_bench() -> Dict[str, Any]:
    """Run all 3 rung-0 auditors twice against synthetic clean + broken pack matrix."""
    matrix = [
        ("clean_full_pack", "CLEAN"),
        ("broken_zfight_and_cycle", "FAIL"),
        ("broken_pbr_missing_mers", "FAIL"),
        ("broken_bp_manifest_and_refs", "FAIL"),
        ("warn_deprecated_molang_and_lang", "WARN"),
    ]
    cases: List[Dict[str, Any]] = []
    sum_rig = sum_pbr = sum_bp = sum_total = 0.0

    with tempfile.TemporaryDirectory(prefix="forge2_rung0_bench_") as tmp:
        tmp_root = Path(tmp)
        for name, expected in matrix:
            pdir = tmp_root / name
            _create_clean_fixture(pdir)

            if name == "broken_zfight_and_cycle":
                geo_p = pdir / "RP" / "models" / "entity" / "bot.geo.json"
                geo_doc = json.loads(geo_p.read_text(encoding="utf-8"))
                geo_doc["minecraft:geometry"][0]["bones"].append(
                    {"name": "cyc_a", "parent": "cyc_a", "pivot": [0, 0, 0], "cubes": []}
                )
                geo_doc["minecraft:geometry"][0]["bones"][0]["cubes"].append(
                    {"origin": [1, 1, 0], "size": [2, 2, 4], "uv": [0, 16]}
                )
                geo_p.write_text(json.dumps(geo_doc), encoding="utf-8")
            elif name == "broken_pbr_missing_mers":
                (pdir / "RP" / "textures" / "entity" / "bot_mers.png").unlink()
            elif name == "broken_bp_manifest_and_refs":
                bp_mf_p = pdir / "BP" / "manifest.json"
                bp_mf = json.loads(bp_mf_p.read_text(encoding="utf-8"))
                bp_mf["dependencies"][0]["version"] = [9, 9, 9]
                bp_mf_p.write_text(json.dumps(bp_mf), encoding="utf-8")
            elif name == "warn_deprecated_molang_and_lang":
                rc_p = pdir / "RP" / "render_controllers" / "bot.render_controllers.json"
                rc_doc = json.loads(rc_p.read_text(encoding="utf-8"))
                rc_doc["render_controllers"]["controller.render.bench_bot"]["part_visibility"] = [
                    {"*": "!q.is_first_person"}
                ]
                rc_p.write_text(json.dumps(rc_doc), encoding="utf-8")
                (pdir / "RP" / "texts" / "en_US.lang").write_text("", encoding="utf-8")

            t1: Dict[str, float] = {}
            r1 = run_rung0_gate(pdir, timings_out=t1)
            r2 = run_rung0_gate(pdir)
            h1 = hashlib.sha256(
                json.dumps(_normalize_for_hash(r1, str(pdir)), sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]
            h2 = hashlib.sha256(
                json.dumps(_normalize_for_hash(r2, str(pdir)), sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]

            sum_rig += t1["rig_ms"]
            sum_pbr += t1["pbr_ms"]
            sum_bp += t1["bp_ms"]
            sum_total += t1["total_ms"]

            cases.append(
                {
                    "case": name,
                    "expected": expected,
                    "actual": r1["status"],
                    "matched": r1["status"] == expected,
                    "deterministic": h1 == h2,
                    "hash_run1": h1,
                    "hash_run2": h2,
                    "timings_ms": t1,
                    "defect_code": r1["summary"]["defect_code"],
                    "fail_count": r1["summary"]["total_fail"],
                    "warn_count": r1["summary"]["total_warn"],
                }
            )

    all_matched = all(c["matched"] for c in cases)
    all_det = all(c["deterministic"] for c in cases)
    return {
        "schema": SELF_BENCH_SCHEMA,
        "status": "PASS" if (all_matched and all_det) else "FAIL",
        "all_matched": all_matched,
        "all_deterministic": all_det,
        "cases": cases,
        "totals": {
            "case_count": len(cases),
            "rig_ms": round(sum_rig, 3),
            "pbr_ms": round(sum_pbr, 3),
            "bp_ms": round(sum_bp, 3),
            "total_ms": round(sum_total, 3),
        },
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified rung-0 gate runner (rig_audit + pbr_audit + bp_contract_audit)."
    )
    parser.add_argument("target", nargs="?", type=Path, default=None, help="Pack/RP/project root or .geo.json file.")
    parser.add_argument("--self-bench", action="store_true", help="Run built-in synthetic benchmark & determinism matrix.")
    parser.add_argument("--skip-rig", action="store_true")
    parser.add_argument("--skip-pbr", action="store_true")
    parser.add_argument("--skip-bp", action="store_true")
    parser.add_argument("--geo", type=Path, default=None, help="Override .geo.json path.")
    parser.add_argument("--render-controller", dest="render_controllers", action="append", default=[], type=Path)
    parser.add_argument("--animation", dest="animations", action="append", default=[], type=Path)
    parser.add_argument("--plane-eps", type=float, default=0.002)
    parser.add_argument("--scales", type=ra._parse_scales, default=[1.0])
    parser.add_argument("--allow-flat-planes", action="store_true")
    parser.add_argument("--skip-matte-check", action="store_true")
    parser.add_argument("--skip-pow2-check", action="store_true")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON verdict.")
    args = parser.parse_args(argv)

    if args.self_bench:
        bench = run_self_bench()
        payload = json.dumps(bench, indent=2) + "\n"
        if args.output is not None:
            args.output.write_text(payload, encoding="utf-8")
        else:
            sys.stdout.write(payload)
        return 0 if bench["status"] == "PASS" else 2

    if args.target is None:
        parser.error("target is required unless --self-bench is specified")

    try:
        report = run_rung0_gate(
            args.target,
            plane_eps=args.plane_eps,
            scales=args.scales,
            allow_flat_planes=args.allow_flat_planes,
            check_matte=not args.skip_matte_check,
            check_pow2=not args.skip_pow2_check,
            skip_rig=args.skip_rig,
            skip_pbr=args.skip_pbr,
            skip_bp=args.skip_bp,
            geo_override=args.geo,
            render_controller_paths=args.render_controllers,
            animation_paths=args.animations,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err = {"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}
        sys.stderr.write(json.dumps(err, indent=2) + "\n")
        return 3

    payload = json.dumps(report, indent=2) + "\n"
    if args.output is not None:
        args.output.write_text(payload, encoding="utf-8")
    else:
        sys.stdout.write(payload)

    if report["status"] == "CLEAN":
        return 0
    if report["status"] == "WARN":
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
