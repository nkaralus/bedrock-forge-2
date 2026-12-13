"""Tier 1 Forge Scrapyard intake: secret-scrubbed trajectory logging to JSONL + SQLite WAL."""
from __future__ import annotations

import json
import os
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from . import os_profile, usage_log, wal_bridge

VALID_OUTCOMES = ("PASS", "TRAP", "ROLLBACK")
VALID_AI_FAMILIES = ("claude_code", "antigravity", "local")

_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+")
_PATHS = re.compile(r"(?i)\b[A-Z]:[\\/]+(?:Users[\\/]+[^\\/\s\"']+)?[^\s\"']*|/(?:home|Users)/[^\s\"']+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

# Context vars shared between ToolHarness and Bus.run so Commit/Rollback gets full scrubbed args without double-logging.
SCRAPYARD_ARGS: ContextVar[Optional[Dict[str, Any]]] = ContextVar("forge2_scrapyard_args", default=None)
SCRAPYARD_TOOL: ContextVar[str] = ContextVar("forge2_scrapyard_tool", default="")
SCRAPYARD_LOGGED: ContextVar[bool] = ContextVar("forge2_scrapyard_logged", default=False)


def scrub_text(text: str) -> str:
    text = _SECRET.sub(r"\1=<redacted>", text)
    text = _EMAIL.sub("<email>", text)
    return _PATHS.sub("<path>", text)


def scrub_value(obj: Any) -> Any:
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if any(s in ks.lower() for s in ("secret", "token", "password", "api_key")):
                out[ks] = "<redacted>"
            else:
                out[ks] = scrub_value(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub_value(v) for v in obj]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return scrub_text(str(obj))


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


def default_wal_db(fs_root: Optional[Path] = None) -> Path:
    if fs_root is not None and Path(fs_root).is_dir():
        return Path(fs_root) / ".forge_bus.sqlite"
    return os_profile.detect().home / ".bedrock-forge-2" / "scrapyard_wal.sqlite"


def append_trajectory(
    tool_name: str,
    full_args: Optional[Dict[str, Any]],
    outcome: str,
    *,
    repo_path: str = "",
    engine: str = "bedrock-forge-2",
    base_revision: int = 0,
    scene_sha256: str = "",
    model_fingerprint: str = "",
    error_code: Optional[str] = None,
    error_detail: str = "",
    diff_summary: str = "",
    session_id: Optional[str] = None,
    ai_family: Optional[str] = None,
    wal_db_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Append one scrubbed trajectory record to scrapyard_YYYY-MM-DD.jsonl AND SQLite WAL."""
    norm_outcome = outcome.upper()
    if norm_outcome not in VALID_OUTCOMES:
        raise ValueError(f"outcome must be one of {VALID_OUTCOMES}, got {outcome!r}")
    dt = now or datetime.now(timezone.utc)
    clean_err_code = str(error_code) if error_code else None
    record: Dict[str, Any] = {
        "timestamp": dt.isoformat(),
        "session_id": session_id or usage_log.SESSION_ID,
        "ai_family": ai_family or resolve_ai_family(),
        "engine": str(engine or "bedrock-forge-2"),
        "repo_path": str(repo_path or ""),
        "tool_name": str(tool_name),
        "full_args": scrub_value(full_args if full_args is not None else {}),
        "base_revision": int(base_revision or 0),
        "scene_sha256": str(scene_sha256 or ""),
        "model_fingerprint": str(model_fingerprint or ""),
        "error_code": clean_err_code,
        "error_detail": scrub_text(str(error_detail or "")),
        "diff_summary": scrub_text(str(diff_summary or "")),
        "outcome": norm_outcome,
    }
    try:
        p = scrapyard_path(dt)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
    try:
        db = wal_db_path or default_wal_db(Path(repo_path) if repo_path else None)
        wal_bridge.record_scrapyard_receipt(db, record)
    except Exception:
        pass
    return record
