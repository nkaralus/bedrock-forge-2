"""Multi-level AI branch telemetry: one ``branch_telemetry`` row per studio_build sub-operation and per gate call.

Stored in ``<project>/.forge_bus.sqlite`` (WAL) next to the engine-telemetry-bus checkpoints. Columns:
``(branch_id, ai_family, model_tag, rung, attempt_num, latency_ms, outcome, fault_code)`` plus ``ts`` and ``op``.

* ``branch_id``    one id per bus call (``<session>:<project>:<frame>``); the steps of a ``run_branch`` share it.
* ``ai_family``    ``BEDROCK_FORGE_AI_FAMILY`` (``claude_code``, ``antigravity``, ``issue_hunter`` ...).
* ``model_tag`` / ``rung``  from ``config/branch_routing.json`` (``FORGE2_BRANCH_ROUTING`` overrides the path). Deterministic
  CPU ops (``mesh_*``, ``anim_*``, ``compile_geo``, ``paint_pbr``, gates) are rung 0: no LLM call.
* ``attempt_num``  1 + the failures of the same op since its last PASS in this project.
* ``outcome``      ``PASS`` | ``TRAP`` (refused before the handler) | ``ROLLBACK`` (handler / verify failed) | ``FAIL`` (a branch step).
* ``fault_code``   stable code (MULE, GI_2, H_PARAM, COPLANAR_Z_FIGHT, DETACHED_HIERARCHY, UV_OVERLAP ...) or empty.

Telemetry must never break a build: every failure here is swallowed.
"""
from __future__ import annotations

import contextvars
import fnmatch
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

DB_NAME = ".forge_bus.sqlite"
SESSION = uuid.uuid4().hex[:8]
BRANCH_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("forge_branch_id", default=None)
DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "branch_routing.json"
_FALLBACK_POLICY: Dict[str, Any] = {"default": {"rung": 0, "model_tag": "deterministic"}, "ai_families": {}, "ops": {}}
_CODE = re.compile(r"^([A-Z][A-Z0-9_]{2,40})\b")
DDL = """CREATE TABLE IF NOT EXISTS branch_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    op TEXT NOT NULL,
    ai_family TEXT NOT NULL,
    model_tag TEXT NOT NULL,
    rung INTEGER NOT NULL,
    attempt_num INTEGER NOT NULL,
    latency_ms REAL NOT NULL,
    outcome TEXT NOT NULL,
    fault_code TEXT NOT NULL DEFAULT ''
)"""


def load_policy(path: Optional[Path] = None) -> Dict[str, Any]:
    p = Path(path or os.environ.get("FORGE2_BRANCH_ROUTING") or DEFAULT_POLICY_PATH)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else _FALLBACK_POLICY
    except (OSError, ValueError):
        return _FALLBACK_POLICY


def resolve_route(op: str, ai_family: str, policy: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """``{rung, model_tag}`` for an op and an AI family; the longest matching ``ops`` glob wins."""
    pol = policy if policy is not None else load_policy()
    base = dict(pol.get("default") or {})
    fam = (pol.get("ai_families") or {}).get(ai_family) or {}
    best, best_len = None, -1
    for pat, val in (pol.get("ops") or {}).items():
        if fnmatch.fnmatchcase(op, pat) and len(pat) > best_len and isinstance(val, dict):
            best, best_len = val, len(pat)
    rung = (best or {}).get("rung", base.get("rung", 0))
    tag = (os.environ.get("BEDROCK_FORGE_MODEL_TAG") or fam.get("model_tag") or (best or {}).get("model_tag") or base.get("model_tag") or "deterministic")
    return {"rung": int(rung), "model_tag": str(tag)}


def fault_code_of(exc: BaseException, default: Optional[str] = None) -> str:
    code = getattr(exc, "code", None) or getattr(exc, "stage", None)
    if isinstance(code, str) and code:
        return code
    m = _CODE.match(str(exc))
    return m.group(1) if m else (default or type(exc).__name__)


def _family() -> str:
    return (os.environ.get("BEDROCK_FORGE_AI_FAMILY") or os.environ.get("FORGE2_AI_FAMILY") or "unknown").strip() or "unknown"


def current_branch_id(root: Path) -> str:
    return BRANCH_ID.get() or f"{SESSION}:{Path(root).name}"


def record(root: Optional[Path], op: str, *, ok: bool, latency_ms: float, fault_code: str = "", outcome: Optional[str] = None,
           step: Optional[int] = None, ai_family: Optional[str] = None, branch_id: Optional[str] = None) -> Optional[int]:
    """Append one row; returns its id, or None when there is no project DB to write to or the write failed."""
    if root is None:
        return None
    try:
        root = Path(root)
        if not root.is_dir():
            return None
        fam = ai_family or _family()
        route = resolve_route(op, fam)
        bid = branch_id or current_branch_id(root)
        out = outcome or ("PASS" if ok else "FAIL")
        conn = sqlite3.connect(str(root / DB_NAME), timeout=5.0, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute(DDL)
            attempt = 1
            if not ok:
                last_pass = conn.execute("SELECT COALESCE(MAX(id), 0) FROM branch_telemetry WHERE op = ? AND outcome = 'PASS'", (op,)).fetchone()[0]
                attempt += conn.execute("SELECT COUNT(*) FROM branch_telemetry WHERE op = ? AND id > ? AND outcome != 'PASS'", (op, last_pass)).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO branch_telemetry (ts, branch_id, op, ai_family, model_tag, rung, attempt_num, latency_ms, outcome, fault_code) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), bid if step is None else f"{bid}#{step}", op, fam, route["model_tag"], route["rung"],
                 attempt, round(float(latency_ms), 3), out, fault_code if not ok else ""))
            return int(cur.lastrowid)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - telemetry never breaks a build
        return None


def summary(root: Path) -> Dict[str, Any]:
    """Per-op counts, pass rates and latency for a project (read-only; {} without a DB)."""
    db = Path(root) / DB_NAME
    if not db.is_file():
        return {}
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute("SELECT op, COUNT(*), SUM(outcome = 'PASS'), AVG(latency_ms), MAX(attempt_num) FROM branch_telemetry GROUP BY op ORDER BY op").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return {op: {"calls": n, "pass": int(p or 0), "avg_ms": round(a or 0.0, 2), "max_attempt": m} for op, n, p, a, m in rows}
