"""Local reasoning harness (clean-room CoraHarness): schema-validated allowlisted calls, a usage-log loop detector,
a lesson distiller feeding review_staging only, and on-demand DeepSeek for audits and loop-breaking.
Contracts: CoraHarness (read-only facts, never writes Mule /api/rag/query, worker status before operations)."""
from __future__ import annotations

import json
import re
import urllib.request
from collections import Counter
import hashlib
import inspect
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .bus import Rejected
from . import contracts, fences, gates, guide, os_profile, pack, scrapyard, studio, textures, usage_log, worker_manager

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
    try:
        validate_call_args("studio_build", {"op": call["op"], "spec": call.get("spec", {}), "project": "validate_only"}, call["op"])
    except HarnessRejection as e:
        raise HarnessError(str(e)) from e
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


AUDIT = (
    "You audit failed Minecraft Bedrock spatial/kinematic/geometry checks. Units are px, +X east, +Y up, +Z south, "
    "FRONT faces -Z. Reply with ONLY JSON of the form "
    '{{"cause": "<the arithmetic or ordering cause, from the numbers given>", "fixes": [{{"op": "...", "spec": {{}}}}]}} '
    "using ONLY these ops: patch_rig (translate, update_part, add_part, remove_part, rename_part, mirror), "
    "relax_and_snap_rig, place_motion_points, compile_geo, audit_spatial. No Blender or external tools.\n"
    "All distances, gaps, overlaps, bounding boxes and counts below were computed exactly by code: quote them, never recompute "
    "or estimate coordinates yourself.\nPrecomputed facts:\n{facts}\nFailure:\n{text}\nContext:\n{ctx}")
BREAK = (
    "An AI agent is stuck repeating tool calls. Flags: {flags}\nRecent calls: {recent}\n"
    "Exact failure counts (computed by code, do not recount): {facts}\n"
    'Reply with ONLY JSON of the form {{"root_cause": "<one sentence>", "actions": ["<3 concrete different actions>"]}}. '
    "Do not repeat the failing call.")
ANOMALY = "Diagnose this telemetry/log anomaly: cause, evidence, fix.\n{text}"
AUDIT_OPS = ["patch_rig", "relax_and_snap_rig", "place_motion_points", "compile_geo", "audit_spatial"]


def _unknown_refs(call: Dict[str, Any], known: Dict[str, Sequence[str]]) -> Optional[str]:
    """A fix may only touch rigs and parts that exist (facts computed by code); a hallucinated id is rejected."""
    spec = call.get("spec", {})
    rig = spec.get("rig")
    if rig is not None and rig not in known:
        return f"unknown rig {rig!r}; known: {sorted(known)}"
    parts = set(known.get(rig, ()))
    for o in spec.get("ops", []) if isinstance(spec.get("ops"), list) else []:
        if not isinstance(o, dict):
            continue
        for pid in ([o["id"]] if isinstance(o.get("id"), str) and o.get("op") != "add_part" else []) + [i for i in o.get("ids", []) if isinstance(i, str)]:
            if pid not in parts:
                return f"unknown part {pid!r} in rig {rig!r}; known: {sorted(parts)[:12]}"
    return None


def _parse_plan(text: str, kind: str, known: Optional[Dict[str, Sequence[str]]] = None) -> Dict[str, Any]:
    """Parse a constrained local reply; unusable parts are reported in `invalid`, never trusted."""
    first, second = ("cause", "fixes") if kind == "audit" else ("root_cause", "actions")
    try:
        doc = guide.extract_json(text)
        if not isinstance(doc, dict):
            raise ValueError("not an object")
    except (ValueError, json.JSONDecodeError):
        return {first: text[:600], second: [], "invalid": ["unparseable reply"]}
    if kind == "loop":
        acts = doc.get("actions", [])
        return {"root_cause": str(doc.get("root_cause", ""))[:600],
                "actions": [str(a)[:300] for a in (acts if isinstance(acts, list) else [])][:5], "invalid": []}
    fixes, invalid = [], []
    raw = doc.get("fixes", [])
    for n, f in enumerate(raw if isinstance(raw, list) else []):
        try:
            call = validate_call(f, allow=AUDIT_OPS)
            bad = _unknown_refs(call, known) if known else None
            if bad:
                raise HarnessError(bad)
            fixes.append(call)
        except HarnessError as e:
            invalid.append(f"fix {n}: {e}")
    return {"cause": str(doc.get("cause", ""))[:600], "fixes": fixes, "invalid": invalid}


def audit_failure(error_context: str, context: str = "", ask: Optional[Callable[[str], str]] = None,
                  facts: str = "{}", known: Optional[Dict[str, Sequence[str]]] = None) -> Dict[str, Any]:
    prompt = AUDIT.format(text=error_context[:2500], ctx=context[:1200], facts=facts[:3500])
    return _parse_plan(ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt)), "audit", known)


def break_loop(flags: Sequence[Dict[str, Any]], rows: Sequence[Dict[str, Any]],
               ask: Optional[Callable[[str], str]] = None, facts: str = "{}") -> Dict[str, Any]:
    if not flags:
        raise HarnessError("no loop flagged; nothing to break")
    recent = [{"tool": r.get("tool"), "ok": r.get("ok"), "code": r.get("gate_code"), "err": scrub(r.get("error_summary") or "")[:80]}
              for r in list(rows)[-8:]]
    prompt = BREAK.format(flags=json.dumps(list(flags))[:1200], recent=json.dumps(recent)[:1200], facts=facts[:1500])
    return _parse_plan(ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt)), "loop")


DIAGNOSE_TELEMETRY = (
    "You diagnose live Minecraft Bedrock script performance. Every number below was computed exactly by code from the in-game "
    "telemetry: quote them as evidence, never recompute them. Reply with ONLY JSON "
    '{{"bottleneck": "...", "evidence": ["<quoted numbers>"], "severity": "ok|watch|critical", '
    '"causes": ["entity_count|ai_thrash|tick_spike|player_friction|budget_too_high|unknown"]}}.\nStatistics:\n{stats}')
OPTIMIZE_TELEMETRY = (
    "/no_think\nYou draft targeted optimizations for a Bedrock add-on script/config from a verified diagnosis. Use only the numbers "
    'given. Reply with ONLY JSON {{"summary": "...", "changes": [{{"target": "script|config|entity_behavior", "change": "...", '
    '"expected_gain": "..."}}]}}. Prefer: lower per-tick op share, LOD tiers with hysteresis, dampening AI state flips, '
    "throttling far entities.\nDiagnosis:\n{diag}\nStatistics:\n{stats}\nBudget/LOD advice (exact, from code):\n{lod}")
SEVERITIES = ("ok", "watch", "critical")


def _json_doc(text: str) -> Optional[Dict[str, Any]]:
    try:
        doc = guide.extract_json(text)
        return doc if isinstance(doc, dict) else None
    except (ValueError, json.JSONDecodeError):
        return None


def diagnose_telemetry(summary: Dict[str, Any], ask: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    prompt = DIAGNOSE_TELEMETRY.format(stats=json.dumps(summary, separators=(",", ":"))[:3500])
    text = ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt))
    doc = _json_doc(text)
    if doc is None:
        return {"bottleneck": text[:300], "evidence": [], "severity": "watch", "causes": ["unknown"], "invalid": ["unparseable reply"]}
    ev, cs = doc.get("evidence", []), doc.get("causes", [])
    sev = doc.get("severity")
    return {"bottleneck": str(doc.get("bottleneck", ""))[:300], "evidence": [str(e)[:200] for e in (ev if isinstance(ev, list) else [])][:6],
            "severity": sev if sev in SEVERITIES else "watch", "causes": [str(c)[:40] for c in (cs if isinstance(cs, list) else [])][:4],
            "invalid": [] if sev in SEVERITIES else ["severity not recognised; defaulted to watch"]}


def draft_optimizations(summary: Dict[str, Any], diagnosis: Dict[str, Any], lod: Dict[str, Any],
                        ask: Callable[[str], str]) -> Dict[str, Any]:
    prompt = OPTIMIZE_TELEMETRY.format(diag=json.dumps({k: diagnosis[k] for k in ("bottleneck", "evidence", "severity", "causes")})[:1500],
                                       stats=json.dumps(summary, separators=(",", ":"))[:2500], lod=json.dumps(lod)[:800])
    doc = _json_doc(ask(prompt))
    if doc is None:
        return {"summary": "", "changes": [], "invalid": ["unparseable reply"]}
    changes, invalid = [], []
    for n, c in enumerate(doc.get("changes", []) if isinstance(doc.get("changes"), list) else []):
        if isinstance(c, dict) and c.get("target") in ("script", "config", "entity_behavior") and isinstance(c.get("change"), str) and c["change"].strip():
            changes.append({"target": c["target"], "change": c["change"][:300], "expected_gain": str(c.get("expected_gain", ""))[:120]})
        else:
            invalid.append(f"change {n}: malformed")
    return {"summary": str(doc.get("summary", ""))[:300], "changes": changes, "invalid": invalid}


def diagnose_anomaly(text: str, ask: Optional[Callable[[str], str]] = None) -> str:
    prompt = ANOMALY.format(text=text[:3000])
    return ask(prompt) if ask else ensure_deep(lambda url: _chat(url, prompt))


# ---------------------------------------------------------------- lesson distiller (review_staging only)

def lesson_candidates(flags: Sequence[Dict[str, Any]], advice: str = "") -> List[Dict[str, Any]]:
    out = []
    for f in flags:
        if f["kind"] != "repeated_rejection":
            continue
        out.append({"id": f"usage-loop-{f['tool']}-{f['gate_code']}".lower(), "domain": "review_staging",
                    "title": f"loop:{f['tool']}:{f['gate_code']}",
                    "when_to_use": f"When {f['tool']} keeps failing with {f['gate_code']}.",
                    "do_not_use": f"Do not retry {f['tool']} unchanged ({f['count']} identical failures): {f['sample'][:100]}",
                    "payload": {"id": f"loop-{f['tool']}-{f['gate_code']}".lower(), "source": "usage_log",
                                "count": f["count"], "advice": scrub(advice)[:400], "status": "pending_review"}})
    return out


def stage_lessons(candidates: Sequence[Dict[str, Any]], rag2_url: str,
                  post: Optional[Callable[[str, Dict[str, Any]], Any]] = None) -> Dict[str, Any]:
    """POST to /api/rag2/write with domain review_staging only: lessons wait for human approval and never reach distilled_patterns."""
    send = post or (lambda url, body: post_json(url, body, timeout=10))
    staged, errors = [], []
    for c in candidates:
        try:
            if c.get("domain") != "review_staging":
                raise HarnessError("lessons may only be written to review_staging")
            send(f"{rag2_url}/api/rag2/write", c)
            staged.append(c["title"])
        except Exception as e:  # noqa: BLE001 - reported, never raised into the caller's task
            errors.append(f"{c['title']}: {e}")
    return {"staged": staged, "errors": errors}


# ================================================================= ToolHarness: one gate for every tool and op

CODES = {"H_PARAM": "parameter type, bound, enum or required field", "H_VECTOR": "a [x, y, z] vector is malformed",
         "H_PATH": "path is not ASCII, project-relative and traversal-free", "H_GATE": "a prerequisite stage has not passed",
         "H_OP": "unknown studio_build op"}
VEC_HINT = "a vector must be exactly [x, y, z] of finite numbers within +-4096"
PATH_KEY = "x-path"


class HarnessRejection(ValueError):
    """Raised before any handler runs. `code` is one of CODES; nothing was changed."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail
        self.stage = code      # same attribute bus.Rejected exposes, so telemetry treats both alike


class GateRejection(HarnessRejection, gates.GateNotPassed):
    """H_GATE: still a GateNotPassed for callers that already catch it."""


class PathRejection(HarnessRejection, Rejected):
    """H_PATH: still a bus Rejected (stage H_PATH) for callers that already catch it."""


def args_hash(tool: str, op: Optional[str], args: Dict[str, Any]) -> str:
    """Stable 12-hex hash of the normalised call (sorted keys, no volatile fields), for loop detection."""
    norm = json.dumps({"tool": tool, "op": op, "args": args}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(norm.encode()).hexdigest()[:12]


def _walk_paths(schema: Dict[str, Any], value: Any, found: List[str]) -> None:
    if not isinstance(schema, dict):
        return
    if schema.get(PATH_KEY) and isinstance(value, str):
        found.append(value)
    if isinstance(value, dict):
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties")
        for k, v in value.items():
            sub = props.get(k) or (extra if isinstance(extra, dict) else None)
            if sub:
                _walk_paths(sub, v, found)
    elif isinstance(value, list):
        item = schema.get("items")
        if isinstance(item, dict):
            for v in value:
                _walk_paths(item, v, found)


def _has_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(_has_key(v, key) for v in value.values())
    if isinstance(value, list):
        return any(_has_key(v, key) for v in value)
    return False


def _classify(err: Any, args: Any) -> HarnessRejection:
    path = list(err.absolute_path)
    where = "/".join(str(p) for p in path) or "<root>"
    node: Any = args
    try:
        for p in path[:-1]:
            node = node[p]
    except (KeyError, IndexError, TypeError):
        node = None
    is_vec_item = bool(path) and isinstance(path[-1], int) and isinstance(node, list) and len(node) == 3
    if err.validator in ("minItems", "maxItems") and err.validator_value == 3 or is_vec_item and err.validator in (
            "type", "minimum", "maximum", "exclusiveMinimum"):
        return HarnessRejection("H_VECTOR", f"{where}: {err.message}; {VEC_HINT}")
    if err.validator == "type" and isinstance(err.validator_value, str) and err.validator_value == "array" and isinstance(
            err.schema, dict) and err.schema.get("minItems") == err.schema.get("maxItems") == 3:
        return HarnessRejection("H_VECTOR", f"{where}: {err.message}; {VEC_HINT}")
    return HarnessRejection("H_PARAM", f"{where}: {err.message}"[:400])


def validate_call_args(tool: str, args: Dict[str, Any], op: Optional[str] = None) -> None:
    """Deterministic pre-gate: unknown op/tool, ASCII project-relative paths, raw-cube refusal, then JSON Schema."""
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import best_match
    if tool not in contracts.TOOLS:
        raise HarnessRejection("H_PARAM", f"unknown tool {tool!r}")
    schemas: List[Tuple[Dict[str, Any], Any, str]] = [(contracts.TOOLS[tool].inputs, args, tool)]
    if tool == "studio_build":
        if op not in contracts.OPS:
            raise HarnessRejection("H_OP", f"unknown op {op!r}; use one of {sorted(contracts.OPS)}")
        spec = args.get("spec")
        if not isinstance(spec, dict):
            raise HarnessRejection("H_PARAM", "spec must be an object")
        schemas.append((contracts.OPS[op].inputs, spec, f"{tool}.{op}"))
        if _has_key(spec, "cubes"):
            raise HarnessRejection("H_PARAM", "raw cubes are refused; describe parametric parts")
        if op == "run_branch":
            for n, st in enumerate(spec.get("steps", []) if isinstance(spec.get("steps"), list) else []):
                if not isinstance(st, dict) or st.get("op") not in contracts.OPS or st.get("op") == "run_branch":
                    raise HarnessRejection("H_OP", f"steps[{n}].op must be a studio op other than run_branch")
                try:
                    validate_call_args("studio_build", {"op": st["op"], "spec": st.get("spec"), "project": args.get("project", "x")}, st["op"])
                except HarnessRejection as e:
                    raise HarnessRejection(e.code, f"steps[{n}] ({st['op']}): {e.detail}") from e
    for schema, value, label in schemas:
        paths: List[str] = []
        _walk_paths(schema, value, paths)
        for rel in paths:
            try:
                if rel.startswith(("/", "\\")) or ":" in rel or "\\" in rel:
                    raise ValueError("absolute or drive-qualified path")
                fences.safe_rel(rel)
            except Exception as e:  # noqa: BLE001 - any lexical failure is a path rejection
                raise PathRejection("H_PATH", f"{rel!r}: {e}") from e
        errs = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: [str(p) for p in e.absolute_path])
        if errs:
            raise _classify(best_match(errs) or errs[0], value)


def project_fp(root: Path, model: Dict[str, Any]) -> str:
    fp = gates.fingerprint(model)
    tfp = textures.texture_fingerprint(root)
    return f"{fp}-{tfp}" if tfp else fp


def stage_gate(tool: str, args: Dict[str, Any]) -> None:
    """Prerequisite order: render_rig_views -> visual_gate_check -> export_model -> package_pack (fail closed)."""
    if tool not in ("visual_gate_check", "export_model", "package_pack"):
        return
    root = Path(os_profile.detect().projects_root) / args["project"]
    if not root.is_dir():
        return                                   # the tool reports the missing project itself
    led = gates.Ledger(root)
    try:
        if tool in ("visual_gate_check", "export_model"):
            f = root / args["model_file"]
            if f.is_file():
                led.require("render_rig_views", project_fp(root, json.loads(f.read_text(encoding="utf-8"))))
        else:
            models = pack.exported_models(root)
            tfp = textures.texture_fingerprint(root)
            for _, fp in models.items():
                led.require("visual_gate_check", f"{fp}-{tfp}" if tfp else fp, "visual")
    except gates.GateNotPassed as e:
        raise GateRejection("H_GATE", str(e)) from e


def failure_code(e: BaseException) -> str:
    if isinstance(e, HarnessRejection):
        return e.code
    stage = getattr(e, "stage", None)          # bus.Rejected carries its gate (MULE, GI_1..GI_3, TOCTOU)
    if stage:
        return str(stage)
    if isinstance(e, gates.GateNotPassed):
        return "H_GATE"
    if isinstance(e, fences.FenceViolation):
        return "FENCE"
    return "HANDLER"


def loop_warning(tool: str, op: Optional[str], code: str, rows: Sequence[Dict[str, Any]], threshold: int = 2) -> str:
    """Non-empty when the same (tool, op, code) failure has now happened `threshold`+ times in the last 6 calls."""
    sig = [(str(r.get("tool", "")).split(".")[0], r.get("op"), r.get("gate_code")) for r in list(rows)[-6:] if not r.get("ok")]
    if sig.count((tool, op, code)) < threshold:
        return ""
    label = f"{tool}.{op}" if op else tool
    return (f"LOOP WARNING: {label} has failed with {code} {sig.count((tool, op, code))}x; stop retrying unchanged. "
            "Call forge_guide(mode='loop_break') for a DeepSeek analysis, or forge_guide(mode='audit', error_context=<this error>).")


class ToolHarness:
    """The one door every MCP tool and every studio_build op goes through: validate -> stage gate -> run -> telemetry."""

    def __init__(self, vram_probe: Optional[Callable[[], Optional[int]]] = None):
        self.vram_probe = vram_probe or worker_manager.vram_used_mb

    def call(self, tool: str, args: Dict[str, Any], fn: Callable[[], Any]) -> Any:
        op = args.get("op") if tool == "studio_build" else None
        proj = args.get("project") or args.get("name") or args.get("repo_path") or ""
        budget = (contracts.OPS[op] if op in contracts.OPS else contracts.TOOLS.get(tool))
        probe = bool(budget and budget.vram_budget["peak_mb"] > 0)
        before = self.vram_probe() if probe else None
        t0 = time.monotonic()
        token = usage_log.HARNESS_ACTIVE.set(True)
        label = f"{tool}.{op}" if op else tool
        tok_args = scrapyard.SCRAPYARD_ARGS.set(args)
        tok_tool = scrapyard.SCRAPYARD_TOOL.set(label)
        tok_logged = scrapyard.SCRAPYARD_LOGGED.set(False)
        try:
            validate_call_args(tool, args, op)
            stage_gate(tool, args)
            result = fn()
        except BaseException as e:
            code = failure_code(e)
            self._record(tool, op, proj, args, False, t0, code, str(e), before, probe)
            if not scrapyard.SCRAPYARD_LOGGED.get():
                scrapyard.append_trajectory(
                    label, args, "TRAP", repo_path=str(proj), error_code=code, error_detail=str(e),
                )
            warn = loop_warning(tool, op, code, usage_log.read_recent(12))
            if warn and e.args:
                e.args = (f"{e.args[0]}\n{warn}",) + tuple(e.args[1:])
            raise
        finally:
            usage_log.HARNESS_ACTIVE.reset(token)
            scrapyard.SCRAPYARD_ARGS.reset(tok_args)
            scrapyard.SCRAPYARD_TOOL.reset(tok_tool)
            scrapyard.SCRAPYARD_LOGGED.reset(tok_logged)
        self._record(tool, op, proj, args, True, t0, "", "", before, probe)
        if not scrapyard.SCRAPYARD_LOGGED.get():
            scrapyard.append_trajectory(label, args, "PASS", repo_path=str(proj), error_code=None)
        return result

    def _record(self, tool: str, op: Optional[str], proj: str, args: Dict[str, Any], ok: bool, t0: float, code: str,
                detail: str, before: Optional[int], probe: bool) -> None:
        after = self.vram_probe() if probe else None
        extra = {"op": op, "args_hash": args_hash(tool, op, args), "harness": True,
                 "vram_delta_mb": (after - before) if (before is not None and after is not None) else None}
        usage_log.append_event(f"{tool}.{op}" if op else tool, ok, (time.monotonic() - t0) * 1000, str(proj)[:64], code, detail, extra)


HARNESS = ToolHarness()


def harnessed(tool: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator for MCP tool functions: binds the call's arguments (defaults applied) and routes it through HARNESS."""
    import functools

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*a: Any, **k: Any) -> Any:
            try:
                bound = sig.bind(*a, **k)
            except TypeError as e:
                raise HarnessRejection("H_PARAM", str(e)) from e
            bound.apply_defaults()
            return HARNESS.call(tool, dict(bound.arguments), lambda: fn(*bound.args, **bound.kwargs))
        return wrapper
    return deco


# ---------------------------------------------------------------- post-session distillation

def distill_traps(rows: Optional[Sequence[Dict[str, Any]]] = None, rag2_url: Optional[str] = None, min_repeats: int = 2,
                  post: Optional[Callable[[str, Dict[str, Any]], Any]] = None) -> Dict[str, Any]:
    """Summarise recurring harness failures (same tool/op/code) into review_staging cards that cite the contract."""
    rows = list(rows if rows is not None else usage_log.read_recent(500))
    groups: Dict[Tuple[Any, Any, Any], List[Dict[str, Any]]] = {}
    for r in rows:
        if not r.get("ok") and r.get("harness"):
            groups.setdefault((r.get("tool", "").split(".")[0], r.get("op"), r.get("gate_code")), []).append(r)
    cands = []
    for (tool, op, code), rs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if len(rs) < min_repeats:
            continue
        name = op or tool
        cid = f"harness-{tool}-{op or 'tool'}-{code}".lower()
        cands.append({
            "id": cid, "domain": "review_staging", "title": f"harness trap: {tool}{'.' + op if op else ''} -> {code}",
            "when_to_use": f"When {tool}{' op ' + op if op else ''} is rejected with {code} ({CODES.get(code, 'handler or gate failure')}).",
            "do_not_use": f"Do not retry unchanged ({len(rs)}x): {scrub(rs[-1].get('error_summary') or '')[:160]}",
            "payload": {"id": cid, "source": "usage_log", "kind": "harness_trap", "count": len(rs), "code": code,
                        "contract": f"mcp_tool_contracts:forge2-{'op' if op else 'tool'}-{name}",
                        "args_hashes": sorted({r.get("args_hash") for r in rs if r.get("args_hash")})[:5], "status": "pending_review"}})
    url = rag2_url or os_profile.detect().rag2_url
    return {"candidates": cands, **stage_lessons(cands, url, post)}
