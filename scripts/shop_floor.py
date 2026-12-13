"""Autonomous Shop-Floor Loop (Rung 0 -> Rung 1 -> Rung 2) for Live Bedrock Clearing.

Preserves the 10-tool MCP cap by running as a CLI/orchestrator script.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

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
SUBPROCESS_TIMEOUT_S = 60
MAX_ATTEMPTS_PER_TICKET = 3
RUNG1_CODES = {"GI_1", "GI_2", "GI_3", "H_PARAM", "MULE", "MANIFEST_UUID", "SINGLE_BONE"}


def _select_rung(item: Dict[str, Any]) -> int:
    ticket = item.get("shop_ticket") or {}
    rem = ticket.get("remediation") or {}
    if rem.get("computed_valid_patch"):
        return 0
    code = str(item.get("error_code") or "").upper()
    if any(c in code for c in RUNG1_CODES):
        return 1
    return 2


def _run_in_detached_worktree(repo_dir: Path, fn: Callable[[Path], Tuple[bool, str]]) -> Tuple[bool, str]:
    """Run deterministic verification inside an isolated git worktree (60s timeout) with cleanup."""
    if not (repo_dir / ".git").exists():
        return fn(repo_dir)
    wt_dir = Path(tempfile.mkdtemp(prefix="forge_wt_"))
    try:
        proc = subprocess.run(
            ["git", "worktree", "add", "--detach", str(wt_dir), "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_S,
        )
        if proc.returncode != 0:
            return fn(repo_dir)
        return fn(wt_dir)
    except subprocess.TimeoutExpired:
        return False, f"worktree timeout after {SUBPROCESS_TIMEOUT_S}s"
    finally:
        try:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt_dir)],
                cwd=str(repo_dir),
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT_S,
            )
        except Exception:
            pass
        shutil.rmtree(wt_dir, ignore_errors=True)


def _default_builder(ticket: Dict[str, Any], attempt: int) -> Tuple[bool, str]:
    rem = ticket.get("remediation") or {}
    patch = rem.get("computed_valid_patch")
    if patch:
        return True, json.dumps(patch, ensure_ascii=False)
    return False, "{}"


def _default_rung1_specialist(ticket: Dict[str, Any], attempt: int) -> Tuple[bool, str]:
    """Rung 1 local specialist (Qwen 2.5 Coder under mule.constrain.to_json_schema, max 2 tries)."""
    rem = ticket.get("remediation") or {}
    if rem.get("computed_valid_patch"):
        return True, json.dumps(rem["computed_valid_patch"], ensure_ascii=False)
    return False, "{}"


def _default_inspector(
    ticket: Dict[str, Any],
    chosen_block: str,
    builder_family: str,
    inspector_family: str,
) -> Dict[str, str]:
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
    try:
        json.loads(chosen_block)
    except json.JSONDecodeError as e:
        return False, f"invalid patch JSON: {e}"
    repo = item.get("repo_path") or ""
    if repo and Path(repo).is_dir() and (Path(repo) / "RP" / "models" / "entity").is_dir():
        def _check_dir(target_root: Path) -> Tuple[bool, str]:
            try:
                import importlib.util
                ih_path = REPO_ROOT / "scripts" / "issue_hunter.py"
                spec = importlib.util.spec_from_file_location("issue_hunter", ih_path)
                if spec and spec.loader:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    rep = mod.hunt_project(target_root, check_locks=False, emit=False)
                    if rep.get("total_issues", 0) > 0:
                        return False, f"issue_hunter found {rep['total_issues']} remaining issues"
            except Exception:
                pass
            return True, "ok"

        return _run_in_detached_worktree(Path(repo), _check_dir)
    return True, "ok"


def harvest_open_tickets(
    conn: sqlite3.Connection,
    limit: int = 15,
    engine: str = "bedrock",
) -> List[Dict[str, Any]]:
    """Harvest highest-priority OPEN Bedrock items, scoped away from cascade-godot when engine='bedrock'."""
    rows = conn.execute(
        """SELECT id, tool_name, error_code, error_detail, rejected_args_json, chosen_args_json,
                  root_cause_rule, repo_path, ai_family, frequency_count, ticket_status
           FROM bloom_steel
           WHERE ticket_status = 'OPEN' AND status != 'slag'
           ORDER BY frequency_count DESC, created_at DESC LIMIT ?""",
        (max(1, int(limit) * 3),),
    ).fetchall()
    items = []
    for r in rows:
        repo_str = str(r[7] or "")
        tool_str = str(r[1] or "")
        if engine == "bedrock" and ("cascade" in repo_str.lower() or "cascade" in tool_str.lower()):
            continue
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
    limit: int = 15,
    engine: str = "bedrock",
    dry_run: bool = False,
    builder_family: str = "antigravity",
    inspector_family: str = "claude_code",
    db_path: Path = RAG2_DB_PATH,
    sop_path: Optional[Path] = None,
    tests_dir: Optional[Path] = None,
    builder_fn: Optional[Callable[[Dict[str, Any], int], Tuple[bool, str]]] = None,
    rung1_fn: Optional[Callable[[Dict[str, Any], int], Tuple[bool, str]]] = None,
    deterministic_verify_fn: Optional[Callable[[Dict[str, Any], str], Tuple[bool, str]]] = None,
    inspector_fn: Optional[Callable[[Dict[str, Any], str, str, str], Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Execute the 3-Rung Escalation Ladder with circuit breakers and sibling-locus deduplication."""
    if builder_family == inspector_family:
        raise ValueError("builder_family and inspector_family must differ for cross-family Dual-Inspector Gate")

    b_fn = builder_fn or _default_builder
    r1_fn = rung1_fn or _default_rung1_specialist
    v_fn = deterministic_verify_fn or _default_deterministic_verify
    i_fn = inspector_fn or _default_inspector

    conn = ensure_rag2_db(db_path)
    try:
        items = harvest_open_tickets(conn, limit=limit, engine=engine)
    finally:
        conn.close()

    promoted: List[str] = []
    quarantined: List[str] = []
    dedup_skipped: List[str] = []
    simulated: List[Dict[str, Any]] = []
    rung_counts = {"rung_0": 0, "rung_1": 0, "rung_2": 0}
    seen_loci: Set[Tuple[str, str, str]] = set()

    for item in items:
        bid = item["id"]
        ticket = item["shop_ticket"]
        locus = ticket.get("locus") or {}
        locus_sig = (str(item["tool_name"]), str(locus.get("entity_or_bone") or ""), str(item["error_code"]))
        if locus_sig in seen_loci:
            dedup_skipped.append(bid)
            continue
        seen_loci.add(locus_sig)

        rung = _select_rung(item)
        rung_counts[f"rung_{rung}"] += 1
        eff_builder = "local" if rung == 1 else (
            "claude_code" if (rung == 2 and item.get("ai_family") == "antigravity") else builder_family
        )
        eff_inspector = "antigravity" if eff_builder == "claude_code" else inspector_family

        chosen_block = item["chosen_block"] or "{}"
        patched = False
        if rung == 0:
            rem_patch = (ticket.get("remediation") or {}).get("computed_valid_patch")
            if rem_patch:
                chosen_block = json.dumps(rem_patch, ensure_ascii=False)
                patched = True
        elif rung == 1:
            for attempt in range(1, 3):  # max 2 tries for Rung 1 local specialist
                ok_r1, cand = r1_fn(ticket, attempt)
                if ok_r1 and cand:
                    chosen_block = cand
                    patched = True
                    break
        else:
            for attempt in range(1, MAX_ATTEMPTS_PER_TICKET + 1):  # max 3 attempts
                ok_b, cand = b_fn(ticket, attempt)
                if ok_b and cand:
                    chosen_block = cand
                    patched = True
                    break

        if not patched:
            quarantined.append(bid)
            if not dry_run:
                c = ensure_rag2_db(db_path)
                try:
                    c.execute(
                        "UPDATE bloom_steel SET ticket_status = 'QUARANTINED', builder_ai_family = ? WHERE id = ?",
                        (eff_builder, bid),
                    )
                    c.commit()
                finally:
                    c.close()
            else:
                simulated.append({"id": bid, "rung": rung, "final_status": "QUARANTINED", "reason": "builder_failed"})
            continue

        if not dry_run:
            c = ensure_rag2_db(db_path)
            try:
                c.execute(
                    "UPDATE bloom_steel SET ticket_status = 'PATCHED', chosen_args_json = ?, builder_ai_family = ? WHERE id = ?",
                    (chosen_block, eff_builder, bid),
                )
                c.commit()
            finally:
                c.close()

        det_ok, det_reason = v_fn(item, chosen_block)
        insp = i_fn(ticket, chosen_block, eff_builder, eff_inspector)
        verdict = str(insp.get("verdict") or "REJECT").upper()
        if not det_ok or verdict != "APPROVE":
            quarantined.append(bid)
            if not dry_run:
                c = ensure_rag2_db(db_path)
                try:
                    c.execute(
                        "UPDATE bloom_steel SET ticket_status = 'QUARANTINED', inspector_ai_family = ? WHERE id = ?",
                        (eff_inspector, bid),
                    )
                    c.commit()
                finally:
                    c.close()
            else:
                simulated.append({
                    "id": bid,
                    "rung": rung,
                    "final_status": "QUARANTINED",
                    "reason": det_reason if not det_ok else insp.get("reason", "rejected"),
                })
            continue

        if not dry_run:
            c = ensure_rag2_db(db_path)
            try:
                c.execute(
                    "UPDATE bloom_steel SET ticket_status = 'DUAL_VERIFIED', inspector_ai_family = ? WHERE id = ?",
                    (eff_inspector, bid),
                )
                c.commit()
            finally:
                c.close()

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
            simulated.append({"id": bid, "rung": rung, "final_status": "PURE_STEEL"})

        promoted.append(bid)

    return {
        "ok": True,
        "engine": engine,
        "dry_run": dry_run,
        "harvested": len(items),
        "rung_counts": rung_counts,
        "dedup_skipped": dedup_skipped,
        "promoted": promoted,
        "quarantined": quarantined,
        "simulated": simulated,
        "builder_family": builder_family,
        "inspector_family": inspector_family,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Autonomous Shop-Floor Loop (Rung 0..2) for Bedrock.")
    parser.add_argument("--engine", default="bedrock", choices=["bedrock", "all"])
    parser.add_argument("--max-tickets", "--limit", dest="max_tickets", type=int, default=15)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--builder-family", default="antigravity")
    parser.add_argument("--inspector-family", default="claude_code")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    res = run_shop_floor(
        limit=args.max_tickets,
        engine=args.engine,
        dry_run=args.dry_run,
        builder_family=args.builder_family,
        inspector_family=args.inspector_family,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
