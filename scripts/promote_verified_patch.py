"""Monotonicity-Verified Add-On Patch Promoter & Rollback Helper (scripts/promote_verified_patch.py).

Re-verifies strict Battery A-F + check_bp_rp_parity monotonicity in a detached git worktree,
creates a safety git tag `pre-forge-patch-<timestamp>` before `--apply`, records promoted
commits in PURE_STEEL + rag_recipes_fts, and supports clean `--rollback`.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import addon_rules  # noqa: E402
from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_pvp_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _latest_safety_tag(addon_path: Path) -> Optional[str]:
    proc = subprocess.run(
        ["git", "tag", "--list", "pre-forge-patch-*", "--sort=-creatordate"],
        cwd=str(addon_path),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        return None
    tags = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    return tags[0] if tags else None


def promote_verified_patch(
    addon_path: Path,
    patch_file: Optional[Path] = None,
    *,
    dry_run: bool = False,
    apply: bool = False,
    rollback: bool = False,
    db_path: Path = RAG2_DB_PATH,
) -> Dict[str, Any]:
    addon_path = Path(addon_path)
    if not addon_path.is_dir():
        return {"ok": False, "error": f"addon_path not found: {addon_path}"}

    is_git = (addon_path / ".git").exists()
    if rollback:
        if not is_git:
            return {"ok": False, "action": "rollback", "error": "addon_path is not a git repo"}
        tag = _latest_safety_tag(addon_path)
        if not tag:
            return {"ok": False, "action": "rollback", "error": "no pre-forge-patch-* safety tag found"}
        proc = subprocess.run(
            ["git", "reset", "--hard", tag],
            cwd=str(addon_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return {
            "ok": proc.returncode == 0,
            "action": "rollback",
            "addon": addon_path.name,
            "tag": tag,
            "stderr": proc.stderr.strip(),
        }

    if patch_file is None or not Path(patch_file).is_file():
        return {"ok": False, "error": f"patch_file not found: {patch_file}"}
    patch_file = Path(patch_file)

    ap = _load_script("apply_addon_patch")
    pdir = addon_rules.resolve_patches_dir(addon_path)
    verify_res = ap.apply_addon_patch(addon_path, patch_file, dry_run=True, db_path=db_path)
    if not verify_res.get("ok"):
        return verify_res

    if dry_run or not apply:
        return {
            "ok": True,
            "action": "dry_run",
            "addon": addon_path.name,
            "baseline": verify_res["baseline"],
            "final": verify_res["final"],
            "hunks_accepted": verify_res["hunks_accepted"],
            "hunks_rejected": verify_res["hunks_rejected"],
            "verified_patch": verify_res["verified_patch"],
        }

    if verify_res["hunks_accepted"] == 0:
        return {
            "ok": True,
            "action": "apply_skipped_zero_accepted",
            "addon": addon_path.name,
            "hunks_accepted": 0,
            "hunks_rejected": verify_res["hunks_rejected"],
        }

    safety_tag = ""
    if is_git:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safety_tag = f"pre-forge-patch-{ts}"
        tag_proc = subprocess.run(
            ["git", "tag", safety_tag],
            cwd=str(addon_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if tag_proc.returncode != 0:
            return {"ok": False, "error": f"failed to create safety tag {safety_tag}: {tag_proc.stderr.strip()}"}

    verified_patch = Path(verify_res["verified_patch"])
    # Apply verified hunks directly on addon_path using deterministic/unified applier
    hunks = ap.parse_patch_hunks(verified_patch.read_text(encoding="utf-8"))
    applied_count = 0
    for h in hunks:
        t = addon_path / h["file"]
        if h["is_unified"] and ap._apply_unified_hunk_python(t, h["header"], h["body"]):
            applied_count += 1

    commit_sha = ""
    if is_git and applied_count > 0:
        subprocess.run(["git", "add", "-A"], cwd=str(addon_path), capture_output=True, timeout=30)
        cproc = subprocess.run(
            ["git", "commit", "-m", f"chore(forge): apply {applied_count} monotonicity-verified patch hunk(s)"],
            cwd=str(addon_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if cproc.returncode == 0:
            rproc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(addon_path), capture_output=True, text=True, timeout=15)
            commit_sha = rproc.stdout.strip()

    conn = ensure_rag2_db(db_path)
    try:
        pid = f"pure-promoted-{addon_path.name}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        conn.execute(
            """INSERT OR REPLACE INTO pure_steel
               (id, bloom_id, tool_name, error_code, title, root_cause_rule,
                rejected_args_json, chosen_args_json, working_json_or_code,
                sop_rule, validator_stub_path, promoted_at)
               VALUES (?, ?, 'promote_verified_patch', 'MONOTONICITY_VERIFIED', ?, ?, '{}', ?, ?, ?, '', ?)""",
            (
                pid,
                f"bloom-{pid}",
                f"Promoted {applied_count} verified hunk(s) to {addon_path.name}",
                f"Baseline {verify_res['baseline']['total']} -> Final {verify_res['final']['total']}",
                json.dumps({"commit_sha": commit_sha, "safety_tag": safety_tag, "organic_weight": 1.5}),
                str(verified_patch),
                f"Monotonicity-verified promotion for {addon_path.name}",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.execute(
            """INSERT INTO rag_recipes_fts (error_code, gate, rule_text, fix_formula, golden_packet_json)
               VALUES ('MONOTONICITY_VERIFIED', 'promote_verified_patch', ?, ?, ?)""",
            (
                f"Promoted {applied_count} verified hunk(s) to {addon_path.name}",
                f"Apply {verified_patch.name} after pre-forge-patch safety tag",
                json.dumps({"addon": addon_path.name, "commit_sha": commit_sha, "safety_tag": safety_tag}),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # Append promotion log strictly inside <addon_path>/patches/
    log_path = pdir / "promotion_log.jsonl"
    with log_path.open("a", encoding="utf-8", newline="\n") as lf:
        lf.write(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "addon": addon_path.name,
            "safety_tag": safety_tag,
            "commit_sha": commit_sha,
            "applied_hunks": applied_count,
            "verified_patch": str(verified_patch),
        }) + "\n")

    return {
        "ok": True,
        "action": "applied",
        "addon": addon_path.name,
        "safety_tag": safety_tag,
        "commit_sha": commit_sha,
        "applied_hunks": applied_count,
        "baseline": verify_res["baseline"],
        "final": verify_res["final"],
        "verified_patch": str(verified_patch),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Promote or rollback monotonicity-verified add-on patches.")
    parser.add_argument("--addon-path", required=True)
    parser.add_argument("--patch-file", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    res = promote_verified_patch(
        Path(args.addon_path),
        Path(args.patch_file) if args.patch_file else None,
        dry_run=args.dry_run,
        apply=args.apply,
        rollback=args.rollback,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
