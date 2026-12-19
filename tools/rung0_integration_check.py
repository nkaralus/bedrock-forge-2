#!/usr/bin/env python3
"""Read-Only Rung-0 Proposal Schema Validator, Diff Preview & Latency Gate.

Pure Python (standard library only). Never modifies `server.py`,
`config/branch_routing.json`, or `data/branch_routing.json`.

Performs:
  1. Validates `config/branch_routing.rung0_proposal.json` against the live
     `config/branch_routing.json` schema and guarantees zero regressions on
     existing `ops`, `default`, and `ai_families`.
  2. Verifies every `proposed_additions` source module exists & parses cleanly,
     and checks `baseline_targets` against `data/branch_routing.json` (read-only).
  3. Renders a clean human-readable unified diff of the proposed merge into
     `config/branch_routing.json`.
  4. Benchmarks rung-0 gate latency against budget (`p95 < 150.0 ms`).
  5. Emits a copy-pasteable post-reset wiring checklist.

Exit codes:
  0 = PASS (schema valid, zero regressions, p95 within budget)
  2 = FAIL (schema error, drift/regression, or latency budget exceeded)
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import ast
import difflib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import rung0_gate_runner as r0  # noqa: E402
import rung0_replay_alpha as rp  # noqa: E402

SCHEMA_VERSION = "rung0_integration_check/v1"
DEFAULT_LIVE_CONFIG = _REPO_ROOT / "config" / "branch_routing.json"
DEFAULT_PROPOSAL_CONFIG = _REPO_ROOT / "config" / "branch_routing.rung0_proposal.json"
DEFAULT_GAUNTLET_DATA = _REPO_ROOT / "data" / "branch_routing.json"
DEFAULT_BUDGET_MS = 150.0

_VALID_SEVERITIES = frozenset({"FAIL", "WARN"})


def _load_json(path: Path) -> Dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected top-level JSON object")
    return raw


def _validate_proposal(
    live: Dict[str, Any],
    proposal: Dict[str, Any],
    gauntlet: Optional[Dict[str, Any]],
    repo_root: Path,
) -> Tuple[List[str], List[str], Dict[str, Any]]:
    errors: List[str] = []
    warnings: List[str] = []

    # Required base keys present in live config
    for req_key in ("schema", "description", "default", "ai_families", "ops"):
        if req_key not in live:
            errors.append(f"live config missing required key '{req_key}'")
        if req_key not in proposal:
            errors.append(f"proposal missing required key '{req_key}'")

    if proposal.get("status") != "DRY_RUN_PROPOSAL_DO_NOT_APPLY_DIRECTLY":
        warnings.append(f"unexpected proposal status: {proposal.get('status')!r}")

    if proposal.get("schema") != live.get("schema"):
        errors.append(f"schema mismatch: live={live.get('schema')!r}, proposal={proposal.get('schema')!r}")

    if proposal.get("default") != live.get("default"):
        errors.append(f"default mismatch: live={live.get('default')!r}, proposal={proposal.get('default')!r}")

    live_fam = live.get("ai_families") if isinstance(live.get("ai_families"), dict) else {}
    prop_fam = proposal.get("ai_families") if isinstance(proposal.get("ai_families"), dict) else {}
    for k, v in live_fam.items():
        if k not in prop_fam:
            errors.append(f"proposal dropped existing ai_families key '{k}'")
        elif prop_fam[k] != v:
            errors.append(f"proposal altered ai_families['{k}']: {v!r} -> {prop_fam[k]!r}")

    live_ops = live.get("ops") if isinstance(live.get("ops"), dict) else {}
    prop_ops = proposal.get("ops") if isinstance(proposal.get("ops"), dict) else {}
    for k, v in live_ops.items():
        if k not in prop_ops:
            errors.append(f"proposal dropped existing ops key '{k}'")
        elif prop_ops[k] != v:
            errors.append(f"proposal altered existing ops['{k}']: {v!r} -> {prop_ops[k]!r}")

    new_ops = {k: prop_ops[k] for k in prop_ops if k not in live_ops}
    additions = proposal.get("proposed_additions")
    if not isinstance(additions, dict) or not additions:
        errors.append("proposal missing non-empty 'proposed_additions' object")
        additions = {}

    gauntlet_routing = (gauntlet or {}).get("routing") if isinstance((gauntlet or {}).get("routing"), dict) else {}

    for op_name in sorted(additions):
        meta = additions[op_name]
        if not isinstance(meta, dict):
            errors.append(f"proposed_additions['{op_name}'] must be an object")
            continue
        if meta.get("rung") != 0:
            errors.append(f"proposed_additions['{op_name}'].rung must be 0, got {meta.get('rung')!r}")
        if meta.get("model_tag") != "deterministic":
            errors.append(f"proposed_additions['{op_name}'].model_tag must be 'deterministic'")
        sc = meta.get("short_circuit_on")
        if not isinstance(sc, list) or not sc or not all(isinstance(x, str) and x in _VALID_SEVERITIES for x in sc):
            errors.append(f"proposed_additions['{op_name}'].short_circuit_on must be a non-empty list of FAIL/WARN")
        gb = meta.get("gates_branches")
        if not isinstance(gb, list) or not gb or not all(isinstance(x, str) and x for x in gb):
            errors.append(f"proposed_additions['{op_name}'].gates_branches must be a non-empty list of branch names")
        elif gauntlet_routing:
            for br in gb:
                if br not in gauntlet_routing:
                    warnings.append(f"proposed_additions['{op_name}'] references branch '{br}' absent from data/branch_routing.json")
        src_rel = meta.get("source_module")
        if not isinstance(src_rel, str) or not src_rel:
            errors.append(f"proposed_additions['{op_name}'] missing source_module")
        else:
            src_path = repo_root / src_rel
            if not src_path.is_file():
                errors.append(f"proposed_additions['{op_name}'] source_module not found: {src_rel}")
            else:
                try:
                    ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
                except SyntaxError as exc:
                    errors.append(f"proposed_additions['{op_name}'] source_module syntax error: {exc}")
        if op_name not in prop_ops:
            errors.append(f"proposed_additions['{op_name}'] missing matching entry in proposal.ops")
        elif prop_ops[op_name] != {"rung": 0}:
            errors.append(f"proposal.ops['{op_name}'] must be {{'rung': 0}}, got {prop_ops[op_name]!r}")

    # Check every newly added op in proposal.ops is documented in proposed_additions
    for op_name in sorted(new_ops):
        if op_name not in additions:
            errors.append(f"proposal.ops adds undocumented op '{op_name}' missing from proposed_additions")

    # Baseline drift check against data/branch_routing.json
    baseline_drift: List[Dict[str, Any]] = []
    targets = proposal.get("baseline_targets") if isinstance(proposal.get("baseline_targets"), dict) else {}
    for branch in sorted(targets):
        t = targets[branch]
        if not isinstance(t, dict):
            errors.append(f"baseline_targets['{branch}'] must be an object")
            continue
        pg = t.get("pre_gate")
        if pg not in additions:
            errors.append(f"baseline_targets['{branch}'].pre_gate '{pg}' is not in proposed_additions")
        if gauntlet_routing:
            live_entry = gauntlet_routing.get(branch)
            if not isinstance(live_entry, dict):
                warnings.append(f"baseline_targets branch '{branch}' missing from data/branch_routing.json")
                continue
            for p_field, g_field in (
                ("current_mode", "mode"),
                ("current_rung", "rung"),
                ("baseline_pass_at_1", "pass_at_1"),
            ):
                if t.get(p_field) != live_entry.get(g_field):
                    drift = {
                        "branch": branch,
                        "field": p_field,
                        "proposal": t.get(p_field),
                        "live": live_entry.get(g_field),
                    }
                    baseline_drift.append(drift)
                    warnings.append(
                        f"baseline drift on '{branch}.{p_field}': proposal={t.get(p_field)!r}, live={live_entry.get(g_field)!r}"
                    )

    stats = {
        "live_ops_count": len(live_ops),
        "proposal_ops_count": len(prop_ops),
        "new_ops": sorted(new_ops),
        "baseline_targets_count": len(targets),
        "baseline_drift": baseline_drift,
    }
    return errors, warnings, stats


def _build_merged_preview_diff(live: Dict[str, Any], proposal: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    merged_ops = dict(live.get("ops", {}))
    for k, v in (proposal.get("ops") or {}).items():
        if k not in merged_ops:
            merged_ops[k] = v
    merged = dict(live)
    merged["ops"] = merged_ops
    old_text = json.dumps(live, indent=2) + "\n"
    new_text = json.dumps(merged, indent=2) + "\n"
    diff = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile="a/config/branch_routing.json",
            tofile="b/config/branch_routing.json",
        )
    )
    return merged, diff


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * len(s) + 0.5)) - 1))
    return round(s[idx], 3)


def _benchmark_latency(
    iterations: int,
    budget_ms: float,
    replay_packs: Sequence[Path] = (),
) -> Dict[str, Any]:
    samples: List[float] = []
    stage_samples: Dict[str, List[float]] = {"rig": [], "pbr": [], "bp": []}

    with tempfile.TemporaryDirectory(prefix="forge2_rung0_lat_") as tmp:
        clean_dir = Path(tmp) / "clean"
        r0._create_clean_fixture(clean_dir)

        mixed_dir = Path(tmp) / "mixed"
        r0._create_clean_fixture(mixed_dir)
        # Add realistic small defects (coplanar cube + deprecated molang + broken dep)
        geo_p = mixed_dir / "RP" / "models" / "entity" / "bot.geo.json"
        geo = json.loads(geo_p.read_text(encoding="utf-8"))
        geo["minecraft:geometry"][0]["bones"][0]["cubes"].append(
            {"origin": [1, 1, 0], "size": [2, 2, 4], "uv": [0, 16]}
        )
        geo_p.write_text(json.dumps(geo), encoding="utf-8")
        bp_p = mixed_dir / "BP" / "manifest.json"
        bp = json.loads(bp_p.read_text(encoding="utf-8"))
        bp["dependencies"][0]["version"] = [2, 0, 0]
        bp_p.write_text(json.dumps(bp), encoding="utf-8")

        for _ in range(iterations):
            for pdir in (clean_dir, mixed_dir):
                t: Dict[str, float] = {}
                r0.run_rung0_gate(pdir, timings_out=t)
                samples.append(t["total_ms"])
                stage_samples["rig"].append(t["rig_ms"])
                stage_samples["pbr"].append(t["pbr_ms"])
                stage_samples["bp"].append(t["bp_ms"])

    extra_pack_timings: List[Dict[str, Any]] = []
    for pdir in replay_packs:
        if not pdir.is_dir():
            raise FileNotFoundError(f"Replay pack not found: {pdir}")
        t0 = time.perf_counter()
        rep = rp._scan_one_pack(pdir)
        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        extra_pack_timings.append(
            {
                "pack": pdir.name,
                "layout": rep["layout"],
                "elapsed_ms": ms,
                "within_budget": ms < budget_ms,
                "status": rep["status"],
                "findings_total": rep["counts"]["total"],
            }
        )

    p95_ms = _percentile(samples, 95.0)
    extra_ok = all(x["within_budget"] for x in extra_pack_timings)
    return {
        "budget_ms": float(budget_ms),
        "iterations_per_fixture": iterations,
        "sample_count": len(samples),
        "min_ms": round(min(samples), 3) if samples else 0.0,
        "mean_ms": round(sum(samples) / max(1, len(samples)), 3),
        "p50_ms": _percentile(samples, 50.0),
        "p95_ms": p95_ms,
        "max_ms": round(max(samples), 3) if samples else 0.0,
        "within_budget": p95_ms < budget_ms and extra_ok,
        "stage_p95_ms": {k: _percentile(v, 95.0) for k, v in stage_samples.items()},
        "extra_replay_packs": extra_pack_timings,
    }


def _wiring_checklist(new_ops: Sequence[str]) -> List[str]:
    ops_csv = ", ".join(f"`{o}`" for o in new_ops)
    return [
        f"1. Merge {ops_csv} (each `{{\"rung\": 0}}`) from `config/branch_routing.rung0_proposal.json` into `config/branch_routing.json` (do NOT overwrite the whole file).",
        "2. Wire `tools/rig_audit_alpha.py` (`audit_files`) as a deterministic rung-0 pre-gate in `server.py` before `model_validate` and `render_rig_views`; short-circuit on `status == 'FAIL'` and log telemetry under `op='rig_audit_alpha'`, `rung=0`, `model_tag='deterministic'`.",
        "3. Wire `tools/pbr_audit_alpha.py` (`audit_pack_pbr`) as a deterministic rung-0 pre-gate before `studio_build.paint_pbr` promotion and `package_pack`; log telemetry under `op='pbr_audit_alpha'`, `rung=0`.",
        "4. Wire `tools/bp_contract_audit_alpha.py` (`audit_bp_contracts`) as a deterministic rung-0 pre-gate after `project_init` and before `package_pack`; log telemetry under `op='bp_contract_audit_alpha'`, `rung=0`.",
        "5. Wire `tools/rung0_gate_runner.py` (`run_rung0_gate`) inside `package_pack` as the single combined rung-0 gate (optional opt-out flag for debugging only).",
        "6. Optionally expose `tools/rung0_autofix_alpha.py` (`autofix_pack`, dry-run by default) as a suggested remediation action when `INVALID_MANIFEST_UUID`, `DEPRECATED_MOLANG_QUERY`, `MERS_MATTE_VIOLATION`, or `MISSING_LANG_KEY` fire.",
        "7. Re-run `pytest tests/test_rig_audit_alpha.py tests/test_pbr_audit_alpha.py tests/test_bp_contract_audit_alpha.py tests/test_rung0_*.py` and `python tools/rung0_corpus_builder.py` to confirm 100% pass, precision, recall, and determinism.",
        "8. Run `python tools/rung0_integration_check.py` post-merge to confirm `p95 < 150 ms` and zero schema/baseline regressions.",
    ]


def _render_text(report: Dict[str, Any]) -> str:
    lat = report["latency"]
    sch = report["schema_check"]
    lines = [
        "=== Rung-0 Integration Check (READ-ONLY) ===",
        f"Status: {report['status']}",
        f"Live ops: {sch['live_ops_count']} -> Proposed ops: {sch['proposal_ops_count']} (+{len(sch['new_ops'])}: {', '.join(sch['new_ops'])})",
        f"Schema errors: {len(report['errors'])}, Warnings: {len(report['warnings'])}",
    ]
    for e in report["errors"]:
        lines.append(f"  [ERROR] {e}")
    for w in report["warnings"]:
        lines.append(f"  [WARN]  {w}")
    lines.extend(
        [
            "",
            "--- Latency Budget ---",
            f"Budget: p95 < {lat['budget_ms']:.1f} ms | Samples: {lat['sample_count']} | min={lat['min_ms']:.3f} mean={lat['mean_ms']:.3f} p50={lat['p50_ms']:.3f} p95={lat['p95_ms']:.3f} max={lat['max_ms']:.3f} ms | PASS={lat['within_budget']}",
            f"Stage p95: rig={lat['stage_p95_ms']['rig']:.3f} ms, pbr={lat['stage_p95_ms']['pbr']:.3f} ms, bp={lat['stage_p95_ms']['bp']:.3f} ms",
        ]
    )
    for ep in lat["extra_replay_packs"]:
        lines.append(
            f"  Extra pack `{ep['pack']}` ({ep['layout']}): {ep['elapsed_ms']:.3f} ms (PASS={ep['within_budget']}, status={ep['status']}, findings={ep['findings_total']})"
        )
    lines.extend(["", "--- Integration Diff Preview ---", report["diff_preview"].rstrip(), "", "--- Post-Reset Wiring Checklist ---"])
    lines.extend(report["wiring_checklist"])
    lines.append("")
    return "\n".join(lines)


def run_integration_check(
    *,
    live_config: Path = DEFAULT_LIVE_CONFIG,
    proposal_config: Path = DEFAULT_PROPOSAL_CONFIG,
    gauntlet_data: Optional[Path] = DEFAULT_GAUNTLET_DATA,
    repo_root: Path = _REPO_ROOT,
    budget_ms: float = DEFAULT_BUDGET_MS,
    iterations: int = 10,
    replay_packs: Sequence[Path] = (),
) -> Dict[str, Any]:
    """Validate proposal schema, compute merge diff preview, and benchmark latency."""
    live = _load_json(live_config)
    proposal = _load_json(proposal_config)
    gauntlet: Optional[Dict[str, Any]] = None
    if gauntlet_data is not None and gauntlet_data.is_file():
        gauntlet = _load_json(gauntlet_data)

    errors, warnings, stats = _validate_proposal(live, proposal, gauntlet, repo_root)
    _merged, diff_preview = _build_merged_preview_diff(live, proposal)
    latency = _benchmark_latency(iterations=iterations, budget_ms=budget_ms, replay_packs=replay_packs)
    if not latency["within_budget"]:
        errors.append(f"latency budget exceeded: p95={latency['p95_ms']:.3f} ms >= {budget_ms:.1f} ms")

    status = "PASS" if not errors else "FAIL"
    return {
        "schema": SCHEMA_VERSION,
        "status": status,
        "read_only": True,
        "live_config": str(live_config),
        "proposal_config": str(proposal_config),
        "gauntlet_data": str(gauntlet_data) if gauntlet_data and gauntlet_data.is_file() else None,
        "errors": errors,
        "warnings": warnings,
        "schema_check": stats,
        "latency": latency,
        "diff_preview": diff_preview,
        "wiring_checklist": _wiring_checklist(stats["new_ops"]),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only validator, diff preview, and latency budget gate for rung-0 branch routing proposal."
    )
    parser.add_argument("--live-config", type=Path, default=DEFAULT_LIVE_CONFIG)
    parser.add_argument("--proposal-config", type=Path, default=DEFAULT_PROPOSAL_CONFIG)
    parser.add_argument("--gauntlet-data", type=Path, default=DEFAULT_GAUNTLET_DATA)
    parser.add_argument("--budget-ms", type=float, default=DEFAULT_BUDGET_MS)
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--replay-pack", dest="replay_packs", action="append", default=[], type=Path)
    parser.add_argument("--json", action="store_true", help="Print JSON report instead of human-readable text.")
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        report = run_integration_check(
            live_config=args.live_config,
            proposal_config=args.proposal_config,
            gauntlet_data=args.gauntlet_data,
            budget_ms=args.budget_ms,
            iterations=args.iterations,
            replay_packs=args.replay_packs,
        )
        if args.output_json is not None:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if args.output_md is not None:
            args.output_md.parent.mkdir(parents=True, exist_ok=True)
            args.output_md.write_text(_render_text(report), encoding="utf-8")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(json.dumps({"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}, indent=2) + "\n")
        return 3

    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(_render_text(report))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
