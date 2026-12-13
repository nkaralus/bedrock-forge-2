"""Structured AI usage logging to <FORGE2_HOME>/logs/ai_usage.jsonl."""
from __future__ import annotations

import json
import os
import uuid
from collections import Counter
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import os_profile

SESSION_ID = uuid.uuid4().hex[:12]
# While a ToolHarness call is running it writes the single enriched record itself; the bus must not double-log.
HARNESS_ACTIVE: ContextVar[bool] = ContextVar("forge2_harness_active", default=False)


def log_path() -> Path:
    return os_profile.detect().home / "logs" / "ai_usage.jsonl"


def ai_family() -> str:
    return os.environ.get("BEDROCK_FORGE_AI_FAMILY") or os.environ.get("FORGE2_AI_FAMILY") or "antigravity"


def append_event(
    tool: str,
    ok: bool,
    elapsed_ms: float,
    project: str = "",
    gate_code: str = "",
    error_summary: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": SESSION_ID,
        "ai_family": ai_family(),
        "tool": tool,
        "project": project,
        "ok": ok,
        "gate_code": gate_code,
        "error_summary": error_summary[:300] if error_summary else "",
        "elapsed_ms": round(elapsed_ms, 2),
    }
    if extra:
        record.update({k: v for k, v in extra.items() if k not in record})
    try:
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=True) + "\n")
    except OSError:
        pass


def read_recent(limit: int = 10) -> List[Dict[str, Any]]:
    p = log_path()
    if not p.is_file():
        return []
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def recent_usage_summary(limit: int = 10) -> Dict[str, Any]:
    rows = read_recent(limit)
    passed = sum(1 for r in rows if r.get("ok"))
    failed = len(rows) - passed
    codes = Counter(r.get("gate_code") or "ERR" for r in rows if not r.get("ok"))
    repeated = {k: v for k, v in codes.items() if v >= 2}
    return {
        "total": len(rows),
        "passed": passed,
        "failed": failed,
        "repeated_rejections": repeated,
        "recent": [{"tool": r.get("tool"), "ok": r.get("ok"), "gate_code": r.get("gate_code")} for r in rows],
    }
