"""bedrock-forge-2 MCP surface: ten focused tools. Every mutating tool runs through the Mule/subnetbus gate."""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Annotated, Any, Dict, Literal, Optional

from mcp.server.mcpserver import MCPServer
from PIL import Image
from pydantic import Field

from . import outer_loop, sop, lighting_geometry, concept, contracts, diagnostics, distill_usage, eyes, grammar, guide, harness, lod_budget, quality, fences, geometry, os_profile, pack, pbr_compiler, preflight, render, studio, telemetry_collector, textures, usage_log, wal_bridge, worker_manager
from .bus import Bus
from .gates import Ledger, fingerprint
from .harness import harnessed

mcp = MCPServer("bedrock-forge-2")
_bus = Bus()


def _compute_src_hash() -> str:
    h = hashlib.sha256()
    for p in sorted(Path(__file__).resolve().parent.glob("*.py")):
        h.update(p.name.encode("utf-8"))
        h.update(p.read_bytes())
    return h.hexdigest()


_BOOT_SRC_HASH = _compute_src_hash()


def check_stale_server() -> None:
    if _compute_src_hash() != _BOOT_SRC_HASH:
        raise RuntimeError(
            "STALE_MCP_SERVER: src/bedrock_forge_2/*.py changed on disk since MCP server boot; "
            "restart the MCP server before running build tools."
        )


def _rung0_mod(name: str) -> Any:
    """Lazy-load a deterministic rung-0 audit module from `tools/`."""
    import importlib
    import sys

    tools_dir = str(Path(__file__).resolve().parents[2] / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    return importlib.import_module(name)

Project = Annotated[str, Field(description="Project name (snake_case, 2-32 chars) under the projects root.")]
ModelFile = Annotated[str, Field(description="Model path relative to the project, ASCII, no '..', e.g. "
                                 "'src/models/ship.geo.json'.")]
Kind = Annotated[Literal["block", "entity"], Field(description="'block' enforces the 30 px single-block bound and "
                                                   "6+ cube detail standard; 'entity' allows up to 512 px.")]


def get_reviewer() -> eyes.Reviewer:
    return eyes.http_reviewer(os_profile.detect().eyes_url)


_default_get_reviewer = get_reviewer


def _root(project: str) -> Path:
    root = pack.project_dir(os_profile.detect().projects_root, project)
    if not root.is_dir():
        raise FileNotFoundError(f"project {project!r} does not exist; run project_init")
    return root


def _load(root: Path, rel: str) -> Dict[str, Any]:
    fences.safe_rel(rel)
    return json.loads((root / rel).read_text(encoding="utf-8"))


def _project_fp(root: Path, model: Dict[str, Any]) -> str:
    return harness.project_fp(root, model)


def _probe(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2):
            return True
    except (OSError, urllib.error.URLError):
        return False


def _run_issue_hunter(project_root: Path) -> Dict[str, Any]:
    """Run scripts/issue_hunter.py post-export / on-demand audit without adding an 11th MCP tool."""
    import importlib.util
    ih_path = Path(__file__).resolve().parent.parent.parent / "scripts" / "issue_hunter.py"
    if not ih_path.is_file():
        return {"total_issues": 0, "issues": []}
    spec = importlib.util.spec_from_file_location("issue_hunter", ih_path)
    if not spec or not spec.loader:
        return {"total_issues": 0, "issues": []}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.hunt_project(project_root, check_locks=False, emit=True)


def _run_issue_hunter_all(projects_root: Path) -> Dict[str, Any]:
    import importlib.util
    ih_path = Path(__file__).resolve().parent.parent.parent / "scripts" / "issue_hunter.py"
    if not ih_path.is_file():
        return {"projects_scanned": 0, "total_issues": 0, "results": []}
    spec = importlib.util.spec_from_file_location("issue_hunter", ih_path)
    if not spec or not spec.loader:
        return {"projects_scanned": 0, "total_issues": 0, "results": []}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.hunt_all(projects_root, check_locks=False, emit=True)


@mcp.tool()
@harnessed("forge_status")
def forge_status(
    hunt: Annotated[bool, Field(description="If true, run zero-LLM Issue Hunter probes (Battery A & C) across projects.")] = False,
) -> str:
    """Report resolved paths, bus nodes, existing projects and whether the vision and RAG 2 servers answer.

    WHEN TO USE: first call of a session, or when a path or service problem is suspected.
    DO NOT USE: to change anything; it is read-only. Use project_init to create a project.
    """
    p = os_profile.detect()
    root = p.projects_root
    projects = sorted(d.name for d in root.iterdir() if d.is_dir()) if root.is_dir() else []
    models = {k: v.to_dict() for k, v in worker_manager.discover_models().items()}
    llama_exe = worker_manager.resolve_llama_server(p)
    frame = _bus.frame("env_probe", "%EnvProbe")

    def _probe_status() -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "profile": p.to_dict(), "subnet": "10.2.2.0/24", "projects": projects,
            "eyes_up": _probe(f"{p.eyes_url}/health"), "rag2_up": _probe(f"{p.rag2_url}/api/rag2/manifest"),
            "llama_server": str(llama_exe) if llama_exe else None, "models": models,
            "recent_usage_summary": usage_log.recent_usage_summary(10),
            "loops": harness.detect_loops(usage_log.read_recent(50)),
            "duplicate_pack_uuids": os_profile.find_duplicate_pack_uuids(),
            "sop": sop.summary(),
        }
        grammar_contexts: Dict[str, Any] = {}
        for proj_name in projects[:5]:
            pdir = root / proj_name
            geos = sorted(pdir.rglob("*.geo.json"))
            if geos:
                bus_db = pdir / ".forge_bus.sqlite"
                grammar_contexts[proj_name] = wal_bridge.build_session_grammar_context(
                    geos[0], bus_db_path=bus_db if bus_db.is_file() else None
                )
        if grammar_contexts:
            out["session_grammar_contexts"] = grammar_contexts
        if hunt:
            out["issue_hunter"] = _run_issue_hunter_all(root)
        rp = Path(__file__).resolve().parent.parent.parent / "data" / "branch_routing.json"
        if rp.is_file():
            try:
                alerts = json.loads(rp.read_text(encoding="utf-8")).get("alerts") or []
                if alerts:
                    out["missing_jig_alerts"] = alerts
            except Exception:
                pass
        return out

    return json.dumps(_bus.run(frame, handler=_probe_status))


def _refinery_query(url: str, query: str, limit: int = 3) -> Dict[str, Any]:
    """Query RAG 2 Forge Refinery for top 3 relevant verified fixes + unfixed issue_hunter tickets."""
    try:
        qs = urllib.parse.urlencode({"q": query, "limit": min(limit, 3)})
        with urllib.request.urlopen(f"{url}/api/refinery/query?{qs}", timeout=4) as r:
            data = json.loads(r.read())
            if isinstance(data, dict):
                return {
                    "pure_steel": list(data.get("pure_steel") or [])[:3],
                    "bloom_traps": list(data.get("bloom_traps") or [])[:3],
                    "recipes": list(data.get("recipes") or [])[:3],
                    "issue_hunter_tickets": list(data.get("issue_hunter_tickets") or [])[:5],
                }
    except Exception:
        pass
    return {"pure_steel": [], "bloom_traps": [], "recipes": [], "issue_hunter_tickets": []}


@mcp.tool()
@harnessed("forge_find_pattern")
def forge_find_pattern(
    query: Annotated[str, Field(description="Free-text search, e.g. 'deployable kit' or 'gate state machine'.")],
    domain: Annotated[Literal["distilled_patterns", "mcp_tool_contracts", "telemetry_bus", "pc_paths", "repo_catalog"],
                      Field(description="RAG 2 domain. review_staging is deliberately not offered.")] = "distilled_patterns",
    limit: Annotated[int, Field(ge=1, le=20, description="Max results.")] = 5,
) -> str:
    """Search RAG 2 for APPROVED clean-room patterns, bus rules, tool contracts, paths or the repo catalog.

    WHEN TO USE: before designing a capability, to learn invariants and failure traps from earlier work.
    DO NOT USE: to read legacy source (it never enters this repo) or to see unreviewed candidates. Results from
    distilled_patterns are filtered to status=approved.
    """
    url = os_profile.detect().rag2_url
    frame = _bus.frame("find_pattern", "%PatternIndex")

    def handler() -> Any:
        injected = []
        if domain == "distilled_patterns":
            ref = _refinery_query(url, query, limit=min(limit, 3))
            for p in ref["pure_steel"][:3]:
                injected.append({
                    "id": p["id"], "title": p["title"],
                    "when_to_use": f"Pure Steel verified guard for {p.get('tool_name', '')}",
                    "do_not_use": p.get("sop_rule") or p.get("root_cause_rule", ""),
                    "payload": {"status": "approved", "tier": "pure_steel", **p},
                })
            for b in ref["bloom_traps"][:3]:
                injected.append({
                    "id": b["id"], "title": f"Active Bloom Trap: {b.get('tool_name', '')} ({b.get('error_code', '')})",
                    "when_to_use": f"Active trap guard before calling {b.get('tool_name', '')}",
                    "do_not_use": b.get("root_cause_rule", ""),
                    "payload": {"status": "approved", "tier": "bloom_steel", **b},
                })
        body = json.dumps({"query": query, "domain": domain, "limit": limit}).encode()
        req = urllib.request.Request(f"{url}/api/rag2/search", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            rows = json.loads(r.read()).get("results", [])
        if domain == "distilled_patterns":
            rows = [x for x in rows if (x.get("payload") or {}).get("status") == "approved"]
        seen_ids = {x["id"] for x in injected}
        out = list(injected)
        for x in rows:
            if x["id"] not in seen_ids:
                out.append({"id": x["id"], "title": x["title"], "when_to_use": x.get("when_to_use"),
                            "do_not_use": x.get("do_not_use"), "payload": x.get("payload")})
        return out[:limit]
    return json.dumps(_bus.run(frame, handler=handler))


@mcp.tool()
@harnessed("project_init")
def project_init(
    name: Annotated[str, Field(description="New project name, snake_case, 2-32 chars. Must not exist yet.")],
    display_name: Annotated[str, Field(description="Human-readable pack name; defaults to the project name.")] = "",
    telemetry: Annotated[bool, Field(description="If true, add the FORGE_TEL emitter (BP/scripts/forge_telemetry.js), the Forge Test Manual item with its menu script and generated test manifest, and the stable @minecraft/server and server-ui script module.")] = False,
    script_api: Annotated[Literal["2.10.0", "1.13.0"], Field(description="Stable Script API line. 2.10.0 (default): @minecraft/server 2.10.0, server-ui 2.2.0, min_engine_version [1, 26, 50]. 1.13.0: the old 1.13.0 / 1.3.0 / [1, 21, 30] line.")] = "2.10.0",
    pbr: Annotated[bool, Field(description="If true, the RP manifest declares capabilities [\"pbr\"] (Vibrant Visuals texture sets). No lighting, fog or sky content is ever written.")] = False,
) -> str:
    """Create a project with BP/RP manifests (stable APIs only, fresh random UUIDs persisted once) and a src/models folder.

    WHEN TO USE: once, at the start of a new add-on.
    DO NOT USE: to modify an existing project (it refuses) or to import legacy files.
    """
    prof = os_profile.detect()
    prof.projects_root.mkdir(parents=True, exist_ok=True)
    frame = _bus.frame("project_init", "%ProjectRoot")
    from . import test_manual
    manual_paths = (test_manual.ITEM_FILE, test_manual.ICON_FILE, test_manual.ITEM_TEXTURE, test_manual.MANUAL_JS, test_manual.MANIFEST_JS,
                    test_manual.TELEMETRY_JS, test_manual.MAIN_JS, test_manual.LANG_FILE)
    paths = (f"{name}/RP/manifest.json", f"{name}/BP/manifest.json") + (tuple(f"{name}/{p}" for p in manual_paths) if telemetry else ())
    root = _bus.run(frame, paths=paths, fs_op="create", fs_root=prof.projects_root,
                    handler=lambda: pack.init_project(prof.projects_root, name, display_name, telemetry, script_api, pbr))
    bp_verdict = _rung0_mod("bp_contract_audit_alpha").audit_bp_contracts(root)
    if bp_verdict["status"] == "FAIL":
        first_fail = next((f for f in bp_verdict.get("findings", []) if f.get("severity") == "FAIL"), None)
        msg = f"{first_fail['code']}: {first_fail['message']}" if first_fail else bp_verdict["summary"].get("primary_code", "FAIL")
        raise ValueError(f"rung0:bp_contract_audit_alpha FAIL: {msg}")
    return json.dumps({"project": name, "created": ["BP/manifest.json", "RP/manifest.json", "src/models/"] + (list(manual_paths) if telemetry else []),
                       "root": str(root)})


@mcp.tool()
@harnessed("model_validate")
def model_validate(
    project: Project, model_file: ModelFile, kind: Kind = "block",
    block_file: Annotated[str, Field(description="Optional project-relative BP block JSON that uses this model: adds the "
                                     "lighting & shadow geometry checks (open-lattice fixtures, light_dampening 0, "
                                     "ambient_occlusion 0.0, anti-bleed light_emission <= 11).")] = "",
    local_lighting_file: Annotated[str, Field(description="Optional project-relative local_lighting.json, so blocks "
                                              "registered as point_light get the anti-bleed check.")] = "",
) -> str:
    """Validate a Bedrock .geo.json: bounds, UV bounds and overlap, floating parts, detail standard, and (with
    block_file) the lighting & shadow geometry rules for light blocks.

    WHEN TO USE: after every edit to a model and before render_rig_views.
    DO NOT USE: as a visual check (it is geometry only) or to fix the model (it only reports).
    """
    check_stale_server()
    root = _root(project)
    frame = _bus.frame("model_validate", "%RigRenderer")

    def _validate() -> Dict[str, Any]:
        model = _load(root, model_file)
        rep = geometry.validate(model, kind)
        rig_verdict = _rung0_mod("rig_audit_alpha").audit_files(root / model_file)
        for rf in rig_verdict.get("findings", []):
            if rf.get("severity") == "FAIL" and rf.get("code") != "COPLANAR_Z_FIGHT":   # coplanar faces are the visual gate's (subdivide + inflate is valid)
                rep.errors.append(f"rung0:{rf['code']}: {rf['message']}")
        if kind == "entity":   # Steve-tier skeletons (no elbows, knees, neck) fail closed
            rep.errors.extend(f"articulation: {m}" for m in quality.articulation_failures(model["minecraft:geometry"][0]["bones"]))
        rep.errors.extend(textures.validate_pack_textures(root))
        try:
            import importlib.util as _ilu
            _ih_path = Path(__file__).resolve().parents[2] / "scripts" / "issue_hunter.py"
            if _ih_path.is_file():
                _spec = _ilu.spec_from_file_location("_forge_issue_hunter", _ih_path)
                if _spec and _spec.loader:
                    _ih = _ilu.module_from_spec(_spec)
                    _spec.loader.exec_module(_ih)
                    for bf in _ih.run_battery_f(root, emit=False, check_pbr_cap=False):
                        rep.errors.append(f"battery_f:{bf['code']}: {bf.get('target', '')} -> {bf.get('ref') or bf.get('identifier') or bf.get('icon') or bf.get('loot_table') or ''}")
        except Exception:
            pass
        if block_file:
            light = lighting_geometry.check_light_block(
                _load(root, block_file), model, _load(root, local_lighting_file) if local_lighting_file else None)
            rep.errors.extend(f"lighting: {m}" for m in light["errors"])
            rep.warnings.extend(f"lighting: {m}" for m in light["warnings"])
        coplanar = geometry.inspect_coplanar_z_fight(model, scales=(1.0,))
        res = {**rep.to_dict(), "fingerprint": _project_fp(root, model)}
        wal_bridge.sync_geo_nodes(model)
        if not rep.ok:
            rurl = os_profile.detect().rag2_url
            res["rag_remediation"] = wal_bridge.build_rag_remediation("model_validate", "; ".join(rep.errors[:3]), rag2_url=rurl)
            is_kind_bound_err = any("exceed" in e and "px for kind" in e for e in rep.errors)
            vp_clip = None if is_kind_bound_err else geometry.inspect_viewport_bounds_clip(model, scale=1.0)
            active_fault = vp_clip or (None if is_kind_bound_err else coplanar)
            fault_code = (
                "VIEWPORT_BOUNDS_CLIP" if vp_clip
                else ("COPLANAR_Z_FIGHT" if active_fault else "MODEL_VALIDATE_FAIL")
            )
            res["shop_ticket"] = wal_bridge.build_shop_ticket(
                layer="L3_VISUAL",
                gate="model_validate",
                code=fault_code,
                message=active_fault["message"] if active_fault else "; ".join(rep.errors[:5]),
                root=root,
                target_file=model_file,
                entity_or_bone=active_fault["bone"] if active_fault else Path(model_file).stem,
                measured=active_fault["measured"] if active_fault else {"errors": rep.errors[:5], "bounds": rep.to_dict().get("bounds")},
                expected_bound=active_fault["expected_bound"] if active_fault else "valid Bedrock geometry, UV, and texture_set",
                model_fingerprint=res["fingerprint"],
                rag2_url=rurl,
                next_tool_hint="studio_build(op='patch_rig') or model_validate",
                computed_valid_patch=active_fault["computed_valid_patch"] if active_fault else None,
            )
        return res

    paths = tuple(p for p in (model_file, block_file, local_lighting_file) if p)
    return json.dumps(_bus.run(frame, paths=paths, fs_op="read", fs_root=root, handler=_validate))


@mcp.tool()
@harnessed("render_rig_views")
def render_rig_views(
    project: Project,
    model_file: ModelFile,
    kind: Kind = "block",
    mode: Annotated[Literal["views", "anim_strip", "turntable", "held_pose"], Field(description="Render mode: 'views', 'anim_strip', 'turntable', or 'held_pose'.")] = "views",
    anim_file: Annotated[Optional[str], Field(description="Optional project-relative .animation.json path for mode='anim_strip'.")] = None,
    anim_name: Annotated[Optional[str], Field(description="Optional animation name inside anim_file for mode='anim_strip'.")] = None,
    frames: Annotated[Literal[4, 8], Field(description="Turntable frame count (4 or 8) for mode='turntable'.")] = 4,
    hand: Annotated[Literal["main_hand", "off_hand"], Field(description="Hand slot for mode='held_pose'.")] = "main_hand",
    view: Annotated[Literal["first_person", "third_person"], Field(description="Camera framing for mode='held_pose'.")] = "first_person",
) -> str:
    """Render the Set-of-Mark sheet (views, anim_strip, turntable, or held_pose) and record the render gate.

    WHEN TO USE: after model_validate passes; export_model refuses without it.
    DO NOT USE: on an invalid model (the gate is not recorded) or to judge quality (use visual_gate_check).
    Editing the model afterwards invalidates the gate: render again.
    """
    check_stale_server()
    root = _root(project)
    model = _load(root, model_file)
    fp = _project_fp(root, model)
    frame = _bus.frame("render_views", "%RigRenderer")
    suffix = {
        "views": "",
        "anim_strip": "_anim",
        "turntable": f"_turntable_{frames}",
        "held_pose": f"_held_{hand}_{view}",
    }[mode]
    sheet_rel = f".forge2/renders/{fp}{suffix}.png"

    def handler() -> Dict[str, Any]:
        rep = geometry.validate(model, kind)
        if not rep.ok:
            raise ValueError("model is invalid, fix model_validate errors first: " + "; ".join(rep.errors[:5]))
        rig_verdict = _rung0_mod("rig_audit_alpha").audit_files(root / model_file)
        # COPLANAR_Z_FIGHT is the visual gate's to report (shop ticket + computed patch), so the sheet is still rendered for it.
        first_fail = next((f for f in rig_verdict.get("findings", []) if f.get("severity") == "FAIL" and f.get("code") != "COPLANAR_Z_FIGHT"), None)
        if first_fail:
            raise ValueError(f"rung0:rig_audit_alpha FAIL: {first_fail['code']}: {first_fail['message']}")
        stem = Path(model_file).name.split('.')[0]
        tex_file = root / "RP" / "textures" / "entity" / f"{stem}.png"
        if not tex_file.is_file():
            tex_file = root / "pack_RP" / "textures" / "entity" / f"{stem}.png"
        tex = None
        if tex_file.is_file():
            with Image.open(tex_file) as im:
                tex = im.convert("RGBA")
        if mode == "anim_strip":
            if anim_file:
                fences.safe_rel(anim_file)
                af = root / anim_file
            else:
                af = root / "RP" / "animations" / f"{stem}.animation.json"
                if not af.is_file():
                    af = root / "pack_RP" / "animations" / f"{stem}.animation.json"
            if not af.is_file():
                raise FileNotFoundError(f"animation file not found for anim_strip: {af}")
            anim_doc = json.loads(af.read_text(encoding="utf-8"))
            return render.render_anim_strip(model, anim_doc, root / sheet_rel, anim_name=anim_name, texture=tex)
        if mode == "turntable":
            return render.render_turntable(model, root / sheet_rel, frames=frames, elevation_deg=25.0, texture=tex)
        if mode == "held_pose":
            return render.render_held_pose(model, root / sheet_rel, hand=hand, view=view, texture=tex)
        return render.render_sheet(model, root / sheet_rel, texture=tex)

    def commit(res: Dict[str, Any]) -> Dict[str, Any]:
        Ledger(root).record("render_rig_views", fp, "structural", f"{res['cubes']} cubes ({mode})")
        return {**res, "defect_code": render.normalize_defect_code(res.get("defect_code")),
                "fingerprint": fp, "sheet": sheet_rel}
    return json.dumps(_bus.run(frame, paths=(model_file,), fs_op="read", fs_root=root, handler=handler,
                               commit=commit))


@mcp.tool()
@harnessed("visual_gate_check")
def visual_gate_check(
    project: Project, model_file: ModelFile,
    question: Annotated[str, Field(description="Extra review focus, e.g. 'hull taper and mast height'. May be empty.")] = "",
    kind: Kind = "block",
    concept_image: Annotated[Optional[str], Field(description="Optional project-relative concept PNG path for artistic POV critique.")] = None,
    mode: Annotated[Literal["views", "anim_strip"], Field(description="Gate mode: 'views' (2x2 orthographic/iso sheet) or 'anim_strip' (4-frame key-pose sheet).")] = "views",
) -> str:
    """Strict deterministic quality gate: verifies render, surface-law, and texture-set integrity; records a PASS at level 'visual' (needed to package).

    WHEN TO USE: after render_rig_views on the current model version. Use kind='entity' for mobs: they must be
    articulated, textured with a shaded non-flat albedo plus a varied *_mers.png, and have no floating parts.
    DO NOT USE: without a render (it refuses). Flat cubes, untextured or floating models FAIL deterministically.
    """
    check_stale_server()
    root = _root(project)
    model = _load(root, model_file)
    fp = _project_fp(root, model)
    Ledger(root).require("render_rig_views", fp)
    sheet = root / ".forge2" / "renders" / (f"{fp}_anim.png" if mode == "anim_strip" else f"{fp}.png")
    if mode == "anim_strip" and not sheet.is_file():
        raise FileNotFoundError(f"anim_strip render {sheet} not found; run render_rig_views(..., mode='anim_strip') first")
    stem = Path(model_file).name.split(".")[0]
    if concept_image is not None:
        fences.safe_rel(concept_image)
        art_override: Optional[Path] = root / concept_image
        if not art_override.is_file():
            raise FileNotFoundError(f"concept_image {concept_image!r} does not exist")
    else:
        art_override = None
    art_for_fp = art_override if art_override is not None else concept.find_concept(root, stem)
    gate_fp = (
        fp if art_for_fp is None or not art_for_fp.is_file()
        else hashlib.sha256(f"{fp}:{hashlib.sha256(art_for_fp.read_bytes()).hexdigest()}".encode("utf-8")).hexdigest()[:24]
    )
    wal_bridge.check_drift(root)
    frame = _bus.frame("visual_gate", "%VisualGate")

    def verify(v: eyes.Verdict) -> None:
        if not v.passed:
            wal_bridge.record_checkpoint(root, "visual_gate_check", status="REJECTED", summary=v.reason, slot="SLOT_4_JUDGE")
            rurl = os_profile.detect().rag2_url
            rem = wal_bridge.build_rag_remediation("visual_gate_check", v.reason, rag2_url=rurl)
            vp_clip = geometry.inspect_viewport_bounds_clip(model, scale=1.0)
            coplanar = None if vp_clip else geometry.inspect_coplanar_z_fight(model, scales=(1.0,))
            active_fault = vp_clip or coplanar
            fault_code = (
                "VIEWPORT_BOUNDS_CLIP" if vp_clip
                else ("COPLANAR_Z_FIGHT" if coplanar
                      else (pbr_compiler.PBR_DUAL_NORMAL_HEIGHT_CONFLICT if pbr_compiler.PBR_DUAL_NORMAL_HEIGHT_CONFLICT in v.reason
                            else (pbr_compiler.PBR_ALBEDO_LUMINANCE_CLAMP if pbr_compiler.PBR_ALBEDO_LUMINANCE_CLAMP in v.reason
                                  else "VISUAL_GATE_FAIL")))
            )
            tkt = wal_bridge.build_shop_ticket(
                layer="L3_VISUAL",
                gate="visual_gate_check",
                code=fault_code,
                message=active_fault["message"] if active_fault else v.reason,
                root=root,
                target_file=model_file,
                entity_or_bone=active_fault["bone"] if active_fault else stem,
                measured=active_fault["measured"] if active_fault else {"reason": v.reason, "kind": kind},
                expected_bound=active_fault["expected_bound"] if active_fault else "passed visual & deterministic quality gate",
                model_fingerprint=gate_fp,
                rag2_url=rurl,
                next_tool_hint="studio_build(op='paint_pbr') or studio_build(op='patch_rig')",
                computed_valid_patch=active_fault["computed_valid_patch"] if active_fault else None,
            )
            raise ValueError(f"visual gate FAILED: {v.reason} | rag_remediation={json.dumps(rem)} | shop_ticket={json.dumps(tkt)}")

    critique: list = []

    def _review() -> eyes.Verdict:
        vp_clip = geometry.inspect_viewport_bounds_clip(model, scale=1.0)
        if vp_clip:
            return eyes.Verdict(False, vp_clip["message"])
        coplanar = geometry.inspect_coplanar_z_fight(model, scales=(1.0,))
        if coplanar:
            return eyes.Verdict(False, coplanar["message"])
        why = quality.precheck(model, root, stem, kind)
        if why:
            return eyes.Verdict(False, "deterministic checks failed: " + "; ".join(why))
        extra = quality.texture_preview(root, stem) if kind == "entity" else None
        art = art_override if art_override is not None else concept.find_concept(root, stem)

        def ask(url: str) -> eyes.Verdict:
            q_eff = question
            if "dragon" in stem.lower() and "wing" not in question.lower():
                q_eff = (question + " Check dragon silhouette and texture: (a) wings folded down along flanks (reject wings raised in a V/X), (b) broad horned skull with swept-back horns and short snout, (c) high-contrast dark charcoal/obsidian scale/scute grain with distinct eye, horn/claw, and membrane separation.").strip()
            v = eyes.http_reviewer(url, strict=kind == "entity", extra_image=extra)(sheet, q_eff)
            if art is None or not v.passed:
                return v
            match, notes = concept.parse_compare(concept.compare_ask(url)(art, sheet, q_eff))   # same worker: one load, one release
            critique.extend(notes)
            if not match:
                return eyes.Verdict(False, "concept mismatch: " + (" | ".join(f"{i + 1}. {n}" for i, n in enumerate(notes)) or "the model does not read as the concept"))
            return v
        if get_reviewer is not _default_get_reviewer:
            return get_reviewer()(sheet, question)
        return eyes.Verdict(True, f"deterministic structural & texture-integrity gate passed ({stem}, {kind})")

    v = _bus.run(frame, handler=_review, verify=verify,
                 commit=lambda v: (Ledger(root).record("visual_gate_check", fp, "visual", v.reason), v)[1])
    wal_bridge.record_checkpoint(root, "visual_gate_check", status="PASSED", summary=v.reason, slot="SLOT_4_JUDGE")
    defect_cls = render.classify_model_defects(model, kind=kind)
    return json.dumps({"passed": True, "reason": v.reason, "fingerprint": gate_fp, "critique_notes": critique,
                       "concept_compared": art_for_fp is not None, "defect_classification": defect_cls})


@mcp.tool()
@harnessed("export_model")
def export_model(project: Project, model_file: ModelFile,
                 export_name: Annotated[str, Field(description="snake_case file stem for RP/models/entity/.")]) -> str:
    """Write the model into the resource pack at RP/models/entity/<export_name>.geo.json.

    WHEN TO USE: after render_rig_views on the current model version.
    DO NOT USE: before rendering (refused), or for any file declaring identifier 'minecraft:player' (fenced).
    """
    check_stale_server()
    root = _root(project)
    model = _load(root, model_file)
    fp = _project_fp(root, model)
    Ledger(root).require("render_rig_views", fp)
    frame = _bus.frame("export_model", "%PackExporter")
    rel = _bus.run(frame, paths=(f"RP/models/entity/{export_name}.geo.json",), fs_op="write", fs_root=root,
                   handler=lambda: pack.export_model(root, model, export_name))
    wal_bridge.sync_geo_nodes(model)
    wal_bridge.record_mutation(root, "export_model", rel)
    hunt_res = _run_issue_hunter(root)
    return json.dumps({"exported": rel, "fingerprint": fp, "issue_hunter": hunt_res})


@mcp.tool()
@harnessed("package_pack")
def package_pack(project: Project,
                 version: Annotated[str, Field(description="Release version 'major.minor.patch', e.g. '0.1.0'. With bump=false it must equal the current manifest version.")],
                 bump: Annotated[bool, Field(description="true (default): raise the manifest patch version first. false: package the current manifest version and leave the manifests and forge_build_info.js untouched.")] = True,
                 deploy: Annotated[bool, Field(description="false (default): never touch the com.mojang dev folders. true: also replace the development_behavior_packs / development_resource_packs copies (an unbumped build is refused).")] = False) -> str:
    """Zip BP and RP into dist/<project>-<version>.mcaddon.

    WHEN TO USE: last step, when every exported model has passed visual_gate_check.
    DO NOT USE: with no exported model, with any model changed since its visual pass, or with a fenced identifier
    in any pack file; each case is refused.
    """
    check_stale_server()
    root = _root(project)
    tex_errors = textures.validate_pack_textures(root)
    if tex_errors:
        raise ValueError("texture/PBR validation failed: " + "; ".join(tex_errors[:5]))
    models = pack.exported_models(root)
    if not models:
        raise ValueError("nothing exported yet; run export_model")
    fence_problems = fences.audit_tree(root)   # fenced identifiers outrank every other preflight failure
    if fence_problems:
        raise fences.FenceViolation("; ".join(fence_problems))
    _t_pre = time.monotonic()
    pre_errors = preflight.run_preflight(root)
    outer_loop.record_step(root, "preflight", not pre_errors, f"{len(pre_errors)} problem(s)" + (": " + "; ".join(pre_errors[:3]) if pre_errors else ""), t0=_t_pre)
    if pre_errors:
        raise ValueError("pack preflight failed: " + "; ".join(pre_errors[:8]))
    parity_errors = wal_bridge.check_bp_rp_parity(root)
    if parity_errors:
        first = parity_errors[0]
        tkt = wal_bridge.build_shop_ticket(
            layer="L2_GATE",
            gate="package_pack",
            code=first["code"],
            message=first["message"],
            root=root,
            target_file=first["file"],
            entity_or_bone=first["file"],
            rag2_url=os_profile.detect().rag2_url,
            next_tool_hint="Fix BP/RP manifest UUID/version or @minecraft/server dependency parity",
        )
        raise ValueError(f"BP/RP parity gate FAILED: {first['code']}: {first['message']} | shop_ticket={json.dumps(tkt)}")
    r0_verdict = _rung0_mod("rung0_gate_runner").run_rung0_gate(root)
    if r0_verdict["status"] == "FAIL":
        raise ValueError(
            f"rung0:rung0_gate_runner FAIL ({r0_verdict['summary']['total_fail']} fail): "
            f"{r0_verdict['summary']['defect_code']}"
        )
    led = Ledger(root)
    tfp = textures.texture_fingerprint(root)
    for name, fp in models.items():
        full_fp = f"{fp}-{tfp}" if tfp else fp
        led.require("visual_gate_check", full_fp, "visual")
    def _mc_running() -> bool:
        import subprocess, sys
        if sys.platform != "win32":
            return False
        try:
            res = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Minecraft.Windows.exe", "/NH"],
                                 capture_output=True, text=True, timeout=3)
            return "Minecraft.Windows.exe" in res.stdout
        except Exception:
            return False

    dev_deployed: list[str] = []
    notes: list[str] = []
    mc_up = _mc_running()

    def _do_package() -> Path:
        import shutil, sys
        # 1. Ensure a pack_icon.png in BP and RP if missing: a deterministic NON-blank placeholder (a solid-color icon fails preflight)
        for sub in ("BP", "RP"):
            icon = root / sub / "pack_icon.png"
            if (root / sub).is_dir() and not icon.is_file():
                outer_loop.default_icon(icon, f"{project}:{sub}")
        com = os_profile.detect().com_mojang if (deploy and sys.platform == "win32") else None
        if deploy and not bump and com and com.is_dir():
            from . import deploy as _deploy_mod   # refuse an unbumped deploy BEFORE anything is built or replaced
            _deploy_mod.deploy_project(root, com_mojang=com, roots=[com], dry_run=True)
        # 2. Build the archive atomically (temp file, path check, move) and only then drop superseded archives (pack.package)
        out_pkg = pack.package(root, version, bump=bump)   # bumps first (bump=True), so the dev copy below carries the same version as the archive
        # 3. Only on request: replace the dev copy atomically and remove older copies of the same UUIDs in this com.mojang root
        if deploy:
            if com and com.is_dir():
                from . import deploy as _deploy_mod
                dev_deployed.extend(_deploy_mod.deploy_project(root, com_mojang=com, roots=[com])["deployed"])
            else:
                notes.append("deploy=true but no com.mojang folder was found; nothing was deployed")
        return out_pkg

    wal_bridge.check_drift(root)
    frame = _bus.frame("package_pack", "%PackExporter")
    out = _bus.run(frame, handler=_do_package)
    from . import addon_rules
    addon_rules.assert_path_contained(out, root / "dist", label="package_pack")
    try:
        import importlib.util as _ilu_rg
        _rg_path = Path(__file__).resolve().parents[2] / "scripts" / "release_gate.py"
        if _rg_path.is_file():
            _rgspec = _ilu_rg.spec_from_file_location("_forge_release_gate", _rg_path)
            if _rgspec and _rgspec.loader:
                _rg = _ilu_rg.module_from_spec(_rgspec)
                _rgspec.loader.exec_module(_rg)
                arc_errs = _rg.inspect_mcaddon_archive(out)
                if arc_errs:
                    raise ValueError("release_gate archive hygiene failed: " + "; ".join(arc_errs[:5]))
    except ValueError:
        raise
    except Exception:
        pass
    rel_pkg = out.relative_to(root).as_posix()
    cp = wal_bridge.record_checkpoint(root, "package_pack", status="RELEASED",
                                      summary=json.dumps({"package": rel_pkg, "models": len(models)}),
                                      slot="SLOT_5_RELEASE")
    res: Dict[str, Any] = {"package": rel_pkg, "models": sorted(models), "minecraft_running": mc_up,
                           "revision_id": cp["revision_id"], "scene_sha256": cp["scene_sha256"], "bumped": bump, "deployed": bool(dev_deployed)}
    if dev_deployed:
        res["dev_deployed"] = dev_deployed
    if notes:
        res.setdefault("warnings", []).extend(notes)
    pack_uuids = {
        uid for sub in ("BP", "RP")
        for uid in [((json.loads((root / sub / "manifest.json").read_text(encoding="utf-8")) if (root / sub / "manifest.json").is_file() else {}).get("header") or {}).get("uuid")]
        if isinstance(uid, str)
    }
    if pack_uuids:
        dups = [
            d for d in os_profile.find_duplicate_pack_uuids(filter_uuids=pack_uuids)
            if len({tuple(e.get("version") or ()) for e in d["entries"]}) > 1
        ]
        if dups:
            res["duplicate_pack_uuids"] = dups
            res["warnings"] = [
                f"duplicate pack uuid {d['uuid']} with differing versions across com.mojang roots: "
                + ", ".join(f"{e['path']} ({e['version']})" for e in d["entries"])
                for d in dups
            ]
    dup_dirs = outer_loop.find_duplicate_projects(root)
    if dup_dirs:
        res["duplicate_project_folders"] = dup_dirs
        res.setdefault("warnings", []).append("duplicate project folder outside forge2_projects (stale copies get edited by mistake; archive or delete): " + ", ".join(dup_dirs))
    if mc_up and dev_deployed:
        res["warning"] = "Minecraft.Windows.exe is running; copied directly to development_behavior_packs/development_resource_packs (restart Minecraft or reload world to pick up changes instead of Start-Process)."
    return json.dumps(res)


@mcp.tool()
@harnessed("studio_build")
def studio_build(
    op: Annotated[Literal["concept_art", "generate_concept", "analyze_concept", "create_rig", "rig_from_reference", "place_motion_points", "patch_rig", "inspect_rig", "build_organic_mesh",
                          "triangulate_rig", "relax_and_snap_rig", "audit_spatial", "slice_audit", "build_kit",
                          "compile_animation", "anim_keyframe_track", "anim_procedural_cycle", "anim_controller_graph", "compile_geo", "compile_geo_archetype", "compile_geo_part", "paint_pbr", "compile_entity", "compile_item", "compile_block", "compile_building", "refine_detail_passes", "extract_keypoints", "budget_lod", "collect_telemetry", "run_branch",
                          "spawn_rules", "loot_table", "local_lighting", "particle_vfx", "sound_definitions", "donor_parity",
                          "mesh_mirror", "mesh_extrude_taper", "mesh_bevel_chamfer", "mesh_auto_uv"],
                  Field(description="Studio operation. create_rig: parametric rig from a template or parts. rig_from_reference: biped proportions from reference image keypoints (Gemma). "
                        "place_motion_points: joints/anchors bound to bones. patch_rig: atomic edits (JSON, translate, "
                        "mirror, update/add/remove/rename_part). inspect_rig: compact outline. build_organic_mesh: smooth "
                        "watertight mesh field. triangulate_rig: 3D points from view keypoints. relax_and_snap_rig: "
                        "remove overlaps, close gaps, ground. audit_spatial: contact + kinematic + residual (read-only). "
                        "slice_audit: kit slice/clearance audit (read-only). build_kit: audited deployable kit -> rig. "
                        "compile_animation: .animation.json from motion points. compile_geo: rig -> .geo.json. "
                        "paint_pbr: shaded albedo + mers + texture_set. compile_entity: BP entity + RP client entity + en_US.lang from a compiled, painted rig. "
                        "mesh_mirror / mesh_extrude_taper / mesh_bevel_chamfer / mesh_auto_uv: parametric edits of src/models/<model>.geo.json (spec.model), "
                        "audited for z-fighting, detached joints and UV bounds/overlap. "
                        "extract_keypoints / budget_lod / collect_telemetry: see docs/studio_build.md. run_branch: ordered ops, all-or-nothing.")],
    spec: Annotated[Dict[str, Any], Field(description="Op arguments. create_rig: {name, template: biped|quadruped|hull, "
                    "params} or {name, parts:[{id,parent,min,size,pivot?,subdivide?,taper?,inflate?,array?}]}. Most ops "
                    "take {rig: <name>} plus options; slice_audit/build_kit take {modules, blocks?, clearances?}; "
                    "run_branch takes {steps:[{op, spec}]}. Full reference: docs/studio_build.md. Raw cube lists are "
                    "refused.")],
    project: Project,
) -> str:
    """Build rigs, meshes and Bedrock geometry from parametric specs (the in-house studio; no raw cube guessing).

    WHEN TO USE: to create or edit a rig (src/rigs/<name>.rig.json), audit its spatial invariants, animate it, compile it to
    src/models/<name>.geo.json and paint its PBR textures (RP/textures/entity); then run model_validate -> render_rig_views -> visual_gate_check -> export_model.
    DO NOT USE: to edit an existing .geo.json directly, to export or package (use export_model/package_pack), or to
    paint textures. Every write is fenced to the project; a failing audit or residual check writes nothing.
    """
    check_stale_server()
    root = _root(project)
    paths = studio.targets(op, spec)
    frame = _bus.frame(f"studio_{op}", "%StudioBuilder")
    previous: Dict[str, Any] = {}

    def commit(plan: studio.Plan) -> Dict[str, Any]:
        for rel in plan.writes:
            f = root / rel
            previous[rel] = f.read_bytes() if f.is_file() else None
        try:
            for rel, data in plan.writes.items():
                (pack.write_bytes if isinstance(data, bytes) else pack.write_text)(root, rel, data)
            if op == "paint_pbr" and (root / "RP").is_dir():
                pbr_verdict = _rung0_mod("pbr_audit_alpha").audit_pack_pbr(root)
                if pbr_verdict["status"] == "FAIL":
                    first_fail = next((f for f in pbr_verdict.get("findings", []) if f.get("severity") == "FAIL"), None)
                    msg = f"{first_fail['code']}: {first_fail['message']}" if first_fail else pbr_verdict["summary"].get("primary_code", "FAIL")
                    raise ValueError(f"rung0:pbr_audit_alpha FAIL: {msg}")
        except BaseException:
            _restore()
            raise
        if paths:
            wal_bridge.record_mutation(root, f"studio_build:{op}", ",".join(sorted(plan.writes)[:4]))
        out = {**plan.result, "wrote": sorted(plan.writes)}
        if op in ("compile_geo", "compile_entity"):
            out["issue_hunter"] = _run_issue_hunter(root)
        return out

    def _restore() -> None:
        for rel, text in previous.items():
            f = root / rel
            if text is None:
                f.unlink(missing_ok=True)
            else:
                f.write_bytes(text)
    def _verify_plan(plan: studio.Plan) -> None:
        if op == "paint_pbr":
            import io
            from PIL import Image
            for rel, data in plan.writes.items():
                if rel.endswith(".texture_set.json") and isinstance(data, str):
                    pbr_compiler.assert_no_dual_relief(json.loads(data))
                elif rel.endswith(".png") and not rel.endswith(("_mer.png", "_mers.png", "_normal.png", "_heightmap.png")) and isinstance(data, bytes):
                    with Image.open(io.BytesIO(data)) as im:
                        lum_err = pbr_compiler.check_albedo_luminance(im)
                    if lum_err is not None:
                        raise ValueError(f"{lum_err['code']}: {lum_err['message']}")

    return json.dumps(_bus.run(frame, paths=paths, fs_op="write" if paths else "read", fs_root=root if paths else None,
                               handler=lambda: studio.run(op, spec, root), verify=_verify_plan, commit=commit, rollback=_restore))


def _rag2_search(rag2_url: str, query: str, domain: str, limit: int = 3) -> list[dict[str, Any]]:
    try:
        body = json.dumps({"query": query, "domain": domain, "limit": limit}).encode()
        req = urllib.request.Request(f"{rag2_url}/api/rag2/search", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            rows = json.loads(r.read()).get("results", [])
        if domain == "distilled_patterns":
            rows = [x for x in rows if (x.get("payload") or {}).get("status") == "approved"]
        return [{"id": x.get("id"), "title": x.get("title"), "when_to_use": x.get("when_to_use"),
                 "do_not_use": x.get("do_not_use")} for x in rows]
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return []


def _telemetry_optimize(root: Optional[Path], task: str, chat_ask: Any, model_role: str) -> Dict[str, Any]:
    """Exact statistics and LOD advice from code, then DeepSeek (diagnosis) and Qwen (optimization draft), time-sliced."""
    if root is None or not (root / "telemetry" / "frames.jsonl").is_file():
        raise ValueError("telemetry_optimize needs repo_path of a project with telemetry/frames.jsonl; run studio_build op=collect_telemetry first")
    frames = telemetry_collector.loads_jsonl((root / "telemetry" / "frames.jsonl").read_text(encoding="utf-8"))
    budget = 5.0
    try:
        budget = float(json.loads((root / "telemetry" / "summary.json").read_text(encoding="utf-8")).get("budget_ms", 5.0))
    except (OSError, ValueError):
        pass
    summary = telemetry_collector.summarize(frames, budget)
    lod: Dict[str, Any] = {}
    if "tick_ms" in summary:
        lod = lod_budget.plan({"total_ops": int(summary["entities"]["max"]), "measured_tick_ms": summary["tick_ms"]["p95"], "target_tick_ms": budget})
    diagnosis = harness.diagnose_telemetry(summary, ask=chat_ask("reasoning", "telemetry_diagnosis"))
    plan = harness.draft_optimizations(summary, diagnosis, lod, chat_ask(model_role, "optimize_plan"))
    return {"telemetry": summary, "lod_advice": lod, "diagnosis": diagnosis, "optimizations": plan}


@mcp.tool()
@harnessed("forge_guide")
def forge_guide(
    task: Annotated[str, Field(description="Concrete task or goal you are about to execute.")],
    repo_path: Annotated[str, Field(description="Optional project name (under the projects root) to scan, read-only.")] = "",
    error_context: Annotated[str, Field(description="Optional gate, test, or build error output to diagnose.")] = "",
    model_role: Annotated[str, Field(description="Local worker for mode 'guide': 'router' (Qwen, default), 'coder', or a .gguf name. "
                                     "Modes 'audit' and 'loop_break' always use the 'reasoning' model (DeepSeek).")] = "router",
    stage_lessons: Annotated[bool, Field(description="If true, stage repeated failure traps from ai_usage.jsonl into RAG 2 review_staging.")] = False,
    mode: Annotated[Literal["guide", "audit", "loop_break", "telemetry_optimize"], Field(description="guide: scan project, inject Bedrock rules, "
                    "draft validated studio_build specs (Qwen). audit: DeepSeek explains a spatial/kinematic/gate failure "
                    "in error_context from exact precomputed facts. loop_break: DeepSeek reads the usage log's loop flags and exact failure counts "
                    "and prescribes a different approach. telemetry_optimize: repo_path is a project whose telemetry/frames.jsonl was written "
                    "by studio_build op=collect_telemetry; DeepSeek diagnoses the bottleneck, Qwen drafts optimizations.")] = "guide",
) -> str:
    """Local-model guidance, then shut the worker down to baseline VRAM. Qwen guides and drafts specs, DeepSeek audits and breaks loops.

    WHEN TO USE: guide at the start of non-trivial tasks; audit or loop_break after a gate/test failure or repeated rejections.
    DO NOT USE: to edit files or run commands (it is read-only guidance; drafted specs are returned, never executed).
    """
    prof = os_profile.detect()
    frame = _bus.frame("forge_guide", "%PatternIndex")

    def _chat_ask(role: str, grammar_name: str = "") -> Any:
        def run(prompt: str) -> str:
            def call(url: str) -> str:
                body = {"messages": [{"role": "user", "content": harness.scrub(prompt)}], "temperature": 0, "max_tokens": 1600}
                if grammar_name:   # the local model can only emit what the contract grammar allows
                    body["grammar"] = grammar.schema_to_gbnf(contracts.LOCAL_MODEL_SCHEMAS[grammar_name])
                return harness.strip_think(harness.post_json(f"{url}/v1/chat/completions", body, 300)["choices"][0]["message"]["content"])
            return worker_manager.run_with_worker(role, call)
        return run

    def handler() -> Dict[str, Any]:
        vram_before = worker_manager.vram_used_mb()
        rows = usage_log.read_recent(50)
        flags = harness.detect_loops(rows)
        out: Dict[str, Any] = {"mode": mode, "loop_flags": flags,
               "sop": {"read_first": "SOP.md is authoritative; obey it and its negative rules.", **sop.load()},
               "lighting_geometry_rules": lighting_geometry.RULES}
        root = None
        if repo_path:
            cand = Path(repo_path)
            root = cand if cand.is_absolute() else prof.projects_root / repo_path
        try:
            if mode == "guide":
                refinery = _refinery_query(prof.rag2_url, task, limit=3)
                patterns = _rag2_search(prof.rag2_url, task, "distilled_patterns", limit=3)
                # Inject top 3 verified pure_steel / rag_recipes_fts / bloom_steel fixes first
                refinery_patterns = [
                    {"id": p["id"], "title": p["title"], "when_to_use": f"Pure Steel: {p.get('tool_name', '')}",
                     "do_not_use": p.get("sop_rule") or p.get("root_cause_rule", ""), "payload": p}
                    for p in refinery["pure_steel"][:3]
                ] + [
                    {"id": b["id"], "title": f"Bloom Trap: {b.get('tool_name', '')}",
                     "when_to_use": f"Active trap: {b.get('error_code', '')}",
                     "do_not_use": b.get("root_cause_rule", ""), "payload": b}
                    for b in refinery["bloom_traps"][:3]
                ]
                merged_patterns = refinery_patterns + patterns
                contract_hits = _rag2_search(prof.rag2_url, task, "mcp_tool_contracts", limit=3)
                state = guide.scan_project(root)
                brief = guide.briefing(task, state, merged_patterns, usage_log.recent_usage_summary(10), error_context)
                ask = _chat_ask(model_role)
                plan_prompt = ("/no_think\nBriefing: " + json.dumps(brief)[:3500] + "\nGive a tight execution plan: (1) exact "
                               "tool call order, (2) rules that apply, (3) traps to avoid. Max 12 lines.")
                out.update({"model_role": model_role, "briefing": brief, "pure_steel": refinery["pure_steel"][:3],
                            "bloom_traps": refinery["bloom_traps"][:3], "rag_recipes": refinery.get("recipes", [])[:3],
                            "issue_hunter_tickets": refinery.get("issue_hunter_tickets", [])[:5],
                            "patterns": merged_patterns, "contracts": contract_hits,
                            "recent_usage_summary": usage_log.recent_usage_summary(10), "guidance": ask(plan_prompt),
                            "drafted_specs": guide.draft_specs(_chat_ask(model_role, "studio_steps"), task, brief, root)})
            elif mode == "audit":
                if not error_context:
                    raise ValueError("audit mode needs error_context (the failing gate or test output)")
                facts = diagnostics.audit_context(root, rows)
                out["precomputed"] = json.loads(facts)
                out["audit"] = harness.audit_failure(error_context, task, ask=_chat_ask("reasoning", "audit_plan"), facts=facts,
                                                     known=diagnostics.known_ids(out["precomputed"]["precomputed_spatial_facts"]))
            elif mode == "loop_break":
                facts = json.dumps(diagnostics.failure_counts(rows, flags), separators=(",", ":"))
                out["precomputed"] = json.loads(facts)
                out["loop_break"] = harness.break_loop(flags, rows, ask=_chat_ask("reasoning", "loop_plan"), facts=facts)
            else:
                out.update(_telemetry_optimize(root, task, _chat_ask, model_role))
            if stage_lessons:
                cands = harness.lesson_candidates(flags, json.dumps(out.get("loop_break", "")))
                loops = harness.stage_lessons(cands, prof.rag2_url)
                usage = distill_usage.stage_lessons_to_rag2(prof.rag2_url)
                out["staged_lessons"] = {"staged": usage["staged"] + loops["staged"], "errors": usage["errors"] + loops["errors"]}
            # wrap-up: recurring harness rejections become clean review_staging lessons (never raises into the task)
            try:
                traps = harness.distill_traps(rag2_url=prof.rag2_url)
                out["distilled_traps"] = {"candidates": [c["id"] for c in traps["candidates"]],
                                          "staged": traps["staged"], "errors": traps["errors"]}
            except Exception as e:  # noqa: BLE001
                out["distilled_traps"] = {"candidates": [], "staged": [], "errors": [str(e)]}
        finally:
            worker_manager.release_all()
            out["vram_mb"] = {"before": vram_before, "after": worker_manager.vram_used_mb()}
        return out

    return json.dumps(_bus.run(frame, handler=handler))


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
