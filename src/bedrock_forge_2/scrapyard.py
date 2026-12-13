"""Tier 1 Forge Scrapyard intake: full unhashed trajectory logging to ~/.bedrock-forge-2/trajectories/."""
from __future__ import annotations

import json
import os
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from . import os_profile, usage_log

VALID_OUTCOMES = ("PASS", "TRAP", "ROLLBACK")

# Context vars shared between ToolHarness and Bus.run so Commit/Rollback gets full unhashed args without double-logging.
SCRAPYARD_ARGS: ContextVar[Optional[Dict[str, Any]]] = ContextVar("forge2_scrapyard_args", default=None)
SCRAPYARD_TOOL: ContextVar[str] = ContextVar("forge2_scrapyard_tool", default="")
SCRAPYARD_LOGGED: ContextVar[bool] = ContextVar("forge2_scrapyard_logged", default=False)


def resolve_ai_family(env: Optional[Mapping[str, str]] = None, *, fail_closed: bool = False) -> str:
    e = os.environ if env is None else env
    fam = (e.get("BEDROCK_FORGE_AI_FAMILY") or e.get("FORGE2_AI_FAMILY") or "").strip()
    if not fam:
        if fail_closed:
            raise RuntimeError("BEDROCK_FORGE_AI_FAMILY is required (fail-closed)")
        return "antigravity"
    return fam


def scrapyard_dir() -> Path:
    return os_profile.detect().home / ".bedrock-forge-2" / "trajectories"


def scrapyard_path(now: Optional[datetime] = None) -> Path:
    dt = now or datetime.now(timezone.utc)
    return scrapyard_dir() / f"scrapyard_{dt.strftime('%Y-%m-%d')}.jsonl"


def _json_safe(obj: Any) -> Any:
    try:
        json.dumps(obj, ensure_ascii=False)
        return obj
    except TypeError:
        if isinstance(obj, dict):
            return {str(k): _json_safe(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_json_safe(v) for v in obj]
        return str(obj)


def append_trajectory(
    tool_name: str,
    full_args: Optional[Dict[str, Any]],
    outcome: str,
    *,
    repo_path: str = "",
    error_code: str = "",
    error_detail: str = "",
    diff_summary: str = "",
    session_id: Optional[str] = None,
    ai_family: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Append one full unhashed trajectory record to scrapyard_YYYY-MM-DD.jsonl."""
    norm_outcome = outcome.upper()
    if norm_outcome not in VALID_OUTCOMES:
        raise ValueError(f"outcome must be one of {VALID_OUTCOMES}, got {outcome!r}")
    dt = now or datetime.now(timezone.utc)
    record: Dict[str, Any] = {
        "timestamp": dt.isoformat(),
        "session_id": session_id or usage_log.SESSION_ID,
        "ai_family": ai_family or resolve_ai_family(),
        "repo_path": str(repo_path or ""),
        "tool_name": str(tool_name),
        "full_args": _json_safe(full_args if full_args is not None else {}),
        "error_code": str(error_code or ""),
        "error_detail": str(error_detail or ""),
        "diff_summary": str(diff_summary or ""),
        "outcome": norm_outcome,
    }
    try:
        p = scrapyard_path(dt)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return record
