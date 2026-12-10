"""Local reasoning harness (clean-room CoraHarness): schema-validated allowlisted calls, a usage-log loop detector,
a lesson distiller feeding review_staging only, and on-demand DeepSeek for audits and loop-breaking.
Contracts: CoraHarness (read-only facts, never writes Mule /api/rag/query, worker status before operations)."""
from __future__ import annotations

import json
import re
import urllib.request
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Sequence

from . import guide, studio, usage_log, worker_manager

READ_ONLY_OPS = studio.READ_ONLY
FORBIDDEN_URL = "/api/rag/query"
MAX_THINK_TOKENS = 900
_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+")
_PATHS = re.compile(r"(?i)\b[A-Z]:[\\/]+(?:Users[\\/]+[^\\/\s\"']+)?[^\s\"']*|/(?:home|Users)/[^\s\"']+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


class HarnessError(RuntimeError):
    pass


def scrub(text: str) -> str:
    """No secrets, emails or absolute user paths leave this process (logs, prompts, lessons)."""
    text = _SECRET.sub(r"\1=<redacted>", text)
    text = _EMAIL.sub("<email>", text)
    return _PATHS.sub("<path>", text)


def assert_url_allowed(url: str) -> None:
    if FORBIDDEN_URL in url:
        raise HarnessError("the harness never talks to the Mule /api/rag/query endpoint")


def post_json(url: str, body: Dict[str, Any], timeout: float = 300.0) -> Dict[str, Any]:
    assert_url_allowed(url)
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


# ---------------------------------------------------------------- schema-validated calls

def validate_call(call: Any, allow: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """{op, spec} from a local model: JSON repair is the caller's job (guide.extract_json); this enforces the
    allowlist and shape, so a small model can never reach an op it was not given."""
    allowed = set(allow if allow is not None else studio.OPS) - {"run_branch"}
    if not isinstance(call, dict) or set(call) - {"op", "spec"}:
        raise HarnessError("a call is exactly {op, spec}")
    if call.get("op") not in allowed:
        raise HarnessError(f"op {call.get('op')!r} is not allowlisted; allowed: {sorted(allowed)}")
    if not isinstance(call.get("spec", {}), dict):
        raise HarnessError("spec must be an object")
    check = guide.validate_drafts([{"op": call["op"], "spec": call.get("spec", {})}], None)
    if not check["valid"]:
        raise HarnessError("; ".join(check["errors"]))
    return {"op": call["op"], "spec": call.get("spec", {})}


# ---------------------------------------------------------------- loop detector

def detect_loops(rows: Sequence[Dict[str, Any]], threshold: int = 3, window: int = 30) -> List[Dict[str, Any]]:
    """Flags: (a) the same failing (tool, gate_code, error) at least `threshold` times in the window;
    (b) the same tool+project called `threshold`+ times in a row with no other call between."""
    rows = list(rows)[-window:]
    flags: List[Dict[str, Any]] = []
    fails = Counter((r.get("tool"), r.get("gate_code") or "ERR", (r.get("error_summary") or "")[:80])
                    for r in rows if not r.get("ok"))
    for (tool, code, err), n in fails.items():
        if n >= threshold:
            flags.append({"kind": "repeated_rejection", "tool": tool, "gate_code": code, "count": n, "sample": scrub(err)})
    run, prev = 0, None
    for r in rows:
        key = (r.get("tool"), r.get("project"), r.get("ok"))
        run = run + 1 if key == prev else 1
        prev = key
        if run == threshold and key[2]:
            flags.append({"kind": "repeat_call", "tool": key[0], "project": key[1], "count": run})
    return flags


# ---------------------------------------------------------------- DeepSeek

def strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def _chat(url: str, prompt: str, max_tokens: int = MAX_THINK_TOKENS) -> str:
    out = post_json(f"{url}/v1/chat/completions", {"messages": [{"role": "user", "content": scrub(prompt)}],
                                                   "temperature": 0.2, "max_tokens": max_tokens})
    return strip_think(out["choices"][0]["message"]["content"])


def ensure_deep(fn: Callable[[str], Any], run: Optional[Callable[..., Any]] = None) -> Any:
    """Run fn(url) against DeepSeek. The worker manager stops every other worker (:8081 eyes, :8082 Qwen) before
    starting it and stops DeepSeek in finally:, so VRAM returns to baseline."""
    runner = run or worker_manager.run_with_worker
    try:
        return runner("reasoning", fn)
    finally:
        worker_manager.release_all()


AUDIT = ("You audit failed Minecraft Bedrock spatial/kinematic/geometry checks. Units are px, +X east, +Y up, +Z south, "
         "FRONT faces -Z. Use ONLY these studio_build ops in your fix (no Blender or external tools): patch_rig "
         "(translate/update_part/add_part/remove_part/rename_part/mirror), relax_and_snap_rig, place_motion_points, compile_geo. "
         "Name the arithmetic or ordering cause from the numbers given, then list the minimal ops with concrete values."
         "\nFailure:\n{text}\nContext:\n{ctx}")
BREAK = ("An AI agent is stuck repeating tool calls. Flags: {flags}\nRecent calls: {recent}\n"
         "State the single root cause, then 3 concrete different actions. Do not repeat the failing call.")
ANOMALY = "Diagnose this telemetry/log anomaly: cause, evidence, fix.\n{text}"


def audit_failure(error_context: str, context: str = "", ask: Optional[Callable[[str], str]] = None) -> str:
    prompt = AUDIT.format(text=error_context[:2500], ctx=context[:1200])
    return ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt))


def break_loop(flags: Sequence[Dict[str, Any]], rows: Sequence[Dict[str, Any]],
               ask: Optional[Callable[[str], str]] = None) -> str:
    if not flags:
        raise HarnessError("no loop flagged; nothing to break")
    recent = [{"tool": r.get("tool"), "ok": r.get("ok"), "code": r.get("gate_code"), "err": scrub(r.get("error_summary") or "")[:80]}
              for r in list(rows)[-8:]]
    prompt = BREAK.format(flags=json.dumps(list(flags))[:1200], recent=json.dumps(recent)[:1200])
    return ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt))


def diagnose_anomaly(text: str, ask: Optional[Callable[[str], str]] = None) -> str:
    prompt = ANOMALY.format(text=text[:3000])
    return ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt))


# ---------------------------------------------------------------- lesson distiller (review_staging only)

def lesson_candidates(flags: Sequence[Dict[str, Any]], advice: str = "") -> List[Dict[str, Any]]:
    out = []
    for f in flags:
        if f["kind"] != "repeated_rejection":
            continue
        out.append({"domain": "review_staging", "title": f"loop:{f['tool']}:{f['gate_code']}",
                    "when_to_use": f"When {f['tool']} keeps failing with {f['gate_code']}.",
                    "do_not_use": f"Do not retry {f['tool']} unchanged ({f['count']} identical failures): {f['sample'][:100]}",
                    "payload": {"id": f"loop-{f['tool']}-{f['gate_code']}".lower(), "source": "usage_log",
                                "count": f["count"], "advice": scrub(advice)[:400], "status": "pending_review"}})
    return out


def stage_lessons(candidates: Sequence[Dict[str, Any]], rag2_url: str,
                  post: Optional[Callable[[str, Dict[str, Any]], Any]] = None) -> Dict[str, Any]:
    """POST to /api/rag2/stage only: lessons wait for human approval and never reach distilled_patterns directly."""
    send = post or (lambda url, body: post_json(url, body, timeout=10))
    staged, errors = [], []
    for c in candidates:
        try:
            send(f"{rag2_url}/api/rag2/stage", c)
            staged.append(c["title"])
        except Exception as e:  # noqa: BLE001 - reported, never raised into the caller's task
            errors.append(f"{c['title']}: {e}")
    return {"staged": staged, "errors": errors}
