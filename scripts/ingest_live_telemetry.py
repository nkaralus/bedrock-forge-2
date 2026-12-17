"""Post-playtest [FORGE_TELEMETRY] ingest & optimize runner (scripts/ingest_live_telemetry.py).

Locates the newest Minecraft Bedrock ContentLog*.txt, stages it into <project>/telemetry/live_content.log,
runs studio_build(op="collect_telemetry") onto 10.2.2.0/24 (%TelemetryCollector, ref 10.2.2.17), and prints
tick_ms percentiles, entity/friction metrics, and deterministic (or opt-in --optimize-llm) optimization proposals.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bedrock_forge_2 import lod_budget, os_profile, pack, server  # noqa: E402
from bedrock_forge_2.bus import Bus  # noqa: E402


def find_latest_content_log(log_dir: Optional[Path] = None) -> Optional[Path]:
    """Return the newest ContentLog*.txt in Bedrock's log folder (resolved via os_profile)."""
    candidates: List[Path] = []
    if log_dir is not None:
        candidates.append(Path(log_dir))
    else:
        prof = os_profile.detect()
        candidates.extend([
            prof.home / "AppData" / "Roaming" / "Minecraft Bedrock" / "logs",
            prof.com_mojang.parent.parent / "logs",
        ])
    for d in candidates:
        if d.is_dir():
            logs = sorted(d.glob("ContentLog*.txt"), key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
            if logs:
                return logs[0]
    return None


def run_ingest(
    project: str,
    *,
    log_file: Optional[Path] = None,
    log_dir: Optional[Path] = None,
    budget_ms: float = 5.0,
    append: bool = False,
    optimize_llm: bool = False,
    summary_only: bool = False,
) -> Dict[str, Any]:
    src_log = Path(log_file) if log_file else find_latest_content_log(log_dir)
    if src_log is None or not src_log.is_file():
        return {"ok": False, "error": "no ContentLog*.txt found", "log_dir": str(log_dir or "")}

    if summary_only:
        from bedrock_forge_2 import telemetry_collector as tc
        ingested = tc.ingest(src_log.read_text(encoding="utf-8", errors="ignore"))
        frames = ingested.get("frames") or []
        dropped = ingested.get("dropped", 0)
        summary = tc.summarize(frames, budget_ms=float(budget_ms))
        return {
            "ok": True,
            "summary_only": True,
            "source_log": str(src_log),
            "frames": len(frames),
            "dropped": dropped,
            "tick_ms": summary.get("tick_ms"),
            "wall_tick_ms": summary.get("wall_tick_ms"),
            "script_ms": summary.get("script_ms"),
            "entities": summary.get("entities"),
            "friction": summary.get("friction"),
            "ai_transitions": summary.get("ai_transitions"),
        }

    root = server._root(project)
    rel_src = "telemetry/live_content.log"
    pack.write_text(root, rel_src, src_log.read_text(encoding="utf-8", errors="ignore"))

    collected = json.loads(server.studio_build(
        "collect_telemetry",
        {"source": rel_src, "budget_ms": float(budget_ms), "append": bool(append)},
        project,
    ))
    summary = collected.get("summary") or {}
    lod_advice: Dict[str, Any] = {}
    if "tick_ms" in summary and "entities" in summary:
        lod_advice = lod_budget.plan({
            "total_ops": max(1, int(summary["entities"].get("max") or 1)),
            "measured_tick_ms": float(summary["tick_ms"].get("p95") or 1.0),
            "target_tick_ms": float(budget_ms),
        })

    llm_opt: Optional[Dict[str, Any]] = None
    if optimize_llm:
        llm_opt = json.loads(server.forge_guide(
            task="Analyze live [FORGE_TELEMETRY] frames and propose tick optimizations",
            repo_path=project,
            mode="telemetry_optimize",
        ))

    node = Bus().registry.get("%TelemetryCollector")
    return {
        "ok": True,
        "project": project,
        "source_log": str(src_log),
        "frames": collected.get("frames", 0),
        "dropped": collected.get("dropped", 0),
        "bus": {
            **(collected.get("bus") or {}),
            "ref": node.ip if node else "10.2.2.17",
        },
        "tick_ms": summary.get("tick_ms"),
        "wall_tick_ms": summary.get("wall_tick_ms"),
        "script_ms": summary.get("script_ms"),
        "entities": summary.get("entities"),
        "friction": summary.get("friction"),
        "ai_transitions": summary.get("ai_transitions"),
        "lod_advice": lod_advice,
        "llm_optimizations": llm_opt,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default="forge_sentinel", help="Target Forge 2 project name under FORGE2_PROJECTS.")
    ap.add_argument("--log-dir", default="", help="Optional ContentLog directory override.")
    ap.add_argument("--log-file", default="", help="Optional explicit ContentLog*.txt path.")
    ap.add_argument("--budget-ms", type=float, default=5.0, help="Target tick budget in ms.")
    ap.add_argument("--append", action="store_true", help="Merge with existing telemetry/frames.jsonl.")
    ap.add_argument("--optimize-llm", action="store_true", help="Also run forge_guide(mode='telemetry_optimize') on local LLM.")
    ap.add_argument("--summary-only", action="store_true", help="Read-only summary without requiring a workspace project.")
    args = ap.parse_args(argv)
    os.environ.setdefault("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    res = run_ingest(
        args.project,
        log_file=Path(args.log_file) if args.log_file else None,
        log_dir=Path(args.log_dir) if args.log_dir else None,
        budget_ms=args.budget_ms,
        append=args.append,
        optimize_llm=args.optimize_llm,
        summary_only=args.summary_only,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
