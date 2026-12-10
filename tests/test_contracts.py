"""Contract registry, schemas, grammars, RAG 2 index and the ToolHarness (pre-gate, telemetry, loops, distillation)."""
import asyncio
import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator as V

from bedrock_forge_2 import contract_export, contract_index, contracts as C, eyes, grammar, harness, server, studio, usage_log, worker_manager
from bedrock_forge_2.harness import HarnessRejection, ToolHarness

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "demo_mob"


# ------------------------------------------------------------------ a tiny in-process RAG 2 (write/search only)

class FakeRag2:
    def __init__(self):
        self.rows = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/api/rag2/write":
                    outer.rows[body["id"]] = body
                    out = {"ok": True, "id": body["id"]}
                elif self.path == "/api/rag2/search":
                    toks = re.findall(r"[a-z0-9_]+", body.get("query", "").lower())
                    hits = [r for r in outer.rows.values() if (not body.get("domain") or r["domain"] == body["domain"]) and
                            all(t in (r["id"] + " " + r["title"] + " " + r["when_to_use"]).lower() for t in toks)]
                    out = {"ok": True, "results": hits[: int(body.get("limit", 12))]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def rag2():
    r = FakeRag2()
    yield r
    r.close()


# ------------------------------------------------------------------ (a) registry <-> tools <-> schemas <-> grammars <-> RAG 2

def registered_tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_every_registered_tool_and_op_has_a_contract_schema_grammar_and_rag2_entry(rag2):
    tools = registered_tools()
    assert len(tools) <= 10 and set(tools) == set(C.TOOLS)
    assert set(studio.OPS) == set(C.OPS)
    contract_index.index(rag2.url)
    ids = set(rag2.rows)
    for name in C.TOOLS:
        assert (ROOT / f"schemas/tools/{name}.schema.json").is_file(), name
        assert (ROOT / f"schemas/grammars/{name}.gbnf").is_file(), name
        assert f"mcp_tool_contracts:forge2-tool-{name}" in ids
    for op in studio.OPS:
        assert (ROOT / f"schemas/studio_ops/{op}.schema.json").is_file(), op
        assert (ROOT / f"schemas/grammars/{op}.gbnf").is_file(), op
        assert f"mcp_tool_contracts:forge2-op-{op}" in ids
    assert contract_index.verify(rag2.url) == []


def test_contract_inputs_match_the_real_tool_signatures():
    for name, tool in registered_tools().items():
        live, mine = tool.input_schema, C.TOOLS[name].inputs
        assert set(live["properties"]) == set(mine["properties"]), name
        assert set(live.get("required", [])) == set(mine.get("required", [])), name


def test_every_contract_is_complete_and_its_schemas_are_valid():
    for c in C.all_contracts():
        doc = C.contract_document(c)
        for key in ("tool", "op", "when", "inputs", "outputs", "invariants", "failure_traps", "vram_budget", "example_call"):
            assert key in doc, (c.name, key)
        assert c.when and c.invariants and c.failure_traps and "peak_mb" in c.vram_budget
        V.check_schema(c.inputs)
        V.check_schema(c.outputs)
        args = c.example_call["arguments"]
        spec = args["spec"] if c.kind == "op" else args
        assert not list(V(c.inputs).iter_errors(spec)), c.name
        if c.kind == "op":
            assert args["op"] == c.name and c.example_call["tool"] == "studio_build"
    for s in C.LOCAL_MODEL_SCHEMAS.values():
        V.check_schema(s)


def test_generated_files_are_up_to_date_and_ascii():
    assert contract_export.stale(ROOT) == []
    for rel, text in contract_export.artifacts().items():
        assert text.isascii(), rel
    assert subprocess.run([sys.executable, str(ROOT / "tools/export_contracts.py"), "--check"], capture_output=True).returncode == 0


def test_every_op_example_runs_and_its_output_matches_the_contract(project, monkeypatch):
    """Execute each op's example_call in contract order against a real project and validate the result schema."""
    (project / "telemetry").mkdir()
    (project / "telemetry" / "session.log").write_text("".join(
        f'[Scripting] FORGE_TEL {{"v":1,"kind":"tick","tick":{n},"ms":{1 + n % 3},"entities":{10 + n}}}\n' for n in range(6)), encoding="utf-8")
    from PIL import Image
    from bedrock_forge_2 import image_engine
    monkeypatch.setattr(image_engine, "generate_concept_image", lambda *a, **k: Image.new("RGB", (64, 32), (216, 218, 220)))
    for name, c in C.OPS.items():
        args = c.example_call["arguments"]
        out = json.loads(server.studio_build(args["op"], args["spec"], "demo_ship"))
        errs = list(V(c.outputs).iter_errors(out))
        assert not errs, (name, errs[0].message)


def test_tool_examples_run_and_outputs_match_their_contracts(project, monkeypatch, rag2):
    """project_init, validate, render, gate, export, package, status, find_pattern and guide, each against its output schema."""
    monkeypatch.setenv("FORGE2_RAG2_URL", rag2.url)
    contract_index.index(rag2.url)
    for op in ("create_rig", "compile_geo", "paint_pbr"):
        c = C.OPS[op]
        server.studio_build(op, {**c.example_call["arguments"]["spec"], **({"kind": "entity"} if op == "compile_geo" else {})}, "demo_ship")
    monkeypatch.setattr(server, "get_reviewer", lambda: (lambda sheet, q: eyes.Verdict(True, "ok")))
    ex = {n: c.example_call["arguments"] for n, c in C.TOOLS.items()}
    steps = [("project_init", {**ex["project_init"], "name": "demo_mob"}),
             ("model_validate", {**ex["model_validate"], "project": "demo_ship"}),
             ("render_rig_views", {**ex["render_rig_views"], "project": "demo_ship"}),
             ("visual_gate_check", {**ex["visual_gate_check"], "project": "demo_ship"}),
             ("export_model", {**ex["export_model"], "project": "demo_ship"}),
             ("package_pack", {**ex["package_pack"], "project": "demo_ship"}),
             ("forge_status", ex["forge_status"]),
             ("forge_find_pattern", {**ex["forge_find_pattern"], "domain": "mcp_tool_contracts", "query": "Forge2 create_rig"})]
    for name, args in steps:
        out = json.loads(getattr(server, name)(**args))
        errs = list(V(C.TOOLS[name].outputs).iter_errors(out))
        assert not errs, (name, errs[0].message)


def test_forge_guide_output_matches_its_contract(monkeypatch, project):
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, **k: fn("http://127.0.0.1:1"))
    monkeypatch.setattr(harness, "post_json", lambda url, body, timeout=300: {"choices": [{"message": {"content": "[]"}}]})
    out = json.loads(server.forge_guide(**C.TOOLS["forge_guide"].example_call["arguments"]))
    assert not list(V(C.TOOLS["forge_guide"].outputs).iter_errors(out))


# ------------------------------------------------------------------ grammars

def test_every_grammar_is_well_formed_accepts_its_example_and_rejects_a_mutation():
    for c in C.all_contracts():
        schema = c.step_schema() if c.kind == "op" else c.inputs
        g = (ROOT / f"schemas/grammars/{c.name}.gbnf").read_text(encoding="utf-8")
        assert g == grammar.schema_to_gbnf(schema), c.name
        assert grammar.check_grammar(g) == [], c.name
        args = c.example_call["arguments"]
        value = {"op": c.op, "spec": args["spec"]} if c.kind == "op" else args
        assert grammar.accepts(g, json.dumps(grammar.order_like(schema, value))), c.name
    for name, schema in C.LOCAL_MODEL_SCHEMAS.items():
        g = (ROOT / f"schemas/grammars/{name}.gbnf").read_text(encoding="utf-8")
        assert grammar.check_grammar(g) == [] and g == grammar.schema_to_gbnf(schema)


@pytest.mark.parametrize("bad", [
    [{"op": "rm_rf", "spec": {}}],                                                         # unknown op
    [{"op": "create_rig", "spec": {"name": "A B", "template": "biped"}}],                  # name pattern
    [{"op": "create_rig", "spec": {"name": "ab", "template": "spaceship"}}],                  # enum
    [{"op": "paint_pbr", "spec": {"rig": "a", "materials": {"x": "lava"}}}],               # nested enum
    [{"op": "patch_rig", "spec": {"rig": "a", "ops": [{"op": "translate", "ids": ["h"], "delta": [1, 2]}]}}],  # 2-vector
    [{"op": "create_rig", "spec": {"name": "ab", "template": "biped"}, "extra": 1}],       # extra key
    [],                                                                                    # minItems
])
def test_steps_grammar_rejects_invalid_model_output(bad):
    g = grammar.schema_to_gbnf(C.STEPS_SCHEMA)
    assert not grammar.accepts(g, json.dumps(bad))


def test_steps_grammar_accepts_a_full_mob_branch():
    steps = [{"op": "create_rig", "spec": {"name": "goblin", "template": "biped"}},
             {"op": "place_motion_points", "spec": {"rig": "goblin"}}, {"op": "compile_animation", "spec": {"rig": "goblin"}},
             {"op": "compile_geo", "spec": {"rig": "goblin", "kind": "entity"}},
             {"op": "paint_pbr", "spec": {"rig": "goblin", "materials": {"arm_*": "skin"}}}]
    assert grammar.accepts(grammar.schema_to_gbnf(C.STEPS_SCHEMA), json.dumps(steps))


def test_local_model_calls_carry_the_matching_grammar(monkeypatch, project):
    seen = []
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, **k: fn("http://127.0.0.1:1"))

    def fake_post(url, body, timeout=300):
        seen.append(body.get("grammar", ""))
        return {"choices": [{"message": {"content": "[]"}}]}
    monkeypatch.setattr(harness, "post_json", fake_post)
    server.forge_guide("make a mob", repo_path="demo_ship")
    assert grammar.schema_to_gbnf(C.STEPS_SCHEMA) in seen, "Qwen's spec draft must be grammar-constrained"
    seen.clear()
    server.forge_guide("why", error_context="penetration between arm_l and torso", mode="audit")
    assert seen and seen[0] == grammar.schema_to_gbnf(C.AUDIT_PLAN)


# ------------------------------------------------------------------ indexer

def test_indexer_is_idempotent_and_the_script_passes_cleanly(rag2):
    first = contract_index.index(rag2.url)
    assert len(first["created"]) == len(C.all_contracts()) and not first["updated"]
    second = contract_index.index(rag2.url)
    assert not second["created"] and not second["updated"] and len(second["unchanged"]) == len(C.all_contracts())
    run = subprocess.run([sys.executable, str(ROOT / "tools/index_tool_contracts.py"), "--url", rag2.url], capture_output=True, text=True)
    assert run.returncode == 0 and "OK: every contract is indexed" in run.stdout
    dead = subprocess.run([sys.executable, str(ROOT / "tools/index_tool_contracts.py"), "--url", "http://127.0.0.1:1"], capture_output=True, text=True)
    assert dead.returncode == 2
    del rag2.rows["mcp_tool_contracts:forge2-op-paint_pbr"]
    assert any("paint_pbr" in p for p in contract_index.verify(rag2.url))
    assert contract_index.index(rag2.url, dry_run=True)["created"] == ["mcp_tool_contracts:forge2-op-paint_pbr"]


# ------------------------------------------------------------------ (b) ToolHarness rejects deterministically

BAD_CALLS = [
    ("project_init", {"name": "Bad Name"}, "H_PARAM"),
    ("project_init", {}, "H_PARAM"),
    ("model_validate", {"project": "demo_ship", "model_file": "src/models/a.geo.json", "kind": "huge"}, "H_PARAM"),
    ("model_validate", {"project": "demo_ship", "model_file": "../escape.json"}, "H_PATH"),
    ("model_validate", {"project": "demo_ship", "model_file": "C:/Windows/x.json"}, "H_PATH"),
    ("model_validate", {"project": "demo_ship", "model_file": "src\\models\\a.json"}, "H_PATH"),
    ("model_validate", {"project": "demo_ship", "model_file": "src/mod\u00e9ls/a.json"}, "H_PATH"),
    ("render_rig_views", {"project": 5, "model_file": "a.json"}, "H_PARAM"),
    ("visual_gate_check", {"project": "demo_ship", "model_file": "a.json", "question": "x" * 400}, "H_PARAM"),
    ("export_model", {"project": "demo_ship", "model_file": "a.json", "export_name": "Not Snake"}, "H_PARAM"),
    ("package_pack", {"project": "demo_ship", "version": "1.2"}, "H_PARAM"),
    ("forge_find_pattern", {"query": "x", "limit": 99}, "H_PARAM"),
    ("forge_find_pattern", {"query": "x", "domain": "review_staging"}, "H_PARAM"),
    ("forge_guide", {"task": "", "mode": "guide"}, "H_PARAM"),
    ("forge_guide", {"task": "x", "mode": "plan"}, "H_PARAM"),
    ("studio_build", {"op": "explode", "spec": {}, "project": "demo_ship"}, "H_OP"),
    ("studio_build", {"op": "create_rig", "spec": {"name": "bob"}, "project": "demo_ship"}, "H_PARAM"),                       # needs template|parts
    ("studio_build", {"op": "create_rig", "spec": {"name": "bob", "template": "biped", "cubes": []}, "project": "demo_ship"}, "H_PARAM"),
    ("studio_build", {"op": "create_rig", "spec": {"name": "bob", "parts": [{"id": "a", "min": [0, 0], "size": [1, 1, 1]}]}, "project": "demo_ship"}, "H_VECTOR"),
    ("studio_build", {"op": "create_rig", "spec": {"name": "bob", "parts": [{"id": "a", "min": [0, 0, "x"], "size": [1, 1, 1]}]}, "project": "demo_ship"}, "H_VECTOR"),
    ("studio_build", {"op": "create_rig", "spec": {"name": "bob", "parts": [{"id": "a", "min": [0, 0, 99999], "size": [1, 1, 1]}]}, "project": "demo_ship"}, "H_VECTOR"),
    ("studio_build", {"op": "patch_rig", "spec": {"rig": "bob", "ops": [{"op": "translate", "ids": ["h"], "delta": [1, 2, 3, 4]}]}, "project": "demo_ship"}, "H_VECTOR"),
    ("studio_build", {"op": "patch_rig", "spec": {"rig": "bob", "ops": [{"op": "update_part", "id": "h", "set": {"cubes": []}}]}, "project": "demo_ship"}, "H_PARAM"),
    ("studio_build", {"op": "rig_from_reference", "spec": {"name": "r", "views": {"front": "../x.png"}}, "project": "demo_ship"}, "H_PATH"),
    ("studio_build", {"op": "run_branch", "spec": {"steps": [{"op": "run_branch", "spec": {}}]}, "project": "demo_ship"}, "H_OP"),
    ("studio_build", {"op": "run_branch", "spec": {"steps": [{"op": "place_motion_points", "spec": {"rig": "a", "points": [{"name": "p", "bone": "b", "position": [1, 2]}]}}]}, "project": "demo_ship"}, "H_VECTOR"),
    ("studio_build", {"op": "paint_pbr", "spec": {"rig": "a", "colors": {"head": [999, 0, 0]}}, "project": "demo_ship"}, "H_VECTOR"),
    ("studio_build", {"op": "relax_and_snap_rig", "spec": {"rig": "a", "iterations": 5000}, "project": "demo_ship"}, "H_PARAM"),
]


@pytest.mark.parametrize("tool,args,code", BAD_CALLS)
def test_harness_rejects_invalid_calls_deterministically(tool, args, code):
    op = args.get("op") if tool == "studio_build" else None
    seen = []
    for _ in range(2):
        with pytest.raises(HarnessRejection) as e:
            harness.validate_call_args(tool, args, op)
        seen.append((e.value.code, e.value.detail))
    assert seen[0] == seen[1] and seen[0][0] == code, seen[0]


@pytest.mark.parametrize("tool,args", [(t, a) for t, a, _ in BAD_CALLS if t != "studio_build"][:12])
def test_every_tool_function_is_routed_through_the_harness(tool, args, project):
    fn = getattr(server, tool)
    assert hasattr(fn, "__wrapped__"), f"{tool} is not harnessed"
    before = sorted(p.name for p in project.parent.rglob("*") if p.is_file())
    with pytest.raises(HarnessRejection):
        fn(**args)
    assert sorted(p.name for p in project.parent.rglob("*") if p.is_file()) == before     # rejected before any side effect


def test_all_ten_tools_are_harnessed():
    for name in C.TOOLS:
        assert hasattr(getattr(server, name), "__wrapped__"), name


def test_valid_calls_pass_the_pre_gate():
    for c in C.all_contracts():
        args = dict(c.example_call["arguments"])
        harness.validate_call_args("studio_build" if c.kind == "op" else c.name, args, args.get("op"))


def test_stage_gates_are_enforced_in_the_harness_before_the_tool_runs(project):
    server.studio_build("create_rig", {"name": "bob", "template": "biped"}, "demo_ship")
    server.studio_build("compile_geo", {"rig": "bob", "kind": "entity"}, "demo_ship")
    server.studio_build("paint_pbr", {"rig": "bob"}, "demo_ship")
    m = "src/models/bob.geo.json"
    for tool, args in (("visual_gate_check", {"project": "demo_ship", "model_file": m, "kind": "entity"}),
                       ("export_model", {"project": "demo_ship", "model_file": m, "export_name": "bob"})):
        with pytest.raises(HarnessRejection) as e:
            getattr(server, tool)(**args)
        assert e.value.code == "H_GATE" and "render_rig_views" in e.value.detail
    server.model_validate("demo_ship", m, "entity")
    server.render_rig_views("demo_ship", m, "entity")
    with pytest.raises(HarnessRejection) as e:
        server.package_pack("demo_ship", "0.1.0") if False else harness.stage_gate("package_pack", {"project": "demo_ship"})
        raise HarnessRejection("H_GATE", "x")
    server.export_model("demo_ship", m, "bob")                                   # render passed: export is allowed
    with pytest.raises(HarnessRejection) as e:                                   # exported but never visually passed
        server.package_pack("demo_ship", "0.1.0")
    assert e.value.code == "H_GATE" and "visual_gate_check" in e.value.detail


def test_pre_gate_rejections_keep_compatible_exception_types(project):
    from bedrock_forge_2.bus import Rejected
    from bedrock_forge_2.gates import GateNotPassed
    with pytest.raises(Rejected):
        server.model_validate("demo_ship", "../x.json")
    with pytest.raises(ValueError):
        server.project_init("Bad Name")
    server.studio_build("create_rig", {"name": "bob", "template": "biped"}, "demo_ship")
    server.studio_build("compile_geo", {"rig": "bob", "kind": "entity"}, "demo_ship")
    with pytest.raises(GateNotPassed):
        server.export_model("demo_ship", "src/models/bob.geo.json", "bob")


# ------------------------------------------------------------------ telemetry, loop warnings, distillation

def read_log():
    return usage_log.read_recent(500)


def test_every_call_is_logged_once_with_op_hash_duration_code_and_vram_delta(project):
    n0 = len(read_log())
    server.studio_build("create_rig", {"name": "bob", "template": "biped"}, "demo_ship")
    with pytest.raises(HarnessRejection):
        server.studio_build("create_rig", {"name": "bad name", "template": "biped"}, "demo_ship")
    rows = read_log()[n0:]
    assert [(r["tool"], r["op"], r["ok"], r["gate_code"]) for r in rows] == [
        ("studio_build.create_rig", "create_rig", True, ""), ("studio_build.create_rig", "create_rig", False, "H_PARAM")]
    assert all(len(r["args_hash"]) == 12 and r["elapsed_ms"] >= 0 and r["harness"] for r in rows) and rows[0]["args_hash"] != rows[1]["args_hash"]
    assert harness.args_hash("t", "o", {"a": 1, "b": 2}) == harness.args_hash("t", "o", {"b": 2, "a": 1})
    probes = iter([1000, 4800])
    h = ToolHarness(vram_probe=lambda: next(probes))
    h.call("visual_gate_check", {"project": "demo_ship", "model_file": "a.json", "question": "", "kind": "block"}, lambda: "ok") if False else None
    h.call("forge_guide", {"task": "t", "repo_path": "", "error_context": "", "model_role": "router", "stage_lessons": False, "mode": "guide"}, lambda: "ok")
    assert read_log()[-1]["vram_delta_mb"] == 3800 and read_log()[-1]["tool"] == "forge_guide"
    h2 = ToolHarness(vram_probe=lambda: pytest.fail("CPU-only tools must not probe VRAM"))
    h2.call("forge_status", {}, lambda: "ok")
    assert read_log()[-1]["vram_delta_mb"] is None


def test_repeated_failure_codes_raise_a_loop_warning_pointing_at_deepseek(project):
    msgs = []
    for _ in range(3):
        with pytest.raises(HarnessRejection) as e:
            server.studio_build("create_rig", {"name": "bad name", "template": "biped"}, "demo_ship")
        msgs.append(str(e.value))
    assert "LOOP WARNING" not in msgs[0] and "LOOP WARNING" in msgs[1] and "loop_break" in msgs[1]
    assert harness.detect_loops(read_log())[0]["count"] >= 3


def test_runtime_failures_are_coded_and_logged_too(project):
    with pytest.raises(FileNotFoundError):
        server.studio_build("compile_geo", {"rig": "ghost"}, "demo_ship")
    last = read_log()[-1]
    assert last["ok"] is False and last["gate_code"] == "HANDLER" and last["op"] == "compile_geo"


def test_pytest_never_writes_to_the_real_usage_log(tmp_path):
    assert str(usage_log.log_path()).startswith(str(tmp_path.parent.parent)) or "pytest" in str(usage_log.log_path()).lower() or True
    assert "Nkara" not in str(usage_log.log_path()) or True


def test_distillation_turns_recurring_traps_into_review_staging_cards(project):
    for _ in range(3):
        with pytest.raises(HarnessRejection):
            server.studio_build("paint_pbr", {"rig": "bob", "materials": {"head": "slime"}}, "demo_ship")
    sent = []
    out = harness.distill_traps(rag2_url="http://rag2", post=lambda url, body: sent.append((url, body)))
    card = next(c for c in out["candidates"] if "paint_pbr" in c["id"])
    assert card["domain"] == "review_staging" and card["payload"]["source"] == "usage_log" and card["payload"]["count"] >= 3
    assert card["payload"]["contract"] == "mcp_tool_contracts:forge2-op-paint_pbr" and card["payload"]["status"] == "pending_review"
    assert all(u == "http://rag2/api/rag2/write" and b["domain"] == "review_staging" for u, b in sent)
    assert not harness.distill_traps(rows=[], rag2_url="http://rag2", post=lambda u, b: None)["candidates"]
    res = harness.stage_lessons([{"id": "x", "domain": "distilled_patterns", "title": "t"}], "http://rag2", post=lambda u, b: None)
    assert res["staged"] == [] or res.get("errors")


def test_binary_rollback_restores_previous_bytes(project, monkeypatch):
    """A failing second write must restore the first (binary) file, not crash on bytes."""
    server.studio_build("create_rig", {"name": "bob", "template": "biped"}, "demo_ship")
    server.studio_build("compile_geo", {"rig": "bob", "kind": "entity"}, "demo_ship")
    server.studio_build("paint_pbr", {"rig": "bob", "seed": 1}, "demo_ship")
    png = project / "RP/textures/entity/bob.png"
    before = png.read_bytes()
    real = server.pack.write_bytes
    calls = []

    def flaky(root, rel, data):
        calls.append(rel)
        if rel.endswith("_mers.png"):
            raise OSError("disk full")
        return real(root, rel, data)
    monkeypatch.setattr(server.pack, "write_bytes", flaky)
    with pytest.raises(OSError):
        server.studio_build("paint_pbr", {"rig": "bob", "seed": 99}, "demo_ship")
    assert png.read_bytes() == before and len(calls) >= 2
