"""Tier 1 CLI & PostToolUse hook recorder for Forge Scrapyard (~/.bedrock-forge-2/trajectories/ + SQLite WAL).

Supports:
1. Claude Code PostToolUse hook (`--hook`, reads hook JSON from stdin).
2. Direct CLI recording (`--tool`, `--outcome`, `--repo`, `--base-revision`, `--args`, `--error-code`, `--error-detail`, `--diff-summary`).
3. Command wrapper (`--run -- <cmd...>`): executes the command, captures exit code + stderr/stdout + git diff stat, and logs PASS/TRAP + SQLite WAL receipt.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bedrock_forge_2 import scrapyard, wal_bridge  # noqa: E402

TRACKED_SCRIPTS = ("gen_content.py", "make_art.py", "validate.py", "build_pack.ps1")


def _git_diff_summary(repo_path: str) -> str:
    if not repo_path or not Path(repo_path).is_dir():
        return ""
    try:
        proc = subprocess.run(
            ["git", "diff", "--stat", "--no-color"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()[:1200]
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _resolve_rev_and_sha(repo_path: str, base_revision: Optional[int]) -> tuple[int, str]:
    root = Path(repo_path) if repo_path else None
    rev, sha = wal_bridge.current_state(root)
    if base_revision is not None and base_revision >= 0:
        rev = int(base_revision)
    return rev, sha


def _parse_hook_payload(raw: str) -> Dict[str, Any]:
    def _load(text: str) -> Any:
        return json.loads(text) if text.strip() else {}

    try:
        data = _load(raw)
    except json.JSONDecodeError:
        # Unescaped Windows paths (C:\Users\...) are invalid JSON escapes: double any lone backslash and retry.
        import re
        try:
            data = _load(re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', raw))
        except json.JSONDecodeError:
            return {"raw": raw[:500]}
    if isinstance(data, dict):
        for key in ("cwd", "transcript_path"):
            if isinstance(data.get(key), str):
                data[key] = data[key].replace("\\", "/")
        return data
    return {"raw": data}


def record_post_tool_use(
    payload: Dict[str, Any],
    ai_family: Optional[str] = None,
    base_revision: Optional[int] = None,
    engine: str = "bedrock-forge-2",
) -> Optional[Dict[str, Any]]:
    """Record a Claude Code PostToolUse hook payload into scrapyard + SQLite WAL."""
    tool_name = str(payload.get("tool_name") or payload.get("tool") or "cli")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    tool_resp = payload.get("tool_response")
    cwd = str(payload.get("cwd") or os.getcwd())
    session_id = str(payload.get("session_id") or "") or None

    cmd = str(tool_input.get("command") or "")
    for script in TRACKED_SCRIPTS:
        if script in cmd:
            tool_name = f"cli:{script}"
            break

    is_error = False
    error_code: Optional[str] = None
    error_detail = ""
    if isinstance(tool_resp, dict):
        is_error = bool(tool_resp.get("is_error") or tool_resp.get("exit_code", 0) not in (0, None))
        if is_error:
            error_code = str(tool_resp.get("error_code") or f"EXIT_{tool_resp.get('exit_code', 1)}")
            error_detail = str(tool_resp.get("stderr") or tool_resp.get("error") or tool_resp.get("stdout") or "")[:1000]
    elif isinstance(tool_resp, str) and ("Traceback" in tool_resp or "Error:" in tool_resp):
        is_error = True
        error_code = "CLI_ERROR"
        error_detail = tool_resp[:1000]

    outcome = "TRAP" if is_error else "PASS"
    diff_summary = _git_diff_summary(cwd)
    rev, sha = _resolve_rev_and_sha(cwd, base_revision)
    fam = ai_family or os.environ.get("BEDROCK_FORGE_AI_FAMILY") or "claude_code"
    return scrapyard.append_trajectory(
        tool_name=tool_name,
        full_args=tool_input,
        outcome=outcome,
        repo_path=cwd,
        engine=engine,
        base_revision=rev,
        scene_sha256=sha,
        error_code=error_code,
        error_detail=error_detail,
        diff_summary=diff_summary,
        session_id=session_id,
        ai_family=fam,
    )


def run_and_record(
    cmd: List[str],
    *,
    tool_name: str = "",
    repo_path: str = "",
    base_revision: Optional[int] = None,
    engine: str = "bedrock-forge-2",
    model_fingerprint: str = "",
    ai_family: Optional[str] = None,
    session_id: Optional[str] = None,
) -> int:
    cwd = repo_path or os.getcwd()
    label = tool_name
    if not label:
        joined = " ".join(cmd)
        label = next((f"cli:{s}" for s in TRACKED_SCRIPTS if s in joined), f"cli:{Path(cmd[0]).name}")
    rev, sha = _resolve_rev_and_sha(cwd, base_revision)
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    ok = proc.returncode == 0
    error_code = None if ok else f"EXIT_{proc.returncode}"
    error_detail = "" if ok else (proc.stderr or proc.stdout or "")[:1500]
    diff_summary = _git_diff_summary(cwd)
    scrapyard.append_trajectory(
        tool_name=label,
        full_args={"command": cmd, "cwd": cwd},
        outcome="PASS" if ok else "TRAP",
        repo_path=cwd,
        engine=engine,
        base_revision=rev,
        scene_sha256=sha,
        model_fingerprint=model_fingerprint,
        error_code=error_code,
        error_detail=error_detail,
        diff_summary=diff_summary,
        session_id=session_id,
        ai_family=ai_family,
    )
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Record CLI/script runs into Forge Scrapyard + SQLite WAL.")
    parser.add_argument("--hook", action="store_true", help="Read Claude Code PostToolUse JSON from stdin.")
    parser.add_argument("--run", action="store_true", help="Execute command after -- and record its outcome.")
    parser.add_argument("--tool", default="", help="Tool/script name (e.g. cli:gen_content.py).")
    parser.add_argument("--repo", default="", help="Repository or project path.")
    parser.add_argument("--base-revision", type=int, default=None, help="Explicit OCC_LOCK base_revision.")
    parser.add_argument("--engine", default="bedrock-forge-2", help="Engine name (bedrock-forge-2 or cascade-godot).")
    parser.add_argument("--model-fingerprint", default="", help="Model file or fingerprint.")
    parser.add_argument("--outcome", default="PASS", choices=["PASS", "TRAP", "ROLLBACK"])
    parser.add_argument("--args", default="{}", help="JSON object of full arguments (secret-scrubbed).")
    parser.add_argument("--error-code", default="")
    parser.add_argument("--error-detail", default="")
    parser.add_argument("--diff-summary", default="")
    parser.add_argument("--session-id", default="")
    parser.add_argument("--ai-family", default="")
    args, rest = parser.parse_known_args(argv)

    if args.hook:
        raw = sys.stdin.read() if not sys.stdin.isatty() else "{}"
        record_post_tool_use(
            _parse_hook_payload(raw),
            ai_family=args.ai_family or None,
            base_revision=args.base_revision,
            engine=args.engine,
        )
        return 0

    if args.run:
        cmd = rest[1:] if rest and rest[0] == "--" else rest
        if not cmd:
            parser.error("--run requires a command after --")
        return run_and_record(
            cmd,
            tool_name=args.tool,
            repo_path=args.repo,
            base_revision=args.base_revision,
            engine=args.engine,
            model_fingerprint=args.model_fingerprint,
            ai_family=args.ai_family or None,
            session_id=args.session_id or None,
        )

    try:
        parsed_args = json.loads(args.args) if args.args else {}
    except json.JSONDecodeError:
        parsed_args = {"raw_args": args.args}
    repo = args.repo or os.getcwd()
    rev, sha = _resolve_rev_and_sha(repo, args.base_revision)
    diff_summary = args.diff_summary or _git_diff_summary(repo)
    scrapyard.append_trajectory(
        tool_name=args.tool or "cli:manual",
        full_args=parsed_args if isinstance(parsed_args, dict) else {"value": parsed_args},
        outcome=args.outcome,
        repo_path=repo,
        engine=args.engine,
        base_revision=rev,
        scene_sha256=sha,
        model_fingerprint=args.model_fingerprint,
        error_code=args.error_code or None,
        error_detail=args.error_detail,
        diff_summary=diff_summary,
        session_id=args.session_id or None,
        ai_family=args.ai_family or None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
