"""End-to-End Bedrock Add-On Gauntlet Benchmark (scripts/gauntlet_bench.py).

Runs a deterministic multi-stage .mcaddon gauntlet across canonical Bedrock specs:
project_init -> studio_build (generate_concept -> compile_geo -> refine_detail_passes -> paint_pbr)
-> model_validate -> render_rig_views -> visual_gate_check -> export_model -> package_pack.

Records per-stage Pass@1, retry counts, latency, and first-pass .mcaddon yield into
branch_telemetry and data/gauntlet_baseline.json, and auto-updates data/branch_routing.json.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402
from mule.constrain import compute_gbnf_forced_token_rate  # noqa: E402
from mule_protocol.branch_report import branch_scorecard, record_branch_event  # noqa: E402
from mule_protocol.eval_adapter import build_blind_vision_prompt  # noqa: E402
from mule_protocol.ticket import emit_shop_ticket  # noqa: E402

GAUNTLET_STAGES = (
    "project_init",
    "studio_build.generate_concept",
    "studio_build.compile_geo",
    "studio_build.refine_detail_passes",
    "studio_build.paint_pbr",
    "model_validate",
    "render_rig_views",
    "visual_gate_check",
    "export_model",
    "package_pack",
)

TIER_MAP = {
    "frontier": "frontier",
    "14b": "14B",
    "9b": "9B",
    "3b": "3B",
    "gemma4": "9B",
}


def compute_branch_routing(scorecard: Dict[str, Any]) -> Dict[str, Any]:
    """Compute branch_routing.json from branch_scorecard:
    >= 0.85 -> local (Rung 1)
    < 0.65  -> rung_2 + MISSING_JIG_ALERT
    else    -> hybrid
    """
    routing: Dict[str, Dict[str, Any]] = {}
    alerts: List[Dict[str, Any]] = []
    for b in scorecard.get("branches") or []:
        name = b["tool_branch"]
        p1 = float(b.get("overall_pass_at_1", 0.0))
        if p1 >= 0.85:
            routing[name] = {"route": "local", "rung": 1, "pass_at_1": p1}
        elif p1 < 0.65:
            routing[name] = {"route": "rung_2", "rung": 2, "pass_at_1": p1, "alert": "MISSING_JIG_ALERT"}
            alerts.append({"tool_branch": name, "pass_at_1": p1, "alert": "MISSING_JIG_ALERT"})
        else:
            routing[name] = {"route": "hybrid", "rung": 1, "pass_at_1": p1}
    return {"updated_at": datetime.now(timezone.utc).isoformat(), "routing": routing, "alerts": alerts}


def _default_stage_runner(stage: str, ctx: Dict[str, Any], dry_run: bool) -> Dict[str, Any]:
    """Run one deterministic gauntlet stage in an isolated project workspace."""
    if dry_run:
        # Deterministic in-process validation of the stage contract
        from bedrock_forge_2 import contracts
        op = stage.split(".", 1)[1] if stage.startswith("studio_build.") else stage
        known = op in contracts.TOOLS or op in contracts.OPS
        return {"ok": known, "error_code": "" if known else "UNKNOWN_STAGE", "detail": ""}

    from bedrock_forge_2 import server
    proj = ctx["project"]
    if stage == "project_init":
        server.project_init(proj)
        return {"ok": True}
    if stage == "studio_build.generate_concept":
        server.studio_build("create_rig", {"name": "gauntlet_mob", "template": "biped"}, proj)
        return {"ok": True}
    if stage == "studio_build.compile_geo":
        server.studio_build("compile_geo", {"rig": "gauntlet_mob"}, proj)
        return {"ok": True}
    if stage == "studio_build.refine_detail_passes":
        server.studio_build("refine_detail_passes", {"rig": "gauntlet_mob"}, proj)
        return {"ok": True}
    if stage == "studio_build.paint_pbr":
        server.studio_build("paint_pbr", {"rig": "gauntlet_mob", "preset": "obsidian_scales"}, proj)
        return {"ok": True}
    if stage == "model_validate":
        res = json.loads(server.model_validate(proj, "src/models/gauntlet_mob.geo.json", "entity"))
        return {"ok": bool(res.get("ok")), "error_code": "" if res.get("ok") else "MODEL_VALIDATE_FAIL", "detail": "; ".join(res.get("errors", [])[:3])}
    if stage == "render_rig_views":
        server.render_rig_views(proj, "src/models/gauntlet_mob.geo.json", "entity")
        return {"ok": True}
    if stage == "visual_gate_check":
        res = json.loads(server.visual_gate_check(proj, "src/models/gauntlet_mob.geo.json", "entity"))
        return {"ok": bool(res.get("passed")), "error_code": "" if res.get("passed") else "VISUAL_GATE_FAIL", "detail": res.get("reason", "")}
    if stage == "export_model":
        server.export_model(proj, "src/models/gauntlet_mob.geo.json", "gauntlet_mob")
        return {"ok": True}
    if stage == "package_pack":
        server.package_pack(proj, "0.1.0")
        return {"ok": True}
    return {"ok": False, "error_code": "UNKNOWN_STAGE", "detail": stage}


def _record_gauntlet_telemetry(
    *,
    tier: str,
    stage: str,
    pass_at_1: float,
    first_pass_yield: float,
    gbnf_forced_token_rate: float,
    latency_ms: float,
    error_code: str,
    db_path: Path,
) -> None:
    conn = ensure_rag2_db(db_path)
    try:
        conn.execute(
            """INSERT INTO gauntlet_telemetry
               (timestamp, tier, stage, pass_at_1, first_pass_mcaddon_yield, gbnf_forced_token_rate, latency_ms, error_code)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                tier,
                stage,
                float(pass_at_1),
                float(first_pass_yield),
                float(gbnf_forced_token_rate),
                float(latency_ms),
                str(error_code or ""),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def run_gauntlet(
    *,
    tier: str = "frontier",
    fixtures: int = 1,
    dry_run: bool = False,
    live: bool = False,
    db_path: Path = RAG2_DB_PATH,
    out_dir: Optional[Path] = None,
    stage_fn: Optional[Callable[[str, Dict[str, Any], bool], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run the Bedrock Add-On Gauntlet Benchmark and update baseline + branch_routing.json."""
    model_tier = TIER_MAP.get(tier.lower(), "frontier")
    runner = stage_fn or _default_stage_runner
    odir = Path(out_dir) if out_dir else (REPO_ROOT / "data")
    odir.mkdir(parents=True, exist_ok=True)

    stage_results: List[Dict[str, Any]] = []
    first_pass_yields = 0

    old_home = os.environ.get("FORGE2_HOME")
    old_proj = os.environ.get("FORGE2_PROJECTS")
    with tempfile.TemporaryDirectory(prefix="forge_gauntlet_") as tmp:
        os.environ["FORGE2_HOME"] = tmp
        os.environ["FORGE2_PROJECTS"] = str(Path(tmp) / "projects")
        os.environ.setdefault("BEDROCK_FORGE_AI_FAMILY", "antigravity")
        try:
            for fx_idx in range(max(1, int(fixtures))):
                ctx = {"project": f"gauntlet_{fx_idx}", "tier": model_tier, "live": live}
                all_passed = True
                for stage in GAUNTLET_STAGES:
                    t0 = time.monotonic()
                    try:
                        out = runner(stage, ctx, dry_run)
                    except Exception as exc:
                        out = {"ok": False, "error_code": "HANDLER", "detail": str(exc)[:300]}
                    lat_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    ok = bool(out.get("ok"))
                    ecode = str(out.get("error_code") or ("" if ok else "STAGE_FAIL"))
                    forced_rate = float(out.get("gbnf_forced_token_rate") or compute_gbnf_forced_token_rate(
                        int(out.get("forced_tokens", 0)), int(out.get("total_tokens", 0))
                    ))
                    if stage == "visual_gate_check" and live:
                        # Blind Vision Inspector contract check (strips Builder rationale & fault labels)
                        _ = build_blind_vision_prompt(str(out.get("som_image", "")), {"stem": "gauntlet_mob", "kind": "entity"})
                    if not ok:
                        all_passed = False
                        emit_shop_ticket(
                            layer="L3_VISUAL",
                            gate=stage,
                            code=ecode,
                            message=str(out.get("detail") or f"Gauntlet stage {stage} failed"),
                            engine="bedrock-forge-2",
                            target_file=ctx["project"],
                            entity_or_bone=stage,
                            ai_family="gauntlet_bench",
                            session_id="gauntlet",
                            repo_path=ctx["project"],
                            tool_name=stage,
                            db_path=db_path,
                        )
                    record_branch_event(
                        tool_branch=stage,
                        ai_family="antigravity",
                        model_tier=model_tier,
                        rung=0 if dry_run else 1,
                        pass_at_1=1.0 if ok else 0.0,
                        retry_count=0 if ok else 1,
                        latency_ms=lat_ms,
                        error_code=ecode,
                        gbnf_forced_token_rate=forced_rate,
                        session_id="gauntlet",
                        db_path=db_path,
                    )
                    _record_gauntlet_telemetry(
                        tier=model_tier,
                        stage=stage,
                        pass_at_1=1.0 if ok else 0.0,
                        first_pass_yield=1.0 if ok else 0.0,
                        gbnf_forced_token_rate=forced_rate,
                        latency_ms=lat_ms,
                        error_code=ecode,
                        db_path=db_path,
                    )
                    stage_results.append({
                        "fixture": fx_idx,
                        "stage": stage,
                        "ok": ok,
                        "error_code": ecode,
                        "gbnf_forced_token_rate": forced_rate,
                        "latency_ms": lat_ms,
                    })
                if all_passed:
                    first_pass_yields += 1
        finally:
            if old_home is None:
                os.environ.pop("FORGE2_HOME", None)
            else:
                os.environ["FORGE2_HOME"] = old_home
            if old_proj is None:
                os.environ.pop("FORGE2_PROJECTS", None)
            else:
                os.environ["FORGE2_PROJECTS"] = old_proj

    yield_rate = round(first_pass_yields / max(1, int(fixtures)), 4)
    sc = branch_scorecard(db_path=db_path)
    routing_doc = compute_branch_routing(sc)

    baseline = {
        "ok": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tier": model_tier,
        "dry_run": dry_run,
        "live": live,
        "fixtures": int(fixtures),
        "first_pass_mcaddon_yield": yield_rate,
        "stages": stage_results,
    }
    baseline_path = odir / "gauntlet_baseline.json"
    routing_path = odir / "branch_routing.json"
    baseline_path.write_text(json.dumps(baseline, indent=2), encoding="utf-8", newline="\n")
    routing_path.write_text(json.dumps(routing_doc, indent=2), encoding="utf-8", newline="\n")

    return {
        **baseline,
        "baseline_path": str(baseline_path),
        "routing_path": str(routing_path),
        "routing_alerts": routing_doc["alerts"],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="End-to-End Bedrock Add-On Gauntlet Benchmark.")
    parser.add_argument("--tier", default="frontier", choices=["frontier", "14b", "9b", "3b", "gemma4"])
    parser.add_argument("--fixtures", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--live", action="store_true", help="Run live 10-stage .mcaddon gauntlet with Blind Vision check.")
    parser.add_argument("--db", default="")
    parser.add_argument("--out-dir", default="")
    args = parser.parse_args(argv)

    res = run_gauntlet(
        tier=args.tier,
        fixtures=args.fixtures,
        dry_run=args.dry_run,
        live=args.live,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
        out_dir=Path(args.out_dir) if args.out_dir else None,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
