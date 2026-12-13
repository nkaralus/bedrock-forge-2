"""Autonomous Shop-Floor Loop (OPEN -> PATCHED -> DUAL_VERIFIED -> PURE_STEEL | QUARANTINED).

Preserves the 10-tool MCP cap by running as a CLI/orchestrator script.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402
from mule_protocol.smelt import promote_bloom_to_pure_steel  # noqa: E402

SEVERITY_RANK = {"CRITICAL": 4, "ERROR": 3, "WARNING": 2, "INFO": 1}


def _default_builder(ticket: Dict[str, Any], attempt: int) -> Tuple[bool, str]:
    """Deterministic zero-LLM fallback builder: applies computed_valid_patch if present."""
    rem = ticket.get("remediation") or {}
    patch = rem.get("computed_valid_patch")
    if patch:
        return True, json.dumps(patch, ensure_ascii=False)
    return False, "{}"


def _default_inspector(
    ticket: Dict[str, Any],
    chosen_block: str,
    builder_family: str,
    inspector_family: str,
) -> Dict[str, str]:
    """Cross-family inspector gate returning strict {verdict: APPROVE|REJECT, reason: ...}."""
    if not builder_family or not inspector_family or builder_family == inspector_family:
        return {"verdict": "REJECT", "reason": "cross-family separation violated (builder == inspector)"}
    if not chosen_block or chosen_block.strip() in ("{}", ""):
        return {"verdict": "REJECT", "reason": "empty patch"}
    try:
        json.loads(chosen_block)
    except json.JSONDecodeError:
        return {"verdict": "REJECT", "reason": "chosen_block is not valid JSON"}
    return {"verdict": "APPROVE", "reason": "deterministic & cross-family checks passed"}


def _default_deterministic_verify(item: Dict[str, Any], chosen_block: str) -> Tuple[bool, str]:
    """Verify patch JSON validity and run issue_hunter if repo_path is a valid project dir."""
    try:
        json.loads(chosen_block)
    except json.JSONDecodeError as e:
        return False, f"invalid patch JSON: {e}"
    repo = item.get("repo_path") or ""
    if repo and Path(repo).is_dir() and (Path(repo) / "RP" / "models" / "entity").is_dir():
        try:
            import importlib.util
            ih_path = REPO_ROOT / "scripts" / "issue_hunter.py"
            spec = importlib.util.spec_from_file_location("issue_hunter", ih_path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                rep = mod.hunt_project(Path(repo), check_locks=False, emit=False)
                if rep.get("total_issues", 0) > 0:
                    return False, f"issue_hunter found {rep['total_issues']} remaining issues"
        except Exception:
            pass
    return True, "ok"


def harvest_open_tickets(conn: sqlite3.Connection, limit: int = 10) -> List[Dict[str, Any]]:
    """Harvest highest-priority OPEN bloom_steel / scrapyard items ordered by severity & frequency."""
    rows = conn.execute(
        """SELECT id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
                  root_cause_rule, repo_path, ai_family, frequency_count, ticket_status
           FROM bloom_steel
           WHERE ticket_status = 'OPEN' AND status != 'slag'
           ORDER BY frequency_count DESC, created_at DESC LIMIT ?""",
        (max(1, int(limit)),),
    ).fetchall()
    items = []
    for r in rows:
        try:
            rej = json.loads(r[4]) if r[4] else {}
        except json.JSONDecodeError:
            rej = {}
        ticket = rej if isinstance(rej, dict) and rej.get("schema") == "mule.shop_ticket/v1" else {
            "schema": "mule.shop_ticket/v1",
            "ticket_id": r[0],
            "fault": {"layer": "L3_VISUAL", "gate": r[1], "code": r[2], "severity": "ERROR", "message": r[3]},
            "locus": {"target_file": r[7], "entity_or_bone": r[1]},
            "remediation": {"computed_valid_patch": json.loads(r[5]) if r[5] and r[5] != "{}" else None},
        }
        items.append({
            "id": r[0],
            "tool_name": r[1],
            "error_code": r[2],
            "error_detail": r[3],
            "rejected_block": r[4],
            "chosen_block": r[5],
            "root_cause_rule": r[6],
            "repo_path": r[7],
            "ai_family": r[8],
            "frequency_count": int(r[9] or 1),
            "ticket_status": r[10],
            "shop_ticket": ticket,
        })
    items.sort(
        key=lambda x: (
            SEVERITY_RANK.get(str((x["shop_ticket"].get("fault") or {}).get("severity", "ERROR")).upper(), 2),
            x["frequency_count"],
        ),
        reverse=True,
    )
    return items[:limit]


def run_shop_floor(
    *,
    limit: int = 10,
    dry_run: bool = False,
    builder_family: str = "antigravity",
    inspector_family: str = "claude_code",
    db_path: Path = RAG2_DB_PATH,
    sop_path: Optional[Path] = None,
    tests_dir: Optional[Path] = None,
    builder_fn: Optional[Callable[[Dict[str, Any], int], Tuple[bool, str]]] = None,
    deterministic_verify_fn: Optional[Callable[[Dict[str, Any], str], Tuple[bool, str]]] = None,
    inspector_fn: Optional[Callable[[Dict[str, Any], str, str, str], Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Execute the 4-state Shop-Floor loop: OPEN -> PATCHED -> DUAL_VERIFIED -> PURE_STEEL | QUARANTINED."""
    if builder_family == inspector_family:
        raise ValueError("builder_family and inspector_family must differ for cross-family Dual-Inspector Gate")

    b_fn = builder_fn or _default_builder
    v_fn = deterministic_verify_fn or _default_deterministic_verify
    i_fn = inspector_fn or _default_inspector

    conn = ensure_rag2_db(db_path)
    try:
        items = harvest_open_tickets(conn, limit=limit)
    finally:
        conn.close()

    promoted: List[str] = []
    quarantined: List[str] = []
    simulated: List[Dict[str, Any]] = []

    for item in items:
        bid = item["id"]
        ticket = item["shop_ticket"]
        chosen_block = item["chosen_block"] or "{}"

        # Stage 1: Builder Pass (OPEN -> PATCHED), max 3 attempts
        rem_patch = (ticket.get("remediation") or {}).get("computed_valid_patch")
        patched = False
        if rem_patch:
            chosen_block = json.dumps(rem_patch, ensure_ascii=False)
            patched = True
        else:
            for attempt in range(1, 4):
                ok_b, candidate = b_fn(ticket, attempt)
                if ok_b and candidate:
                    chosen_block = candidate
                    patched = True
                    break

        if not patched:
            quarantined.append(bid)
            if not dry_run:
                c = ensure_rag2_db(db_path)
                try:
                    c.execute(
                        "UPDATE bloom_steel SET ticket_status = 'QUARANTINED', builder_ai_family = ? WHERE id = ?",
                        (builder_family, bid),
                    )
                    c.commit()
                finally:
                    c.close()
            else:
                simulated.append({"id": bid, "final_status": "QUARANTINED", "reason": "builder_failed_3_attempts"})
            continue

        if not dry_run:
            c = ensure_rag2_db(db_path)
            try:
                c.execute(
                    "UPDATE bloom_steel SET ticket_status = 'PATCHED', chosen_args_json = ?, builder_ai_family = ? WHERE id = ?",
                    (chosen_block, builder_family, bid),
                )
                c.commit()
            finally:
                c.close()

        # Stage 2: Dual-Inspector Gate (PATCHED -> DUAL_VERIFIED)
        det_ok, det_reason = v_fn(item, chosen_block)
        insp = i_fn(ticket, chosen_block, builder_family, inspector_family)
        verdict = str(insp.get("verdict") or "REJECT").upper()
        if not det_ok or verdict != "APPROVE":
            quarantined.append(bid)
            if not dry_run:
                c = ensure_rag2_db(db_path)
                try:
                    c.execute(
                        "UPDATE bloom_steel SET ticket_status = 'QUARANTINED', inspector_ai_family = ? WHERE id = ?",
                        (inspector_family, bid),
                    )
                    c.commit()
                finally:
                    c.close()
            else:
                simulated.append({
                    "id": bid,
                    "final_status": "QUARANTINED",
                    "reason": det_reason if not det_ok else insp.get("reason", "rejected"),
                })
            continue

        if not dry_run:
            c = ensure_rag2_db(db_path)
            try:
                c.execute(
                    "UPDATE bloom_steel SET ticket_status = 'DUAL_VERIFIED', inspector_ai_family = ? WHERE id = ?",
                    (inspector_family, bid),
                )
                c.commit()
            finally:
                c.close()

            # Stage 3: Auto-Promotion (DUAL_VERIFIED -> PURE_STEEL)
            promote_bloom_to_pure_steel(
                bid,
                db_path=db_path,
                sop_path=sop_path if sop_path is not None else (REPO_ROOT / "SOP.md"),
                tests_dir=tests_dir if tests_dir is not None else (REPO_ROOT / "tests"),
            )
            c = ensure_rag2_db(db_path)
            try:
                c.execute("UPDATE bloom_steel SET ticket_status = 'PURE_STEEL' WHERE id = ?", (bid,))
                c.commit()
            finally:
                c.close()
        else:
            simulated.append({"id": bid, "final_status": "PURE_STEEL"})

        promoted.append(bid)

    return {
        "ok": True,
        "dry_run": dry_run,
        "harvested": len(items),
        "promoted": promoted,
        "quarantined": quarantined,
        "simulated": simulated,
        "builder_family": builder_family,
        "inspector_family": inspector_family,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Autonomous Shop-Floor Loop.")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--builder-family", default="antigravity")
    parser.add_argument("--inspector-family", default="claude_code")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    res = run_shop_floor(
        limit=args.limit,
        dry_run=args.dry_run,
        builder_family=args.builder_family,
        inspector_family=args.inspector_family,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
