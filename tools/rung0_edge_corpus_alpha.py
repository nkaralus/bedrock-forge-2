#!/usr/bin/env python3
"""Edge-Case Rung-0 Regression Corpus Generator & 65/65 Coverage Verifier.

Companion to `tools/rung0_corpus_builder.py` (leaves the Alpha #5 20-pack
corpus and its SHA-256 hashes completely untouched). Pure Python (stdlib only).

Builds 11 deterministic synthetic edge-case packs in `.forge2/rung0_edge_corpus/`
covering all 16 uppercase defect-code literals previously uncovered across:
  - `rig_audit_alpha.py`: `DETACHED_HIERARCHY` (summary `defect_code`),
    `INVALID_ANIMATION`, `INVALID_BONE_SCHEMA`, `INVALID_CUBE_TRANSFORM`,
    `INVALID_GEO_SCHEMA`, `INVALID_RENDER_CONTROLLER`
  - `pbr_audit_alpha.py`: `INVALID_ATLAS_JSON`, `INVALID_BLOCKS_JSON`,
    `INVALID_TEXTURE_REF`, `INVALID_TEXTURE_SET`
  - `bp_contract_audit_alpha.py`: `INVALID_ANIMATION_CONTROLLER`,
    `INVALID_ENTITY_SCHEMA`, `INVALID_JSON`, `INVALID_MANIFEST`,
    `MISSING_LANG_FILE`, `MISSING_MANIFEST`

Evaluates:
  1. Edge-case 11-pack suite (`rung0_gate_runner`) -> exact match per pack.
  2. Base 20-pack suite (`rung0_corpus_builder`, in an ephemeral temp dir so
     `.forge2/rung0_corpus/` is untouched) -> zero regressions check.
  3. Combined 31-pack confusion matrix across ALL uppercase defect-code literals
     discovered in the 3 audit modules (65/65 coverage, 100% P/R/F1).
  4. Determinism -> builds and evaluates twice, asserting byte-identical
     SHA-256 hashes for BOTH the edge corpus tree AND the combined normalized
     evaluation report across 2 consecutive runs.

Writes `.forge2/rung0_edge_corpus_report.{json,md}`.

Exit codes:
  0 = PASS (65/65 covered, 100% P/R/F1, zero regressions, 100% deterministic)
  2 = FAIL (missing code, precision/recall mismatch, or nondeterminism)
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import rung0_autofix_alpha as af  # noqa: E402
import rung0_corpus_builder as cb  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402

SCHEMA_VERSION = "rung0_edge_corpus_report/v1"
DEFAULT_EDGE_CORPUS_DIR = _REPO_ROOT / ".forge2" / "rung0_edge_corpus"
DEFAULT_REPORT_DIR = _REPO_ROOT / ".forge2"

PackMutator = Callable[[Path], None]

AUDIT_MODULES: Tuple[str, ...] = (
    "rig_audit_alpha.py",
    "pbr_audit_alpha.py",
    "bp_contract_audit_alpha.py",
)

# The 16 edge-case codes closed by this companion corpus (15 finding codes +
# 1 rig summary-level defect_code).
EDGE_CODES: Tuple[str, ...] = (
    "DETACHED_HIERARCHY",
    "INVALID_ANIMATION",
    "INVALID_ANIMATION_CONTROLLER",
    "INVALID_ATLAS_JSON",
    "INVALID_BLOCKS_JSON",
    "INVALID_BONE_SCHEMA",
    "INVALID_CUBE_TRANSFORM",
    "INVALID_ENTITY_SCHEMA",
    "INVALID_GEO_SCHEMA",
    "INVALID_JSON",
    "INVALID_MANIFEST",
    "INVALID_RENDER_CONTROLLER",
    "INVALID_TEXTURE_REF",
    "INVALID_TEXTURE_SET",
    "MISSING_LANG_FILE",
    "MISSING_MANIFEST",
)

# Codes reported on `rig.summary.defect_code` rather than `findings[].code`.
SUMMARY_ONLY_CODES: Set[str] = {"DETACHED_HIERARCHY"}


def _discover_audit_code_literals(tools_dir: Path = _THIS_DIR) -> List[str]:
    found: Set[str] = set()
    for fname in AUDIT_MODULES:
        txt = (tools_dir / fname).read_text(encoding="utf-8")
        found.update(re.findall(r'["\']([A-Z]{2,}(?:_[A-Z0-9]+)+)["\']', txt))
    return sorted(found)


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Edge-case pack mutators (each starts from r0._create_clean_fixture)
# ---------------------------------------------------------------------------

def _mut_edge_01_detached_hierarchy(root: Path) -> None:
    geo_p = root / "RP" / "models" / "entity" / "bot.geo.json"
    geo = _read_json(geo_p)
    geo["minecraft:geometry"][0]["bones"].append(
        {
            "name": "crest",
            "parent": "missing_parent",
            "pivot": [0, 8, 0],
            "cubes": [{"origin": [-1, 8, -1], "size": [2, 2, 2], "uv": [0, 0]}],
        }
    )
    # DETACHED_JOINT: pivot 1.000 px outside its parent's cubes and its own cubes nowhere near (compass_core / wheel_hub trap)
    geo["minecraft:geometry"][0]["bones"].append(
        {
            "name": "compass_core",
            "parent": "root",
            "pivot": [4, 5, 2],
            "cubes": [{"origin": [30, 30, 30], "size": [2, 2, 2], "uv": [0, 8]}],
        }
    )
    _write_json(geo_p, geo)


def _mut_edge_02_invalid_geo_schema(root: Path) -> None:
    _write_json(
        root / "RP" / "models" / "entity" / "bad_empty.geo.json",
        {"format_version": "1.12.0", "minecraft:geometry": []},
    )


def _mut_edge_03_invalid_bone_and_cube_schema(root: Path) -> None:
    _write_json(
        root / "RP" / "models" / "entity" / "bad_schema.geo.json",
        {
            "format_version": "1.12.0",
            "minecraft:geometry": [
                {
                    "description": {"identifier": "geometry.bench.bad_schema"},
                    "bones": [
                        "not_a_dict",
                        {
                            "name": "bad_cube_bone",
                            "pivot": [0, 0, 0],
                            "cubes": [{"origin": [0, 0], "size": [1, 1, 1]}],
                        },
                    ],
                }
            ],
        },
    )


def _mut_edge_04_invalid_rc_and_anim(root: Path) -> None:
    _write_json(
        root / "RP" / "render_controllers" / "bad.render_controllers.json",
        {"format_version": "1.8.0", "render_controllers": []},
    )
    _write_json(
        root / "RP" / "animations" / "bad.animation.json",
        {"format_version": "1.8.0", "animations": []},
    )


def _mut_edge_05_invalid_texture_set_and_ref(root: Path) -> None:
    (root / "RP" / "textures" / "entity" / "corrupt_set.texture_set.json").write_text(
        "{not valid json", encoding="utf-8"
    )
    _write_json(
        root / "RP" / "textures" / "entity" / "bad_ref.texture_set.json",
        {
            "format_version": "1.21.30",
            "minecraft:texture_set": {
                "color": "bot",
                "metalness_emissive_roughness_subsurface": 123,
            },
        },
    )


def _mut_edge_06_invalid_atlas_and_blocks(root: Path) -> None:
    _write_json(
        root / "RP" / "textures" / "terrain_texture.json",
        {"resource_pack_name": "bench"},
    )
    _write_json(root / "RP" / "blocks.json", [])


def _mut_edge_07_invalid_anim_ctrl_and_entity_schema(root: Path) -> None:
    _write_json(
        root / "RP" / "animation_controllers" / "bad.animation_controllers.json",
        {
            "format_version": "1.10.0",
            "animation_controllers": {"controller.animation.bench.bad": "not_a_dict"},
        },
    )
    _write_json(
        root / "RP" / "entity" / "bad.entity.json",
        {"format_version": "1.10.0", "minecraft:client_entity": {}},
    )


def _mut_edge_08_invalid_json(root: Path) -> None:
    items_dir = root / "BP" / "items"
    items_dir.mkdir(parents=True, exist_ok=True)
    (items_dir / "corrupt.json").write_text("{broken json", encoding="utf-8")


def _mut_edge_09_invalid_manifest(root: Path) -> None:
    rp_mf_p = root / "RP" / "manifest.json"
    rp_mf = _read_json(rp_mf_p)
    rp_mf.pop("modules", None)
    _write_json(rp_mf_p, rp_mf)


def _mut_edge_10_missing_lang_file(root: Path) -> None:
    (root / "RP" / "texts" / "en_US.lang").unlink()


def _mut_edge_11_missing_manifest(root: Path) -> None:
    (root / "BP" / "manifest.json").unlink()


# Tuple: (pack_id, description, expected_finding_codes, expected_summary_codes, mutator)
EDGE_SPECS: Tuple[Tuple[str, str, Tuple[str, ...], Tuple[str, ...], PackMutator], ...] = (
    (
        "edge_01_rig_detached_hierarchy",
        "Orphan bone parent and a joint pivot detached from its parent emit the DETACHED_HIERARCHY summary defect_code",
        ("DETACHED_JOINT", "ORPHAN_BONE_PARENT"),
        ("DETACHED_HIERARCHY",),
        _mut_edge_01_detached_hierarchy,
    ),
    (
        "edge_02_rig_invalid_geo_schema",
        "Empty minecraft:geometry list triggers INVALID_GEO_SCHEMA",
        ("INVALID_GEO_SCHEMA",),
        (),
        _mut_edge_02_invalid_geo_schema,
    ),
    (
        "edge_03_rig_invalid_bone_and_cube_schema",
        "Non-dict bone entry and 2-element cube origin trigger INVALID_BONE_SCHEMA & INVALID_CUBE_TRANSFORM",
        ("INVALID_BONE_SCHEMA", "INVALID_CUBE_TRANSFORM"),
        (),
        _mut_edge_03_invalid_bone_and_cube_schema,
    ),
    (
        "edge_04_rig_invalid_rc_and_anim",
        "Non-object render_controllers and animations containers trigger INVALID_RENDER_CONTROLLER & INVALID_ANIMATION",
        ("INVALID_ANIMATION", "INVALID_RENDER_CONTROLLER"),
        (),
        _mut_edge_04_invalid_rc_and_anim,
    ),
    (
        "edge_05_pbr_invalid_texture_set_and_ref",
        "Malformed texture_set JSON and non-string MERS reference trigger INVALID_TEXTURE_SET & INVALID_TEXTURE_REF",
        ("INVALID_TEXTURE_REF", "INVALID_TEXTURE_SET"),
        (),
        _mut_edge_05_invalid_texture_set_and_ref,
    ),
    (
        "edge_06_pbr_invalid_atlas_and_blocks",
        "Atlas missing texture_data and non-object blocks.json trigger INVALID_ATLAS_JSON & INVALID_BLOCKS_JSON",
        ("INVALID_ATLAS_JSON", "INVALID_BLOCKS_JSON"),
        (),
        _mut_edge_06_invalid_atlas_and_blocks,
    ),
    (
        "edge_07_bp_invalid_anim_ctrl_and_entity_schema",
        "Non-object animation controller body and client entity missing description",
        ("INVALID_ANIMATION_CONTROLLER", "INVALID_ENTITY_SCHEMA"),
        (),
        _mut_edge_07_invalid_anim_ctrl_and_entity_schema,
    ),
    (
        "edge_08_bp_invalid_json",
        "Malformed BP item JSON triggers INVALID_JSON without polluting rig/PBR stages",
        ("INVALID_JSON",),
        (),
        _mut_edge_08_invalid_json,
    ),
    (
        "edge_09_bp_invalid_manifest",
        "RP manifest missing modules list triggers INVALID_MANIFEST while keeping header UUID links valid",
        ("INVALID_MANIFEST",),
        (),
        _mut_edge_09_invalid_manifest,
    ),
    (
        "edge_10_bp_missing_lang_file",
        "Missing RP/texts/en_US.lang with declared custom entity triggers MISSING_LANG_FILE",
        ("MISSING_LANG_FILE",),
        (),
        _mut_edge_10_missing_lang_file,
    ),
    (
        "edge_11_bp_missing_manifest",
        "Missing BP/manifest.json with intact RP triggers MISSING_MANIFEST",
        ("MISSING_MANIFEST",),
        (),
        _mut_edge_11_missing_manifest,
    ),
)


# ---------------------------------------------------------------------------
# Builders, evaluators, and hashing
# ---------------------------------------------------------------------------

def _hash_tree(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode("utf-8") + b"\x00")
        h.update(hashlib.sha256(p.read_bytes()).digest() + b"\n")
    return h.hexdigest()


def _expected_rig_summary_codes(expected_finding_codes: Sequence[str]) -> Set[str]:
    s = set(expected_finding_codes)
    if "COPLANAR_Z_FIGHT" not in s and ("BONE_PARENT_CYCLE" in s or "ORPHAN_BONE_PARENT" in s):
        return {"DETACHED_HIERARCHY"}
    return set()


def _observed_codes_for_verdict(verdict: Dict[str, Any]) -> Tuple[Set[str], Set[str], int]:
    flat = af._flatten_findings(verdict)
    finding_codes: Set[str] = {f["code"] for f in flat}
    summary_codes: Set[str] = set()
    rig_dc = verdict["rig_audit"].get("summary", {}).get("defect_code")
    if rig_dc in SUMMARY_ONLY_CODES:
        summary_codes.add(rig_dc)
    for rep in verdict["rig_audit"].get("reports", []):
        dc = rep.get("summary", {}).get("defect_code")
        if dc in SUMMARY_ONLY_CODES:
            summary_codes.add(dc)
    return finding_codes, summary_codes, len(flat)


def build_edge_corpus(corpus_dir: Path = DEFAULT_EDGE_CORPUS_DIR) -> Dict[str, Any]:
    """Deterministically materialize the 11 edge-case packs in `corpus_dir`."""
    if corpus_dir.exists():
        shutil.rmtree(corpus_dir)
    corpus_dir.mkdir(parents=True, exist_ok=True)

    manifest_entries: List[Dict[str, Any]] = []
    for pack_id, description, exp_findings, exp_summary, mutator in EDGE_SPECS:
        pack_dir = corpus_dir / pack_id
        r0._create_clean_fixture(pack_dir)
        mutator(pack_dir)
        manifest_entries.append(
            {
                "pack_id": pack_id,
                "description": description,
                "expected_finding_codes": sorted(exp_findings),
                "expected_summary_codes": sorted(exp_summary),
                "expected_all_codes": sorted(set(exp_findings) | set(exp_summary)),
            }
        )

    tree_sha256 = _hash_tree(corpus_dir)
    manifest = {
        "schema": "rung0_edge_corpus_manifest/v1",
        "pack_count": len(manifest_entries),
        "edge_codes": list(EDGE_CODES),
        "summary_only_codes": sorted(SUMMARY_ONLY_CODES),
        "packs_tree_sha256": tree_sha256,
        "packs": manifest_entries,
    }
    _write_json(corpus_dir / "corpus_manifest.json", manifest)
    return manifest


def _evaluate_pack_suite(
    entries: Sequence[Tuple[str, str, Path, Set[str], Set[str]]],
) -> Tuple[List[Dict[str, Any]], List[float], Dict[str, Set[str]], Dict[str, Set[str]]]:
    pack_results: List[Dict[str, Any]] = []
    timings_ms: List[float] = []
    expected_by_pack: Dict[str, Set[str]] = {}
    observed_by_pack: Dict[str, Set[str]] = {}

    for suite, pack_id, pack_dir, exp_findings, exp_summary in entries:
        t0 = time.perf_counter()
        verdict = r0.run_rung0_gate(pack_dir)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        timings_ms.append(elapsed_ms)

        obs_findings, obs_summary, findings_total = _observed_codes_for_verdict(verdict)
        exp_all = exp_findings | exp_summary
        obs_all = obs_findings | obs_summary
        expected_by_pack[pack_id] = exp_all
        observed_by_pack[pack_id] = obs_all

        fp = sorted(obs_all - exp_all)
        fn = sorted(exp_all - obs_all)
        pack_results.append(
            {
                "suite": suite,
                "pack_id": pack_id,
                "status": verdict["status"],
                "expected_finding_codes": sorted(exp_findings),
                "observed_finding_codes": sorted(obs_findings),
                "expected_summary_codes": sorted(exp_summary),
                "observed_summary_codes": sorted(obs_summary),
                "false_positives": fp,
                "false_negatives": fn,
                "exact_match": not fp and not fn,
                "findings_total": findings_total,
                "elapsed_ms": round(elapsed_ms, 3),
            }
        )
    return pack_results, timings_ms, expected_by_pack, observed_by_pack


def _compute_confusion(
    pack_ids: Sequence[str],
    all_codes: Sequence[str],
    expected_by_pack: Dict[str, Set[str]],
    observed_by_pack: Dict[str, Set[str]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    confusion: List[Dict[str, Any]] = []
    tot_tp = tot_fp = tot_fn = 0
    for code in sorted(all_codes):
        tp = fp = fn = tn = 0
        for pid in pack_ids:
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
                "kind": "rig_summary_defect_code" if code in SUMMARY_ONLY_CODES else "finding",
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
    totals = {
        "total_tp": tot_tp,
        "total_fp": tot_fp,
        "total_fn": tot_fn,
        "micro_precision": round(micro_p, 4),
        "micro_recall": round(micro_r, 4),
        "micro_f1": round(micro_f1, 4),
    }
    return confusion, totals


def _evaluate_combined_once(edge_corpus_dir: Path) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="forge2_base_corpus_check_") as tmp:
        base_dir = Path(tmp) / "base_corpus"
        cb.build_corpus(base_dir)

        suite_entries: List[Tuple[str, str, Path, Set[str], Set[str]]] = []
        for pack_id, _desc, exp_codes, _mut in cb.CORPUS_SPECS:
            exp_f = set(exp_codes)
            exp_s = _expected_rig_summary_codes(exp_codes)
            suite_entries.append(("base_20", pack_id, base_dir / pack_id, exp_f, exp_s))

        for pack_id, _desc, exp_f, exp_s, _mut in EDGE_SPECS:
            suite_entries.append(("edge_11", pack_id, edge_corpus_dir / pack_id, set(exp_f), set(exp_s)))

        pack_results, timings_ms, expected_by_pack, observed_by_pack = _evaluate_pack_suite(suite_entries)

    all_pack_ids = [r["pack_id"] for r in pack_results]
    base_pack_ids = [r["pack_id"] for r in pack_results if r["suite"] == "base_20"]
    edge_pack_ids = [r["pack_id"] for r in pack_results if r["suite"] == "edge_11"]

    audit_literals = _discover_audit_code_literals()
    all_codes = sorted(set().union(*expected_by_pack.values(), *observed_by_pack.values()))
    missing_literals = sorted(set(audit_literals) - set(all_codes))
    base_codes = sorted(set().union(*(expected_by_pack[pid] for pid in base_pack_ids)))

    confusion, totals = _compute_confusion(all_pack_ids, all_codes, expected_by_pack, observed_by_pack)
    edge_confusion, edge_totals = _compute_confusion(edge_pack_ids, list(EDGE_CODES), expected_by_pack, observed_by_pack)

    det_payload = {
        "packs": [{k: v for k, v in r.items() if k != "elapsed_ms"} for r in pack_results],
        "confusion_matrix": confusion,
        "edge_confusion_matrix": edge_confusion,
        "audit_literals": audit_literals,
    }
    eval_sha256 = hashlib.sha256(json.dumps(det_payload, sort_keys=True).encode("utf-8")).hexdigest()

    sorted_t = sorted(timings_ms)
    p95_idx = min(len(sorted_t) - 1, max(0, int(round(0.95 * len(sorted_t) + 0.5)) - 1)) if sorted_t else 0

    return {
        "base_pack_count": len(base_pack_ids),
        "edge_pack_count": len(edge_pack_ids),
        "total_pack_count": len(all_pack_ids),
        "base_exact_matches": sum(1 for r in pack_results if r["suite"] == "base_20" and r["exact_match"]),
        "edge_exact_matches": sum(1 for r in pack_results if r["suite"] == "edge_11" and r["exact_match"]),
        "total_exact_matches": sum(1 for r in pack_results if r["exact_match"]),
        "audit_literals_total": len(audit_literals),
        "audit_literals_covered": len(set(audit_literals) & set(all_codes)),
        "audit_literals_missing": missing_literals,
        "base_codes_covered": len([c for c in base_codes if c not in SUMMARY_ONLY_CODES]),
        "edge_codes_covered": sum(1 for row in edge_confusion if row["tp"] >= 1),
        "total_codes_covered": sum(1 for row in confusion if row["tp"] >= 1),
        "combined_totals": totals,
        "edge_totals": edge_totals,
        "eval_sha256": eval_sha256,
        "latency_ms": {
            "min": round(min(timings_ms), 3) if timings_ms else 0.0,
            "mean": round(sum(timings_ms) / max(1, len(timings_ms)), 3),
            "p95": round(sorted_t[p95_idx], 3) if sorted_t else 0.0,
            "max": round(max(timings_ms), 3) if sorted_t else 0.0,
            "total": round(sum(timings_ms), 3),
        },
        "packs": pack_results,
        "edge_confusion_matrix": edge_confusion,
        "confusion_matrix": confusion,
    }


def _render_markdown(report: Dict[str, Any]) -> str:
    s = report["summary"]
    det = report["determinism"]
    lat = report["latency_ms"]
    lines: List[str] = [
        "# Rung-0 Edge-Case Corpus & 65/65 Full Coverage Report",
        "",
        f"- **Schema:** `{report['schema']}`",
        f"- **Status:** **{report['status']}**",
        f"- **Packs evaluated:** {s['total_pack_count']} (base={s['base_pack_count']}, edge={s['edge_pack_count']}; exact matches: {s['total_exact_matches']}/{s['total_pack_count']})",
        f"- **Audit code coverage:** **{s['audit_literals_covered']}/{s['audit_literals_total']}** (base finding codes={s['base_codes_covered']}, edge closure codes={s['edge_codes_covered']}, missing={len(s['audit_literals_missing'])})",
        f"- **Combined Micro Precision / Recall / F1:** {s['micro_precision']:.4f} / {s['micro_recall']:.4f} / {s['micro_f1']:.4f} (TP={s['total_tp']}, FP={s['total_fp']}, FN={s['total_fn']})",
        f"- **Edge-16 Micro Precision / Recall / F1:** {s['edge_micro_precision']:.4f} / {s['edge_micro_recall']:.4f} / {s['edge_micro_f1']:.4f} (TP={s['edge_total_tp']}, FP={s['edge_total_fp']}, FN={s['edge_total_fn']})",
        f"- **Determinism:** tree match=`{det['corpus_tree_match']}`, eval match=`{det['eval_report_match']}`",
        f"  - Edge corpus tree SHA-256: `{det['corpus_tree_sha256_run1']}`",
        f"  - Combined evaluation SHA-256: `{det['eval_sha256_run1']}`",
        f"- **Gate latency (31 packs):** min={lat['min']:.3f} ms, mean={lat['mean']:.3f} ms, p95={lat['p95']:.3f} ms, max={lat['max']:.3f} ms",
        "",
        "## Edge-Case Closure Matrix (16 Previously Uncovered Codes)",
        "",
        "| Defect Code | Kind | TP | FP | FN | TN | Precision | Recall | F1 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["edge_confusion_matrix"]:
        lines.append(
            f"| `{row['defect_code']}` | `{row['kind']}` | {row['tp']} | {row['fp']} | {row['fn']} | {row['tn']} | {row['precision']:.4f} | {row['recall']:.4f} | {row['f1']:.4f} |"
        )
    lines.extend(
        [
            "",
            "## Combined Confusion Matrix (All 64 Codes Across 31 Packs)",
            "",
            "| Defect Code | Kind | TP | FP | FN | TN | Precision | Recall | F1 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in report["confusion_matrix"]:
        lines.append(
            f"| `{row['defect_code']}` | `{row['kind']}` | {row['tp']} | {row['fp']} | {row['fn']} | {row['tn']} | {row['precision']:.4f} | {row['recall']:.4f} | {row['f1']:.4f} |"
        )
    lines.append("")
    return "\n".join(lines)


def build_and_evaluate(
    edge_corpus_dir: Path = DEFAULT_EDGE_CORPUS_DIR,
    report_dir: Path = DEFAULT_REPORT_DIR,
) -> Dict[str, Any]:
    """Build edge corpus twice, evaluate 31 packs twice, assert 65/65 & determinism."""
    build_edge_corpus(edge_corpus_dir)
    tree_sha_1 = _hash_tree(edge_corpus_dir)
    ev1 = _evaluate_combined_once(edge_corpus_dir)

    build_edge_corpus(edge_corpus_dir)
    tree_sha_2 = _hash_tree(edge_corpus_dir)
    ev2 = _evaluate_combined_once(edge_corpus_dir)

    tree_match = tree_sha_1 == tree_sha_2
    eval_match = ev1["eval_sha256"] == ev2["eval_sha256"]

    ct = ev1["combined_totals"]
    et = ev1["edge_totals"]
    all_tp_nonzero = all(row["tp"] >= 1 for row in ev1["confusion_matrix"])
    passed = (
        ev1["audit_literals_covered"] == ev1["audit_literals_total"]
        and not ev1["audit_literals_missing"]
        and ev1["total_exact_matches"] == ev1["total_pack_count"]
        and ct["micro_precision"] == 1.0
        and ct["micro_recall"] == 1.0
        and ct["total_fp"] == 0
        and ct["total_fn"] == 0
        and all_tp_nonzero
        and tree_match
        and eval_match
    )

    report: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": "PASS" if passed else "FAIL",
        "edge_corpus_dir": str(edge_corpus_dir),
        "summary": {
            "base_pack_count": ev1["base_pack_count"],
            "edge_pack_count": ev1["edge_pack_count"],
            "total_pack_count": ev1["total_pack_count"],
            "base_exact_matches": ev1["base_exact_matches"],
            "edge_exact_matches": ev1["edge_exact_matches"],
            "total_exact_matches": ev1["total_exact_matches"],
            "audit_literals_total": ev1["audit_literals_total"],
            "audit_literals_covered": ev1["audit_literals_covered"],
            "audit_literals_missing": ev1["audit_literals_missing"],
            "base_codes_covered": ev1["base_codes_covered"],
            "edge_codes_covered": ev1["edge_codes_covered"],
            "total_codes_covered": ev1["total_codes_covered"],
            "micro_precision": ct["micro_precision"],
            "micro_recall": ct["micro_recall"],
            "micro_f1": ct["micro_f1"],
            "total_tp": ct["total_tp"],
            "total_fp": ct["total_fp"],
            "total_fn": ct["total_fn"],
            "edge_micro_precision": et["micro_precision"],
            "edge_micro_recall": et["micro_recall"],
            "edge_micro_f1": et["micro_f1"],
            "edge_total_tp": et["total_tp"],
            "edge_total_fp": et["total_fp"],
            "edge_total_fn": et["total_fn"],
        },
        "determinism": {
            "corpus_tree_match": tree_match,
            "corpus_tree_sha256_run1": tree_sha_1,
            "corpus_tree_sha256_run2": tree_sha_2,
            "eval_report_match": eval_match,
            "eval_sha256_run1": ev1["eval_sha256"],
            "eval_sha256_run2": ev2["eval_sha256"],
        },
        "latency_ms": ev1["latency_ms"],
        "packs": ev1["packs"],
        "edge_confusion_matrix": ev1["edge_confusion_matrix"],
        "confusion_matrix": ev1["confusion_matrix"],
    }

    report_dir.mkdir(parents=True, exist_ok=True)
    _write_json(report_dir / "rung0_edge_corpus_report.json", report)
    (report_dir / "rung0_edge_corpus_report.md").write_text(_render_markdown(report), encoding="utf-8")
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build and evaluate the 11-pack edge-case rung-0 corpus and verify 65/65 code coverage."
    )
    parser.add_argument(
        "--edge-corpus-dir",
        type=Path,
        default=DEFAULT_EDGE_CORPUS_DIR,
        help="Destination directory for the 11 edge-case packs (default: .forge2/rung0_edge_corpus).",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=DEFAULT_REPORT_DIR,
        help="Destination directory for rung0_edge_corpus_report.{json,md} (default: .forge2).",
    )
    args = parser.parse_args(argv)

    try:
        report = build_and_evaluate(edge_corpus_dir=args.edge_corpus_dir, report_dir=args.report_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(json.dumps({"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}, indent=2) + "\n")
        return 3

    sys.stdout.write(
        json.dumps(
            {
                "schema": SCHEMA_VERSION,
                "status": report["status"],
                "edge_corpus_dir": report["edge_corpus_dir"],
                "json_report": str(args.report_dir / "rung0_edge_corpus_report.json"),
                "md_report": str(args.report_dir / "rung0_edge_corpus_report.md"),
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
