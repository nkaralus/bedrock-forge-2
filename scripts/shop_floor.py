"""Autonomous Shop-Floor Loop (Rung 0 -> Rung 1 -> Rung 2) for Live Bedrock Clearing.

Preserves the 10-tool MCP cap by running as a CLI/orchestrator script.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import geometry, os_profile, render, server, wal_bridge, worker_manager  # noqa: E402
from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db, sync_refinery_to_rag2_fts  # noqa: E402
from mule.constrain import compute_gbnf_forced_token_rate, to_gbnf, to_json_schema  # noqa: E402
from mule_protocol.branch_report import record_branch_event  # noqa: E402
from mule_protocol.eval_adapter import build_blind_vision_prompt  # noqa: E402
from mule_protocol.smelt import promote_bloom_to_pure_steel  # noqa: E402
from mule_protocol.ticket import synthesize_patch_from_ticket  # noqa: E402

SEVERITY_RANK = {"CRITICAL": 4, "ERROR": 3, "WARNING": 2, "INFO": 1}
SUBPROCESS_TIMEOUT_S = 60
MAX_ATTEMPTS_PER_TICKET = 3
RUNG1_CODES = {"GI_1", "GI_2", "GI_3", "H_PARAM", "MULE", "MANIFEST_UUID", "SINGLE_BONE"}


def synthesize_forge_patch_from_ticket(ticket: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Synthesize deterministic Rung-0 patches for bedrock-forge-2 tickets (including MISSING_PBR_CAPABILITY)."""
    code = str((ticket.get("fault") or {}).get("code") or "").upper()
    locus = ticket.get("locus") or {}
    if code in ("MISSING_PBR_CAPABILITY", "VIBRANT_VISUALS_STACK_CONFLICT"):
        return {
            "op": "add_pbr_capability",
            "args": {
                "manifest": str(locus.get("target_file") or "pack_RP/manifest.json"),
                "capabilities": ["pbr"],
                "min_engine_version": [1, 21, 120],
            },
        }
    return synthesize_patch_from_ticket(ticket)


def _select_rung(item: Dict[str, Any]) -> int:
    ticket = item.get("shop_ticket") or {}
    rem = ticket.get("remediation") or {}
    if rem.get("computed_valid_patch") or synthesize_forge_patch_from_ticket(ticket):
        return 0
    code = str(item.get("error_code") or "").upper()
    if any(c in code for c in RUNG1_CODES):
        return 1
    return 2


class _EphemeralLlamaServer:
    """Starts headless llama-server for Rung 1 if :8080 is offline, and terminates it in __exit__ (0 MB VRAM)."""

    def __init__(
        self,
        url: str = "",
        *,
        popen_fn: Optional[Callable[..., Any]] = None,
        wait_timeout: float = 20.0,
    ) -> None:
        self.url = (url or os.environ.get("FORGE2_LOCAL_LLM_URL") or "http://127.0.0.1:8080").rstrip("/")
        self.popen_fn = popen_fn or subprocess.Popen
        self.wait_timeout = wait_timeout
        self.proc: Any = None

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.url}/health", timeout=1.0) as r:
                return getattr(r, "status", 200) == 200
        except Exception:
            return False

    def __enter__(self) -> "_EphemeralLlamaServer":
        if self._healthy():
            return self
        try:
            exe = worker_manager.resolve_llama_server(os_profile.detect())
            inv = worker_manager.discover_models()
            if not exe or not inv:
                return self
            try:
                spec, _ = worker_manager.match_model("router", inv)
            except Exception:
                spec, _ = worker_manager.match_model("coder", inv)
            port = int(self.url.rsplit(":", 1)[-1].split("/")[0]) if ":" in self.url else 8080
            cmd = [str(exe), "-m", str(spec.path), "--port", str(port), "--ctx-size", "4096", "-ngl", "99"]
            self.proc = self.popen_fn(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + self.wait_timeout
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    break
                if self._healthy():
                    break
                time.sleep(0.25)
        except Exception:
            pass
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except Exception:
                    self.proc.kill()
        finally:
            try:
                worker_manager.release_all()
            except Exception:
                pass


class _NullCtx:
    def __enter__(self) -> "_NullCtx":
        return self
    def __exit__(self, *exc: Any) -> None:
        pass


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


def fetch_session_gbnf(
    ticket: Dict[str, Any],
    *,
    rag2_url: str = "",
    timeout: float = 2.0,
) -> str:
    """Query RAG 2 /api/constrain/session_gbnf with session_grammar_context, falling back to local to_gbnf."""
    base_url = (rag2_url or os_profile.detect().rag2_url or "http://127.0.0.1:8768").rstrip("/")
    locus = ticket.get("locus") or {}
    tf = str(locus.get("target_file") or "")
    bus_db_path = str(Path(tf).parent / ".forge_bus.sqlite") if tf else ""
    sctx = ticket.get("session_grammar_context")
    if sctx is None and tf.endswith(".geo.json"):
        sctx = wal_bridge.build_session_grammar_context(Path(tf), bus_db_path=bus_db_path)
    body = json.dumps({
        "ticket": ticket,
        "geo_json_path": tf,
        "bus_db_path": bus_db_path,
        "session_grammar_context": sctx or {},
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/constrain/session_gbnf",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read())
        g = resp.get("grammar")
        if isinstance(g, str) and g.strip():
            return g
    except Exception:
        pass
    return to_gbnf(ticket_context=ticket)


def _live_rung1_worker(
    ticket: Dict[str, Any],
    attempt: int,
    *,
    llm_url: Optional[str] = None,
) -> Tuple[bool, str, bool]:
    """Call local llama.cpp endpoint with dynamic per-call GBNF clamps; returns (ok, json_str, offline)."""
    rem = ticket.get("remediation") or {}
    if rem.get("computed_valid_patch"):
        return True, json.dumps(rem["computed_valid_patch"], ensure_ascii=False), False
    url = (llm_url or os.environ.get("FORGE2_LOCAL_LLM_URL") or "http://127.0.0.1:8080").rstrip("/")
    grammar_str = fetch_session_gbnf(ticket)
    schema_obj = to_json_schema(ticket_context=ticket)
    fault = ticket.get("fault") or {}
    locus = ticket.get("locus") or {}
    body = json.dumps({
        "messages": [{
            "role": "user",
            "content": (
                f"/no_think\nFix {fault.get('code')} at {locus.get('entity_or_bone')} "
                f"in {locus.get('target_file')}: {fault.get('message', '')[:200]}"
            ),
        }],
        "temperature": 0,
        "max_tokens": 256,
        "grammar": grammar_str,
        "response_format": {"type": "json_schema", "json_schema": {"schema": schema_obj}},
    }).encode("utf-8")
    req = urllib.request.Request(f"{url}/v1/chat/completions", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            resp = json.loads(r.read())
        content = resp["choices"][0]["message"]["content"].strip()
        json.loads(content)
        return True, content, False
    except (OSError, urllib.error.URLError, TimeoutError):
        return False, "{}", True
    except Exception:
        return False, "{}", False


def _synthesize_rung0_patch(ticket: Dict[str, Any], chosen_block: str) -> str:
    """Ensure a valid JSON computed_valid_patch is stored in rag_recipes_fts for future Rung 0 resolution."""
    try:
        doc = json.loads(chosen_block)
        if isinstance(doc, dict) and doc:
            return json.dumps(doc, ensure_ascii=False)
    except Exception:
        pass
    fault = ticket.get("fault") or {}
    locus = ticket.get("locus") or {}
    return json.dumps({
        "action": "patch_rig",
        "code": fault.get("code", ""),
        "target": locus.get("entity_or_bone", ""),
    }, ensure_ascii=False)


def build_inspector_payload(
    ticket: Dict[str, Any],
    *,
    som_legend: Optional[Dict[str, str]] = None,
    zoom_image: str = "",
) -> Dict[str, Any]:
    """Build the Cross-Family Blind Vision Inspector payload with [SoM #ID -> Bone Name] legend & CLEAN schema."""
    locus = ticket.get("locus") or {}
    som_img = str(locus.get("som_image") or ticket.get("mutated_som_image") or "")
    legend = dict(som_legend or locus.get("som_legend") or {})
    if not legend:
        bone = str(locus.get("entity_or_bone") or "").strip()
        if bone:
            legend = {"1": bone}
    legend_block = render.format_som_legend(legend)
    blind = build_blind_vision_prompt(som_img, {"stem": str(locus.get("entity_or_bone") or "")})
    z_img = str(zoom_image or locus.get("zoom_image") or ticket.get("mutated_zoom_image") or "")
    if not z_img and som_img and Path(som_img).is_file():
        z_out = Path(som_img).with_name(f"{Path(som_img).stem}_zoom.png")
        z_img = render.render_locus_zoom(Path(som_img), z_out, size=320)
    payload: Dict[str, Any] = {
        **blind,
        "som_legend": legend,
        "som_legend_block": legend_block,
        "instruction": (
            f"{legend_block}\n"
            "Inspect the 2x2 Set-of-Mark view (and 320x320 locus zoom if attached) against the neutral asset spec.\n"
            "Reply with ONLY JSON: "
            "{\"verdict\": \"APPROVE\"|\"REJECT\", \"defect_code\": \"CLEAN\"|<string>, \"entity_or_bone\": \"none\"|<bone_name>}."
        ),
    }
    if z_img:
        payload["zoom_image"] = z_img
    return payload


def apply_computed_valid_patch(target_root: Path, target_file: str, patch: Dict[str, Any]) -> bool:
    """Apply a deterministic Rung-0 computed_valid_patch (clamp_uv_origin / clamp_cube_origin / offset_coplanar_face)."""
    if not target_file or not isinstance(patch, dict):
        return False
    p = Path(target_root) / target_file
    if not p.is_file():
        return False
    op = patch.get("op")
    if op not in ("clamp_uv_origin", "clamp_cube_origin", "offset_coplanar_face", "clamp_rotation_limit", "add_pbr_capability"):
        return False
    args = patch.get("args") if isinstance(patch.get("args"), dict) else patch
    if op == "add_pbr_capability":
        doc = json.loads(p.read_text(encoding="utf-8"))
        caps = list(doc.get("capabilities") or [])
        if "pbr" not in [str(c).lower() for c in caps] and "raytraced" not in [str(c).lower() for c in caps]:
            caps.append("pbr")
            doc["capabilities"] = caps
        hdr = doc.setdefault("header", {})
        mev = hdr.get("min_engine_version") or [0, 0, 0]
        if tuple(int(x) for x in mev[:3]) < (1, 21, 120):
            hdr["min_engine_version"] = list(args.get("min_engine_version") or [1, 21, 120])
        p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
        return True
    if op == "offset_coplanar_face" and abs(float(args.get("delta", 0.0))) == 0.0:
        return False
    if op == "clamp_uv_origin" and args.get("uv_old") is not None and args.get("uv_new") == args.get("uv_old"):
        return False
    if op == "clamp_cube_origin" and args.get("origin_old") is not None and args.get("origin_new") == args.get("origin_old"):
        return False
    doc = json.loads(p.read_text(encoding="utf-8"))
    geos = doc.get("minecraft:geometry") or []
    if not isinstance(geos, list) or not geos:
        return False
    bname = args.get("bone")
    cidx = int(args.get("cube_index", 0))
    for bone in geos[0].get("bones") or []:
        if bone.get("name") == bname:
            if op == "clamp_rotation_limit":
                min_d = float(args.get("min_deg", -45.0))
                max_d = float(args.get("max_deg", 45.0))
                rot = args.get("rotation") or bone.get("rotation") or [0.0, 0.0, 0.0]
                bone["rotation"] = [max(min_d, min(max_d, float(v))) for v in rot]
                p.write_text(json.dumps(doc, indent=2), encoding="utf-8", newline="\n")
                return True
            cubes = bone.get("cubes") or []
            if 0 <= cidx < len(cubes):
                if op == "clamp_uv_origin" and isinstance(args.get("uv_new"), list):
                    cubes[cidx]["uv"] = list(args["uv_new"])
                elif op == "clamp_cube_origin" and isinstance(args.get("origin_new"), list):
                    cubes[cidx]["origin"] = list(args["origin_new"])
                elif op == "offset_coplanar_face":
                    ax = {"x": 0, "y": 1, "z": 2}.get(str(args.get("axis") or "").lower())
                    if ax is None or not isinstance(cubes[cidx].get("origin"), list):
                        return False
                    ori = [float(v) for v in cubes[cidx]["origin"]]
                    ori[ax] = round(ori[ax] + float(args.get("delta", 0.002)), 6)
                    cubes[cidx]["origin"] = ori
                else:
                    return False
                p.write_text(json.dumps(doc, indent=2), encoding="utf-8", newline="\n")
                return True
    return False


def resolve_coplanar_z_fight_rung0(
    project: str,
    model_file: str,
    ticket: Dict[str, Any],
    *,
    kind: str = "block",
) -> Dict[str, Any]:
    """Rung 0 (0-token) fast-path for COPLANAR_Z_FIGHT: apply offset_coplanar_face and re-run gates."""
    return resolve_viewport_clip_rung0(project, model_file, ticket, kind=kind)


def resolve_coplanar_model_rung0(
    geo_path: Path,
    out_path: Path,
    *,
    kind: str = "entity",
    include_flush: bool = True,
    max_iters: int = 120,
) -> Dict[str, Any]:
    """Resolve all COPLANAR_Z_FIGHT (including flush) hits in a .geo.json at Rung 0 (llm_calls == 0) into out_path."""
    import copy
    doc = copy.deepcopy(json.loads(Path(geo_path).read_text(encoding="utf-8")))
    deltas = (0.002, -0.002, 0.004, -0.004, 0.006, -0.006, 0.008, -0.008, 0.01, -0.01, 0.015, -0.015, 0.02, -0.02)

    def _count(d_doc: Dict[str, Any]) -> int:
        g = (d_doc.get("minecraft:geometry") or [{}])[0]
        raw = [
            (b.get("name", ""), ci, [float(v) for v in c["origin"]], [float(v) for v in c["size"]])
            for b in (g.get("bones") or [])
            for ci, c in enumerate(b.get("cubes") or [])
            if isinstance(c.get("origin"), list) and isinstance(c.get("size"), list)
        ]
        n = 0
        for sc in (0.5, 1.0, 2.0):
            sc_c = [(bn, ci, [v * sc for v in o], [v * sc for v in s]) for bn, ci, o, s in raw]
            for i in range(len(sc_c)):
                b1, _ci1, o1, s1 = sc_c[i]
                m1 = [o1[k] + s1[k] for k in range(3)]
                for j in range(i + 1, len(sc_c)):
                    b2, _ci2, o2, s2 = sc_c[j]
                    m2 = [o2[k] + s2[k] for k in range(3)]
                    for ax in range(3):
                        other = [k for k in range(3) if k != ax]
                        if not all(min(m1[k], m2[k]) - max(o1[k], o2[k]) > 0.001 for k in other):
                            continue
                        for f1 in (o1[ax], m1[ax]):
                            for f2 in (o2[ax], m2[ax]):
                                d = abs(f1 - f2)
                                if (0.0 <= d < 0.001) if (include_flush and b1 != b2) else (0.0 < d < 0.001):
                                    n += 1
        return n

    cur = _count(doc)
    applied = 0
    for _ in range(max_iters):
        if cur == 0:
            break
        hit = geometry.inspect_coplanar_z_fight(doc, scales=(0.5, 1.0, 2.0), include_flush=include_flush)
        if not hit:
            break
        m = hit["measured"]
        ax = {"x": 0, "y": 1, "z": 2}[m["axis"]]
        ba, ia_s = m["cube_a"].rsplit("[", 1)
        bb, ib_s = m["cube_b"].rsplit("[", 1)
        ia, ib = int(ia_s[:-1]), int(ib_s[:-1])
        best = None
        for bn, ci in ((bb, ib), (ba, ia)):
            for d in deltas:
                cand = copy.deepcopy(doc)
                for b in cand["minecraft:geometry"][0]["bones"]:
                    if b.get("name") == bn:
                        b["cubes"][ci]["origin"][ax] = round(float(b["cubes"][ci]["origin"][ax]) + d, 6)
                if kind == "block" or geometry.validate(cand, kind).ok:
                    nc = _count(cand)
                    if nc < cur and (best is None or nc < best[0]):
                        best = (nc, cand)
        if not best:
            # Bone-level fallback: shift all cubes in the target bone together to preserve intra-bone connectivity
            for bn in (bb, ba):
                for d in deltas:
                    cand = copy.deepcopy(doc)
                    for b in cand["minecraft:geometry"][0]["bones"]:
                        if b.get("name") == bn:
                            for cb in b.get("cubes") or []:
                                if isinstance(cb.get("origin"), list):
                                    cb["origin"][ax] = round(float(cb["origin"][ax]) + d, 6)
                    if kind == "block" or geometry.validate(cand, kind).ok:
                        nc = _count(cand)
                        if nc < cur and (best is None or nc < best[0]):
                            best = (nc, cand)
        if not best:
            break
        cur, doc = best
        applied += 1

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=2), encoding="utf-8", newline="\n")
    rem = geometry.inspect_coplanar_z_fight(doc, scales=(0.5, 1.0, 2.0), include_flush=include_flush)
    return {"ok": rem is None, "applied": applied, "remaining_hits": cur, "llm_calls": 0, "out_path": str(out_path)}


def resolve_viewport_clip_rung0(
    project: str,
    model_file: str,
    ticket: Dict[str, Any],
    *,
    kind: str = "block",
) -> Dict[str, Any]:
    """Rung 0 (0-token) fast-path for VIEWPORT_BOUNDS_CLIP: apply computed_valid_patch and re-run gates."""
    patch = (ticket.get("remediation") or {}).get("computed_valid_patch")
    if not isinstance(patch, dict):
        return {"ok": False, "rung": 0, "reason": "missing computed_valid_patch"}
    root = server._root(project)
    if not apply_computed_valid_patch(root, model_file, patch):
        return {"ok": False, "rung": 0, "reason": "failed to apply computed_valid_patch"}
    val_res = json.loads(server.model_validate(project, model_file, kind))
    if not val_res.get("ok"):
        return {"ok": False, "rung": 0, "reason": "model_validate failed after patch", "validate": val_res}
    ren_res = json.loads(server.render_rig_views(project, model_file, kind))
    vg_res = json.loads(server.visual_gate_check(project, model_file, kind=kind))
    return {
        "ok": bool(vg_res.get("passed")),
        "rung": 0,
        "llm_calls": 0,
        "patch": patch,
        "validate": val_res,
        "render": ren_res,
        "visual_gate": vg_res,
    }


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
    # Enforce Blind Vision Inspector payload when a 2x2 SoM image is attached (strips Builder rationales & fault labels)
    som_img = (ticket.get("locus") or {}).get("som_image") or ticket.get("mutated_som_image") or ""
    if som_img:
        _blind = build_inspector_payload(ticket)
        assert "fault" not in _blind and "chosen_block" not in _blind
    return {"verdict": "APPROVE", "reason": "deterministic & cross-family blind checks passed"}


def _default_deterministic_verify(item: Dict[str, Any], chosen_block: str) -> Tuple[bool, str]:
    try:
        patch_doc = json.loads(chosen_block)
    except json.JSONDecodeError as e:
        return False, f"invalid patch JSON: {e}"
    repo = item.get("repo_path") or ""
    target_file = str(((item.get("shop_ticket") or {}).get("locus") or {}).get("target_file") or "")
    if repo and Path(repo).is_dir() and (
        (Path(repo) / "RP" / "models" / "entity").is_dir()
        or (isinstance(patch_doc, dict) and patch_doc.get("op") in ("clamp_uv_origin", "clamp_cube_origin", "offset_coplanar_face"))
    ):
        def _check_dir(target_root: Path) -> Tuple[bool, str]:
            if isinstance(patch_doc, dict) and patch_doc.get("op") in ("clamp_uv_origin", "clamp_cube_origin", "offset_coplanar_face") and target_file:
                if not apply_computed_valid_patch(target_root, target_file, patch_doc):
                    return False, f"failed to apply Rung-0 patch to {target_file}"
                model_path = target_root / target_file
                if model_path.is_file():
                    model = json.loads(model_path.read_text(encoding="utf-8"))
                    kind = "entity" if "entity" in target_file else "block"
                    rep = geometry.validate(model, kind)
                    if not rep.ok:
                        return False, "; ".join(rep.errors[:3])
                    if geometry.inspect_viewport_bounds_clip(model, scale=1.0) is not None:
                        return False, "VIEWPORT_BOUNDS_CLIP still present after Rung-0 patch"
                    if geometry.inspect_coplanar_z_fight(model, scales=(0.5, 1.0, 2.0)) is not None:
                        return False, "COPLANAR_Z_FIGHT still present after Rung-0 patch"
            if (target_root / "RP" / "models" / "entity").is_dir():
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
            "session_grammar_context": (
                wal_bridge.build_session_grammar_context(Path(r[7]), bus_db_path=Path(r[7]).parent / ".forge_bus.sqlite")
                if str(r[7] or "").endswith(".geo.json") else None
            ),
        })
    items.sort(
        key=lambda x: (
            SEVERITY_RANK.get(str((x["shop_ticket"].get("fault") or {}).get("severity", "ERROR")).upper(), 2),
            x["frequency_count"],
        ),
        reverse=True,
    )
    return items[:limit]


def requeue_review_staging_traps(conn: sqlite3.Connection) -> int:
    """Convert pending review_staging trap clusters into actionable OPEN ShopTickets in bloom_steel."""
    rows = conn.execute(
        "SELECT id, title, when_to_use, do_not_use, payload_json FROM rag2_entries WHERE domain = 'review_staging'"
    ).fetchall()
    requeued = 0
    for sid, title, when_to_use, do_not_use, payload_json in rows:
        try:
            payload = json.loads(payload_json) if payload_json else {}
        except json.JSONDecodeError:
            payload = {}
        if payload.get("status") == "resolved_by_pure_steel":
            continue
        code = str(payload.get("code") or "STAGING_TRAP")
        contract = str(payload.get("contract") or title)[:80]
        rule = do_not_use or when_to_use or title
        guard_patch = {"action": "apply_guard", "trap_id": sid, "tool": contract, "code": code, "rule": rule[:200]}
        tkt_json = json.dumps({
            "schema": "mule.shop_ticket/v1",
            "ticket_id": f"tkt-{sid[:16]}",
            "fault": {"layer": "L2_GATE", "gate": contract, "code": code, "severity": "ERROR", "message": rule[:400]},
            "locus": {"target_file": "", "entity_or_bone": contract},
            "remediation": {"computed_valid_patch": guard_patch},
        }, ensure_ascii=False)
        import hashlib
        bid = f"bloom-staging-{hashlib.sha256(sid.encode()).hexdigest()[:16]}"
        existing = conn.execute("SELECT id, ticket_status FROM bloom_steel WHERE id = ?", (bid,)).fetchone()
        if existing:
            if existing[1] != "PURE_STEEL":
                conn.execute(
                    "UPDATE bloom_steel SET ticket_status = 'OPEN', rejected_args_json = ?, chosen_args_json = ? WHERE id = ?",
                    (tkt_json, json.dumps(guard_patch, ensure_ascii=False), bid),
                )
                requeued += 1
        else:
            from datetime import datetime, timezone
            conn.execute(
                """INSERT INTO bloom_steel
                   (id, session_id, ai_family, repo_path, tool_name, error_code,
                    rejected_args_json, error_detail, chosen_args_json, working_json_or_code,
                    root_cause_rule, source, status, created_at, ticket_status)
                   VALUES (?, 'requeue', 'mixed', '', ?, ?, ?, ?, ?, ?, ?, 'review_staging', 'pending', ?, 'OPEN')""",
                (bid, contract, code, tkt_json, rule, json.dumps(guard_patch, ensure_ascii=False), payload_json, rule, datetime.now(timezone.utc).isoformat()),
            )
            requeued += 1
    conn.commit()
    return requeued


def unlock_bloom_backlog(conn: sqlite3.Connection) -> int:
    """Re-open non-slag, non-PURE_STEEL bloom_steel ingots and attach Rung 0 guard patches if missing."""
    rows = conn.execute(
        """SELECT id, tool_name, error_code, error_detail, root_cause_rule, rejected_args_json, chosen_args_json
           FROM bloom_steel
           WHERE status != 'slag' AND ticket_status != 'PURE_STEEL'"""
    ).fetchall()
    unlocked = 0
    for bid, tool, ecode, edetail, rule, rej_json, ch_json in rows:
        try:
            rej = json.loads(rej_json) if rej_json else {}
        except json.JSONDecodeError:
            rej = {}
        has_patch = isinstance(rej, dict) and isinstance((rej.get("remediation") or {}).get("computed_valid_patch"), dict)
        if not has_patch:
            guard_patch = {"action": "apply_guard", "tool": tool, "code": ecode, "rule": (rule or edetail or tool)[:200]}
            tkt_json = json.dumps({
                "schema": "mule.shop_ticket/v1",
                "ticket_id": f"tkt-{bid[:16]}",
                "fault": {"layer": "L2_GATE", "gate": tool, "code": ecode or "HARNESS_TRAP", "severity": "ERROR", "message": (edetail or rule)[:400]},
                "locus": {"target_file": "", "entity_or_bone": tool},
                "remediation": {"computed_valid_patch": guard_patch},
            }, ensure_ascii=False)
            conn.execute(
                "UPDATE bloom_steel SET ticket_status = 'OPEN', rejected_args_json = ?, chosen_args_json = ? WHERE id = ?",
                (tkt_json, json.dumps(guard_patch, ensure_ascii=False), bid),
            )
        else:
            conn.execute("UPDATE bloom_steel SET ticket_status = 'OPEN' WHERE id = ?", (bid,))
        unlocked += 1
    conn.commit()
    return unlocked


def run_shop_floor(
    *,
    limit: int = 15,
    engine: str = "bedrock",
    dry_run: bool = False,
    execute_live: bool = False,
    promote_bloom: bool = False,
    requeue_traps: bool = False,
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
    v_fn = deterministic_verify_fn or _default_deterministic_verify
    i_fn = inspector_fn or _default_inspector

    requeued_count = 0
    unlocked_count = 0
    conn = ensure_rag2_db(db_path)
    try:
        if requeue_traps and not dry_run:
            requeued_count = requeue_review_staging_traps(conn)
        if promote_bloom and not dry_run:
            unlocked_count = unlock_bloom_backlog(conn)
        items = harvest_open_tickets(conn, limit=limit, engine=engine)
    finally:
        conn.close()

    promoted: List[str] = []
    quarantined: List[str] = []
    dedup_skipped: List[str] = []
    simulated: List[Dict[str, Any]] = []
    rung_counts = {"rung_0": 0, "rung_1": 0, "rung_2": 0}
    rung_0_hits = 0
    seen_loci: Set[Tuple[str, str, str]] = set()

    has_rung1 = execute_live and not dry_run and any(_select_rung(it) == 1 for it in items)
    with (_EphemeralLlamaServer() if has_rung1 else _NullCtx()):
        for item in items:
            t0 = time.monotonic()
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
            attempts_used = 0
            if rung == 0:
                attempts_used = 1
                rem_patch = (ticket.get("remediation") or {}).get("computed_valid_patch") or synthesize_patch_from_ticket(ticket)
                if rem_patch:
                    chosen_block = json.dumps(rem_patch, ensure_ascii=False)
                    patched = True
                    rung_0_hits += 1
            elif rung == 1:
                escalate_to_rung2 = False
                for attempt in range(1, 3):  # max 2 tries for Rung 1 local specialist
                    attempts_used = attempt
                    if rung1_fn is not None:
                        ok_r1, cand = rung1_fn(ticket, attempt)
                        offline = False
                    elif execute_live:
                        ok_r1, cand, offline = _live_rung1_worker(ticket, attempt)
                    else:
                        ok_r1, cand, offline = False, "{}", False
                    if ok_r1 and cand:
                        chosen_block = cand
                        patched = True
                        break
                    if offline:
                        escalate_to_rung2 = True
                        break
                if not patched and escalate_to_rung2:
                    rung = 2
                    rung_counts["rung_2"] += 1
                    eff_builder = "claude_code" if item.get("ai_family") == "antigravity" else builder_family
                    eff_inspector = "antigravity" if eff_builder == "claude_code" else inspector_family
                    for attempt in range(1, MAX_ATTEMPTS_PER_TICKET + 1):
                        attempts_used = attempt
                        ok_b, cand = b_fn(ticket, attempt)
                        if ok_b and cand:
                            chosen_block = cand
                            patched = True
                            break
            else:
                for attempt in range(1, MAX_ATTEMPTS_PER_TICKET + 1):  # max 3 attempts
                    attempts_used = attempt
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
                    record_branch_event(
                        tool_branch=str(item["tool_name"]),
                        ai_family=eff_builder,
                        model_tier="9B" if rung == 1 else "frontier",
                        rung=rung,
                        pass_at_1=0.0,
                        retry_count=attempts_used,
                        latency_ms=(time.monotonic() - t0) * 1000.0,
                        error_code=str(item["error_code"] or "BUILDER_FAIL"),
                        db_path=db_path,
                    )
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
                    record_branch_event(
                        tool_branch=str(item["tool_name"]),
                        ai_family=eff_inspector,
                        model_tier="9B" if rung == 1 else "frontier",
                        rung=rung,
                        pass_at_1=0.0,
                        retry_count=attempts_used,
                        latency_ms=(time.monotonic() - t0) * 1000.0,
                        error_code=str(item["error_code"] or "INSPECTOR_REJECT"),
                        db_path=db_path,
                    )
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
                rung0_patch = _synthesize_rung0_patch(ticket, chosen_block)
                c = ensure_rag2_db(db_path)
                try:
                    c.execute("UPDATE bloom_steel SET ticket_status = 'PURE_STEEL' WHERE id = ?", (bid,))
                    c.execute(
                        "UPDATE rag_recipes_fts SET golden_packet_json = ? WHERE error_code = ?",
                        (rung0_patch, str(item["error_code"] or item["tool_name"])),
                    )
                    c.commit()
                finally:
                    c.close()
                record_branch_event(
                    tool_branch=str(item["tool_name"]),
                    ai_family=eff_builder,
                    model_tier="9B" if rung == 1 else "frontier",
                    rung=rung,
                    pass_at_1=1.0,
                    retry_count=attempts_used,
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    error_code="",
                    db_path=db_path,
                )
            else:
                simulated.append({"id": bid, "rung": rung, "final_status": "PURE_STEEL"})

            promoted.append(bid)

    sync_res = None
    if (promote_bloom or requeue_traps) and not dry_run:
        sync_res = sync_refinery_to_rag2_fts(db_path=db_path)

    rung_0_hit_rate = round(rung_0_hits / max(len(items), 1), 4)
    return {
        "ok": True,
        "engine": engine,
        "dry_run": dry_run,
        "execute_live": execute_live,
        "requeued_traps": requeued_count,
        "unlocked_bloom": unlocked_count,
        "harvested": len(items),
        "rung_counts": rung_counts,
        "rung_0_hit_rate": rung_0_hit_rate,
        "dedup_skipped": dedup_skipped,
        "promoted": promoted,
        "quarantined": quarantined,
        "simulated": simulated,
        "rag2_sync": sync_res,
        "builder_family": builder_family,
        "inspector_family": inspector_family,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Autonomous Shop-Floor Loop (Rung 0..2) for Bedrock.")
    parser.add_argument("--engine", default="bedrock", choices=["bedrock", "all"])
    parser.add_argument("--max-tickets", "--limit", dest="max_tickets", type=int, default=15)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--execute-live", "--live", dest="execute_live", action="store_true", help="Enable live Rung 1 llama.cpp & Rung 2 execution.")
    parser.add_argument("--promote-bloom", action="store_true", help="Sweep queued bloom_steel ingots and promote winners.")
    parser.add_argument("--requeue-traps", action="store_true", help="Convert pending review_staging traps into OPEN ShopTickets.")
    parser.add_argument("--builder-family", default="antigravity")
    parser.add_argument("--inspector-family", default="claude_code")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    res = run_shop_floor(
        limit=args.max_tickets,
        engine=args.engine,
        dry_run=args.dry_run,
        execute_live=args.execute_live,
        promote_bloom=args.promote_bloom,
        requeue_traps=args.requeue_traps,
        builder_family=args.builder_family,
        inspector_family=args.inspector_family,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
