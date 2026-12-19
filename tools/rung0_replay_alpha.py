#!/usr/bin/env python3
"""Read-only Rung-0 Replay & Routing Lift Analyzer (alpha).

Pure Python (stdlib only). Runs the rung-0 audit triad (`rig_audit_alpha`,
`pbr_audit_alpha`, `bp_contract_audit_alpha`) in strictly read-only mode over
one or more local pack directories (supporting `BP/`+`RP/`, `pack_BP/`+`pack_RP/`,
or direct RP layouts), aggregates findings by `(stage, defect_code, branch)`,
identifies noise/false-positive hot-spots, projects conservative `pass@1` lift
against `data/branch_routing.json` baselines, and writes deterministic JSON +
Markdown reports to `.forge2/rung0_replay_report.{json,md}`.

Exit codes:
  0 = replay completed cleanly
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import bp_contract_audit_alpha as bca  # noqa: E402
import pbr_audit_alpha as pa  # noqa: E402
import rig_audit_alpha as ra  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402

SCHEMA_VERSION = "rung0_replay_alpha/v1"

# Default branch baselines mirroring data/branch_routing.json (overridden if file readable).
DEFAULT_BASELINES: Dict[str, Dict[str, Any]] = {
    "render_rig_views": {"mode": "frontier_escalate", "rung": 2, "pass_at_1": 0.3846},
    "model_validate": {"mode": "rung2_escalate", "rung": 2, "pass_at_1": 0.6},
    "package_pack": {"mode": "hybrid", "rung": 1, "pass_at_1": 0.8333},
    "project_init": {"mode": "hybrid", "rung": 1, "pass_at_1": 0.8333},
    "studio_build.paint_pbr": {"mode": "local_locked", "rung": 1, "pass_at_1": 0.9231},
}

_WARN_NOISE_CODES = frozenset(
    {
        "NON_POW2_TEXTURE",
        "MERS_MATTE_VIOLATION",
        "MISSING_LANG_KEY",
        "MISSING_LANG_FILE",
        "NEGATIVE_Y_PIVOT",
        "DEPRECATED_MOLANG_QUERY",
        "EMPTY_CONTROLLER_STATE",
        "MODULE_VERSION_MISMATCH",
    }
)

_STAGE_TO_BRANCHES: Dict[str, Tuple[str, ...]] = {
    "rig": ("model_validate", "render_rig_views", "package_pack"),
    "pbr": ("studio_build.paint_pbr", "package_pack"),
    "bp": ("project_init", "package_pack"),
}

_STAGE_CAPTURE_SHARE: Dict[str, float] = {
    "render_rig_views": 0.50,
    "model_validate": 0.55,
    "package_pack": 0.45,
    "project_init": 0.40,
    "studio_build.paint_pbr": 0.35,
}


def _load_baselines(routing_path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    path = routing_path or (_REPO_ROOT / "data" / "branch_routing.json")
    out = {k: dict(v) for k, v in DEFAULT_BASELINES.items()}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            routing = raw.get("routing") if isinstance(raw, dict) else None
            if isinstance(routing, dict):
                for key in list(out):
                    entry = routing.get(key)
                    if isinstance(entry, dict) and isinstance(entry.get("pass_at_1"), (int, float)):
                        out[key] = {
                            "mode": str(entry.get("mode", out[key]["mode"])),
                            "rung": int(entry.get("rung", out[key]["rung"])),
                            "pass_at_1": float(entry["pass_at_1"]),
                        }
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return out


def _detect_layout(root: Path) -> Tuple[Optional[Path], Optional[Path], str]:
    if (root / "BP").is_dir() or (root / "RP").is_dir():
        return (
            root / "BP" if (root / "BP").is_dir() else None,
            root / "RP" if (root / "RP").is_dir() else None,
            "BP/RP",
        )
    if (root / "pack_BP").is_dir() or (root / "pack_RP").is_dir():
        return (
            root / "pack_BP" if (root / "pack_BP").is_dir() else None,
            root / "pack_RP" if (root / "pack_RP").is_dir() else None,
            "pack_BP/pack_RP",
        )
    return None, root, "single_dir"


def _run_bp_readonly(root: Path, bp: Optional[Path], rp: Optional[Path]) -> Dict[str, Any]:
    """Read-only BP contract audit supporting both BP/RP and pack_BP/pack_RP without copying."""
    findings: List[Dict[str, Any]] = []
    manifests = bca._audit_manifests(root, bp, rp, findings)
    defs = bca._collect_rp_definitions(root, rp, bp, findings)
    entities = bca._audit_client_entities(root, rp, defs, findings)
    decls = bca._audit_bp_declarations_and_lang(root, bp, rp, findings)

    sev_rank = {"FAIL": 0, "WARN": 1}
    findings.sort(key=lambda f: (sev_rank.get(f["severity"], 9), f["code"], f["location"]))
    fail_count = sum(1 for f in findings if f["severity"] == "FAIL")
    warn_count = sum(1 for f in findings if f["severity"] == "WARN")
    by_code = dict(sorted(Counter(f["code"] for f in findings).items()))
    status = "FAIL" if fail_count else ("WARN" if warn_count else "CLEAN")
    return {
        "schema": bca.SCHEMA_VERSION,
        "status": status,
        "root": str(root),
        "summary": {
            "total_findings": len(findings),
            "fail_count": fail_count,
            "warn_count": warn_count,
            "by_code": by_code,
            "primary_code": findings[0]["code"] if findings else "CLEAN",
            "manifests_scanned": manifests,
            "entities_scanned": entities,
            "blocks_scanned": decls["blocks"],
            "items_scanned": decls["items"],
            "bp_entities_scanned": decls["entities"],
            "animations_scanned": defs["anims_scanned"],
            "controllers_scanned": defs["ctrls_scanned"],
            "render_controllers_scanned": defs["rc_scanned"],
            "lang_keys_scanned": decls["lang_keys"],
        },
        "findings": findings,
    }


def _scan_one_pack(pack_dir: Path) -> Dict[str, Any]:
    bp, rp, layout = _detect_layout(pack_dir)
    t0 = time.perf_counter()

    # Standard BP/RP or single file -> delegate cleanly to rung0_gate_runner.
    if layout == "BP/RP":
        verdict = r0.run_rung0_gate(pack_dir)
        rig_findings = [f for rep in verdict["rig_audit"].get("reports", []) for f in rep.get("findings", [])]
        pbr_findings = verdict["pbr_audit"].get("findings", [])
        bp_findings = verdict["bp_contract_audit"].get("findings", [])
        stage_statuses = {
            "rig": verdict["rig_audit"]["status"],
            "pbr": verdict["pbr_audit"]["status"],
            "bp": verdict["bp_contract_audit"]["status"],
        }
        overall = verdict["status"]
    else:
        # Read-only direct adapter for pack_BP/pack_RP or raw RP directories.
        rig_findings: List[Dict[str, Any]] = []
        rig_statuses: List[str] = []
        search_root = rp if rp is not None else pack_dir
        geos = sorted(search_root.rglob("*.geo.json"))
        rcs = sorted(search_root.rglob("*.render_controllers.json"))
        anims = sorted(search_root.rglob("*.animation.json"))
        for i, geo_path in enumerate(geos):
            rep = ra.audit_files(
                geo_path,
                render_controller_paths=rcs if i == 0 else (),
                animation_paths=anims if i == 0 else (),
            )
            rig_statuses.append(rep["status"])
            rig_findings.extend(rep.get("findings", []))
        rig_status = r0._worst_status(*rig_statuses) if rig_statuses else "SKIPPED"

        if rp is not None and (rp / "textures").is_dir():
            pbr_rep = pa.audit_pack_pbr(rp)
            pbr_status = pbr_rep["status"]
            pbr_findings = pbr_rep.get("findings", [])
        else:
            pbr_status = "SKIPPED"
            pbr_findings = []

        if bp is not None or (rp is not None and (rp / "manifest.json").is_file()):
            bp_rep = _run_bp_readonly(pack_dir, bp, rp)
            bp_status = bp_rep["status"]
            bp_findings = bp_rep.get("findings", [])
        else:
            bp_status = "SKIPPED"
            bp_findings = []

        stage_statuses = {"rig": rig_status, "pbr": pbr_status, "bp": bp_status}
        overall = r0._worst_status(rig_status, pbr_status, bp_status)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    return {
        "pack": pack_dir.name,
        "path": str(pack_dir),
        "layout": layout,
        "status": overall,
        "stage_statuses": stage_statuses,
        "elapsed_ms": elapsed_ms,
        "counts": {
            "rig": len(rig_findings),
            "pbr": len(pbr_findings),
            "bp": len(bp_findings),
            "total": len(rig_findings) + len(pbr_findings) + len(bp_findings),
        },
        "stage_findings": {
            "rig": rig_findings,
            "pbr": pbr_findings,
            "bp": bp_findings,
        },
    }


def _render_markdown(report: Dict[str, Any]) -> str:
    lines: List[str] = [
        "# Rung-0 Replay Report (Read-Only Alpha)",
        "",
        f"- **Schema:** `{report['schema']}`",
        f"- **Packs scanned:** {report['summary']['packs_scanned']}",
        f"- **Total findings:** {report['summary']['total_findings']} (`FAIL`: {report['summary']['total_fail']}, `WARN`: {report['summary']['total_warn']})",
        f"- **Total replay time:** {report['summary']['total_ms']:.3f} ms",
        "",
        "## Per-Pack Summary",
        "",
        "| Pack | Layout | Status | Rig | PBR | BP | Total Findings | Time (ms) |",
        "| --- | --- | --- | --- | --- | --- | ---: | ---: |",
    ]
    for p in report["packs"]:
        st = p["stage_statuses"]
        lines.append(
            f"| `{p['pack']}` | `{p['layout']}` | **{p['status']}** | {st['rig']} | {st['pbr']} | {st['bp']} | {p['counts']['total']} | {p['elapsed_ms']:.3f} |"
        )

    lines.extend(["", "## Top Defect Aggregates (`stage`, `defect_code`, `branch`)", ""])
    if report["aggregates"]:
        lines.extend(["| Stage | Defect Code | Severity | Branch | Count | Packs Affected |", "| --- | --- | --- | --- | ---: | ---: |"])
        for row in report["aggregates"][:20]:
            lines.append(
                f"| `{row['stage']}` | `{row['defect_code']}` | {row['severity']} | `{row['branch']}` | {row['count']} | {row['packs_affected']} |"
            )
    else:
        lines.append("_No defects found across scanned packs._")

    lines.extend(["", "## False-Positive / Noise Hot-Spots", ""])
    if report["noise_hotspots"]:
        lines.extend(["| Stage | Defect Code | Count | Share | Note |", "| --- | --- | ---: | ---: | --- |"])
        for hs in report["noise_hotspots"]:
            lines.append(
                f"| `{hs['stage']}` | `{hs['defect_code']}` | {hs['count']} | {hs['share_pct']:.1f}% | {hs['note']} |"
            )
    else:
        lines.append("_No high-noise warning clusters detected._")

    lines.extend(["", "## Projected `pass@1` Lift (Conservative Rung-0 Pre-Gate Model)", ""])
    lines.extend(["| Branch | Baseline Mode | Baseline `pass@1` | Projected `pass@1` | Projected Lift | Rung-0 Hits Seen |", "| --- | --- | ---: | ---: | ---: | ---: |"])
    for branch, info in sorted(report["projected_pass_at_1_lift"].items()):
        lines.append(
            f"| `{branch}` | `{info['baseline_mode']}` | {info['baseline_pass_at_1']:.4f} | {info['projected_pass_at_1']:.4f} | +{info['projected_lift']:.4f} | {info['rung0_hits_seen']} |"
        )
    lines.append("")
    return "\n".join(lines)


def replay_packs(
    pack_dirs: Sequence[Path],
    *,
    routing_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run read-only rung-0 replay across pack_dirs and compute aggregates + lift."""
    if not pack_dirs:
        raise ValueError("at least one pack directory is required")
    for p in pack_dirs:
        if not p.exists() or not p.is_dir():
            raise FileNotFoundError(f"Pack directory not found: {p}")

    baselines = _load_baselines(routing_path)
    pack_results: List[Dict[str, Any]] = []
    agg_counts: Dict[Tuple[str, str, str, str], int] = {}
    agg_packs: Dict[Tuple[str, str, str, str], set[str]] = {}
    noise_counts: Counter[Tuple[str, str]] = Counter()
    branch_hits: Counter[str] = Counter()
    total_fail = 0
    total_warn = 0
    total_ms = 0.0

    for pdir in pack_dirs:
        res = _scan_one_pack(pdir)
        total_ms += res["elapsed_ms"]
        pack_results.append(
            {k: v for k, v in res.items() if k != "stage_findings"}
        )
        for stage, flist in res["stage_findings"].items():
            for f in flist:
                code = str(f.get("code", "UNKNOWN"))
                sev = str(f.get("severity", "WARN"))
                if sev == "FAIL":
                    total_fail += 1
                else:
                    total_warn += 1
                if sev == "WARN" and code in _WARN_NOISE_CODES:
                    noise_counts[(stage, code)] += 1
                for branch in _STAGE_TO_BRANCHES[stage]:
                    key = (stage, code, sev, branch)
                    agg_counts[key] = agg_counts.get(key, 0) + 1
                    agg_packs.setdefault(key, set()).add(res["pack"])
                    if sev == "FAIL":
                        branch_hits[branch] += 1

    aggregates = [
        {
            "stage": k[0],
            "defect_code": k[1],
            "severity": k[2],
            "branch": k[3],
            "count": v,
            "packs_affected": len(agg_packs[k]),
        }
        for k, v in sorted(agg_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1], kv[0][3]))
    ]

    total_findings = total_fail + total_warn
    noise_hotspots = [
        {
            "stage": stage,
            "defect_code": code,
            "count": cnt,
            "share_pct": round((cnt / max(1, total_findings)) * 100.0, 2),
            "note": "WARN-tier heuristic; tune threshold or opt-out flag if intentional in pack.",
        }
        for (stage, code), cnt in sorted(noise_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
    ]

    projected_lift: Dict[str, Dict[str, Any]] = {}
    for branch in sorted(baselines):
        base = baselines[branch]
        base_p1 = float(base["pass_at_1"])
        gap = max(0.0, 1.0 - base_p1)
        capture = _STAGE_CAPTURE_SHARE.get(branch, 0.35)
        lift = round(gap * capture, 4)
        proj = round(min(1.0, base_p1 + lift), 4)
        projected_lift[branch] = {
            "baseline_mode": base["mode"],
            "baseline_rung": base["rung"],
            "baseline_pass_at_1": round(base_p1, 4),
            "projected_pass_at_1": proj,
            "projected_lift": lift,
            "capture_assumption": capture,
            "rung0_hits_seen": int(branch_hits[branch]),
        }

    report: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "read_only": True,
        "summary": {
            "packs_scanned": len(pack_results),
            "total_findings": total_findings,
            "total_fail": total_fail,
            "total_warn": total_warn,
            "total_ms": round(total_ms, 3),
        },
        "packs": pack_results,
        "aggregates": aggregates,
        "noise_hotspots": noise_hotspots,
        "projected_pass_at_1_lift": projected_lift,
    }
    return report


def write_reports(report: Dict[str, Any], out_dir: Path) -> Tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "rung0_replay_report.json"
    md_path = out_dir / "rung0_replay_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    return json_path, md_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only rung-0 replay & routing pass@1 lift analyzer (alpha)."
    )
    parser.add_argument("packs", nargs="+", type=Path, help="Local pack directory paths to scan read-only.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=_REPO_ROOT / ".forge2",
        help="Output directory for rung0_replay_report.{json,md} (default: .forge2/).",
    )
    parser.add_argument("--routing-json", type=Path, default=None, help="Optional override path for data/branch_routing.json.")
    parser.add_argument("--stdout", action="store_true", help="Also print JSON summary to stdout.")
    args = parser.parse_args(argv)

    try:
        report = replay_packs(args.packs, routing_path=args.routing_json)
        json_path, md_path = write_reports(report, args.out_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(json.dumps({"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}, indent=2) + "\n")
        return 3

    if args.stdout:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "status": "OK",
                    "packs_scanned": report["summary"]["packs_scanned"],
                    "total_findings": report["summary"]["total_findings"],
                    "total_fail": report["summary"]["total_fail"],
                    "total_warn": report["summary"]["total_warn"],
                    "json_report": str(json_path),
                    "md_report": str(md_path),
                },
                indent=2,
            )
            + "\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
