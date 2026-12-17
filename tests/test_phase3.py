"""Phase 2 polish (precomputed DeepSeek context, keypoint extraction, HF image backend, detail floor) and Phase 3
(tick budget / LOD, telemetry collector, telemetry_optimize)."""
import json
import threading
import time

import pytest
from PIL import Image

from bedrock_forge_2 import (contracts as C, diagnostics, harness, image_engine, lod_budget, paint, quality, server, studio,
                             telemetry_collector as tc, worker_manager)
from bedrock_forge_2.bus import Bus

KP = {"front": {"head_top": [0.5, 0.05, 2], "chin": [0.5, 0.2, 2], "shoulder": [0.5, 0.25, 2],
                "hip": [0.5, 0.55, 2], "wrist": [0.4, 0.55, 2], "foot": [0.5, 0.95, 2]}}


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def tel_lines(n=12, ms=lambda i: 2.0 + (i % 4), ents=lambda i: 20 + 5 * i):
    return "".join(f'[Scripting][warning]-FORGE_TEL {json.dumps({"v": 1, "kind": "tick", "tick": i, "ms": ms(i), "entities": ents(i)})}\n'
                   for i in range(n))


# ------------------------------------------------------------------ lod_budget (RAG 2 cards tick_budget, tier_for)

def test_tick_budget_card_cases():
    b = lod_budget.tick_budget(1000, None, 50, 0.25, 0.05)
    assert b["ops_per_tick"] == 250 and b["ticks"] == 4 and b["ok"] and b["seconds"] == 0.2
    assert lod_budget.tick_budget(1000, 100, 50, 0.25, 0.05)["ticks"] == 10
    assert lod_budget.tick_budget(1000, 1000, 50, 0.25, 0.05)["ok"] is False        # asked for more than the share allows
    assert lod_budget.tick_budget(0)["ticks"] == 0                                  # total_ops == 0
    assert lod_budget.tick_budget(10, None, 1, 0.01, 5.0)["ops_per_tick"] == 1      # never below 1
    with pytest.raises(lod_budget.BudgetError, match="ms_per_op"):
        lod_budget.tick_budget(10, ms_per_op=0)                                      # division-by-zero trap
    for bad in ({"total_ops": -1}, {"total_ops": 5, "share": 0}, {"total_ops": 5, "tick_ms": 0}, {"total_ops": 5, "per_tick": 0}):
        with pytest.raises(lod_budget.BudgetError):
            lod_budget.tick_budget(**bad)


def test_tier_for_hysteresis_and_traps():
    tiers = [{"tier": 0, "max_distance": 16}, {"tier": 1, "max_distance": 48}]
    assert lod_budget.tier_for(10, -1, tiers, 2) == 0
    assert lod_budget.tier_for(17, 0, tiers, 2) == 0         # inside the widened band: stay
    assert lod_budget.tier_for(19, 0, tiers, 2) == 1         # outside it: move
    assert lod_budget.tier_for(15, 1, tiers, 2) == 1         # tier 1 band 16..48 widened by 2 -> 14..50: stay
    assert lod_budget.tier_for(13, 1, tiers, 2) == 0         # below 14: leave it
    assert lod_budget.tier_for(999, -1, tiers, 0) == 1       # beyond everything: coarsest
    for bad in (dict(tiers=[], current=0), dict(tiers=[{"tier": 0}], current=0), dict(tiers=tiers, current="x"), dict(tiers=tiers, current=0, hysteresis=-1)):
        with pytest.raises(lod_budget.BudgetError):
            lod_budget.tier_for(5, bad.pop("current"), bad.pop("tiers"), **bad)


def test_budget_lod_op_with_rig_tiers_and_adaptive_share(project):
    sb("demo_ship", "create_rig", {"name": "bob", "template": "biped"})
    out = sb("demo_ship", "budget_lod", {"rig": "bob", "distances": [4, 20, 60, 18], "hysteresis": 2, "measured_tick_ms": 10, "target_tick_ms": 5})
    assert out["total_ops"] > 0 and out["budget"]["ok"] and out["wrote"] == []
    assert [t["tier"] for t in out["tiers"]] == [0, 1, 2, 1]
    assert out["adaptive"]["recommended_share"] == 0.125
    with pytest.raises(Exception):
        sb("demo_ship", "budget_lod", {})
    with pytest.raises(Exception):
        sb("demo_ship", "budget_lod", {"total_ops": 5, "ms_per_op": 0})


# ------------------------------------------------------------------ telemetry collector

def test_normalize_rejects_malformed_records():
    ok = {"v": 1, "kind": "tick", "tick": 5, "ms": 3.5, "entities": 12}
    assert tc.normalize(ok) == {"kind": "tick", "tick": 5, "ms": 3.5, "wall_tick_ms": 3.5, "entities": 12}
    for bad in ({**ok, "ms": -1}, {**ok, "ms": float("nan")}, {**ok, "tick": True}, {**ok, "kind": "boom"}, {**ok, "v": 2},
                {**ok, "entities": 1.5}, {"v": 1, "kind": "ai_state", "tick": 1, "entity": "Zombie!", "from": "a", "to": "b"},
                {"v": 1, "kind": "friction", "tick": 1, "signal": "nope"}, "text", None):
        assert tc.normalize(bad) is None, bad
    assert tc.normalize({"v": 1, "kind": "ai_state", "tick": 1, "entity": "t:sentinel", "from": "idle", "to": "chase"})["to"] == "chase"
    assert tc.normalize({"v": 1, "kind": "friction", "tick": 1, "signal": "death", "player": "steve"})["value"] == 1.0


def test_ingest_live_telemetry_summary_only_no_project(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import ingest_live_telemetry as ilt
    log = tmp_path / "ContentLog_test.txt"
    log.write_text(
        '[FORGE_TELEMETRY]{"v":1,"kind":"tick","tick":10,"ms":1,"script_ms":1,"wall_tick_ms":42.5,"entities":5,"players":1}\n',
        encoding="utf-8",
    )
    res = ilt.run_ingest("nonexistent_project_xyz", log_file=log, summary_only=True)
    assert res["ok"] is True and res["summary_only"] is True
    assert res["frames"] == 1 and res["wall_tick_ms"]["max"] == 42.5 and res["script_ms"]["max"] == 1


def test_ingest_contentlog_json_lines_and_array_formats():
    log = "noise line\n" + tel_lines(3) + 'FORGE_TEL {broken\n[Scripting] FORGE_TEL {"v":1,"kind":"tick","tick":1,"ms":-5,"entities":1}\n'
    got = tc.ingest(log)
    assert [f["tick"] for f in got["frames"]] == [0, 1, 2] and got["dropped"] == 2
    arr = json.dumps([{"v": 1, "kind": "tick", "tick": 9, "ms": 1, "entities": 1}, "junk"])
    got = tc.ingest(arr)
    assert len(got["frames"]) == 1 and got["dropped"] == 1
    assert tc.ingest("nothing here")["frames"] == []


def test_bus_frames_are_mule_valid_and_round_trip():
    frames = tc.ingest(tel_lines(4))["frames"]
    text = tc.dumps_jsonl(frames)
    assert text.isascii() and len(text.splitlines()) == 4
    bus = Bus()
    for line in text.splitlines():
        d = json.loads(line)
        ok, _, errs = bus.validator.validate_raw(json.dumps(d["frame"], separators=(",", ":")))
        assert ok, errs
        assert d["frame"]["subnet"] == "10.2.2.0/24" and d["frame"]["target"] == "%TelemetryCollector"
    assert tc.loads_jsonl(text) == frames
    with pytest.raises(tc.TelemetryError):
        tc.loads_jsonl(json.dumps({"frame": {"subnet": "10.9.9.0/24", "target": "%X"}, "payload": {}}))


def test_summarize_exact_numbers():
    frames = [{"kind": "tick", "tick": i, "ms": float(i + 1), "entities": 10 * (i + 1)} for i in range(10)]
    frames += [{"kind": "ai_state", "tick": 1, "entity": "t:a", "from": "idle", "to": "chase"}] * 3
    frames += [{"kind": "ai_state", "tick": 2, "entity": "t:a", "from": "chase", "to": "idle"}] * 2
    frames += [{"kind": "friction", "tick": 3, "signal": "death", "value": 1.0}] * 2
    s = tc.summarize(frames, budget_ms=5)
    assert s["tick_ms"]["max"] == 10 and s["tick_ms"]["max_at_tick"] == 9 and s["tick_ms"]["p50"] == 5 and s["tick_ms"]["p95"] == 10
    assert s["tick_ms"]["over_budget"] == 5 and s["tick_ms"]["over_budget_ratio"] == 0.5
    assert s["entities"]["max"] == 100 and s["entities"]["ms_correlation"] == 1.0
    assert s["ai_thrash"] == [{"entity": "t:a", "flips": 2}] and s["friction"] == {"death": 2}
    assert tc.summarize([])["tick_samples"] == 0


def test_collect_telemetry_op_writes_frames_and_summary_and_appends(project):
    (project / "telemetry").mkdir()
    (project / "telemetry" / "s1.log").write_text(tel_lines(5), encoding="utf-8")
    out = sb("demo_ship", "collect_telemetry", {"source": "telemetry/s1.log", "budget_ms": 4})
    assert out["frames"] == 5 and out["bus"]["node"] == "%TelemetryCollector" and out["summary"]["budget_ms"] == 4
    assert sorted(out["wrote"]) == ["telemetry/frames.jsonl", "telemetry/summary.json"]
    assert len((project / "telemetry" / "frames.jsonl").read_text().splitlines()) == 5
    (project / "telemetry" / "s2.log").write_text(tel_lines(8), encoding="utf-8")       # replay overlaps ticks 0-4
    out = sb("demo_ship", "collect_telemetry", {"source": "telemetry/s2.log", "append": True})
    assert out["frames"] == 8                                                          # no duplicates
    (project / "telemetry" / "empty.log").write_text("nothing", encoding="utf-8")
    with pytest.raises(Exception, match="no valid telemetry"):
        sb("demo_ship", "collect_telemetry", {"source": "telemetry/empty.log"})
    with pytest.raises(Exception):
        sb("demo_ship", "collect_telemetry", {"source": "../outside.log"})
    with pytest.raises(Exception):
        sb("demo_ship", "collect_telemetry", {"source": "telemetry/missing.log"})


# ------------------------------------------------------------------ forge_guide: telemetry_optimize + precomputed context

class Replies:
    """Fake local model: answers by which prompt it receives and records the prompts."""
    def __init__(self):
        self.prompts = []

    def post_json(self, url, body, timeout=300):
        prompt = body["messages"][0]["content"]
        self.prompts.append(prompt)
        if "diagnose live" in prompt:
            text = json.dumps({"bottleneck": "tick cost scales with entities", "evidence": ["p95 5.0 ms"], "severity": "critical", "causes": ["entity_count"]})
        elif "targeted optimizations" in prompt:
            text = json.dumps({"summary": "cut per-tick share", "changes": [{"target": "script", "change": "throttle far entities", "expected_gain": "-30% ms"}, {"bad": 1}]})
        elif "stuck repeating" in prompt:
            text = json.dumps({"root_cause": "same call", "actions": ["change args"]})
        else:
            text = json.dumps({"cause": "overlap", "fixes": []})
        return {"choices": [{"message": {"content": text}}]}


@pytest.fixture
def fake_models(monkeypatch):
    r = Replies()
    monkeypatch.setattr(harness, "post_json", r.post_json)
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, **kw: fn("http://127.0.0.1:1"))
    monkeypatch.setattr(worker_manager, "release_all", lambda: None)
    monkeypatch.setattr(server, "_rag2_search", lambda *a, **k: [])
    return r


def test_telemetry_optimize_runs_deepseek_then_qwen_with_exact_statistics(project, fake_models):
    (project / "telemetry").mkdir()
    (project / "telemetry" / "s.log").write_text(tel_lines(20, ms=lambda i: 1 + i * 0.5, ents=lambda i: 10 * i + 5), encoding="utf-8")
    sb("demo_ship", "collect_telemetry", {"source": "telemetry/s.log", "budget_ms": 5})
    out = json.loads(server.forge_guide("optimize the sentinel controller", repo_path="demo_ship", mode="telemetry_optimize"))
    assert out["telemetry"]["tick_ms"]["max"] == 10.5 and out["telemetry"]["budget_ms"] == 5
    assert out["lod_advice"]["adaptive"]["recommended_share"] < 0.25
    assert out["diagnosis"]["severity"] == "critical" and out["diagnosis"]["causes"] == ["entity_count"]
    assert out["optimizations"]["changes"] == [{"target": "script", "change": "throttle far entities", "expected_gain": "-30% ms"}]
    assert out["optimizations"]["invalid"] == ["change 1: malformed"]
    diag_prompt = next(p for p in fake_models.prompts if "diagnose live" in p)
    assert '"max":10.5' in diag_prompt and "never recompute" in diag_prompt     # code-computed numbers, in the prompt
    assert "vram_mb" in out
    with pytest.raises(Exception, match="collect_telemetry"):
        server.forge_guide("x", repo_path="no_such_project", mode="telemetry_optimize")
    with pytest.raises(Exception, match="collect_telemetry"):
        server.forge_guide("x", mode="telemetry_optimize")


def test_audit_and_loop_break_prompts_carry_precomputed_math(project, fake_models):
    sb("demo_ship", "create_rig", {"name": "gap_mob", "parts": [
        {"id": "body", "min": [0, 0, 0], "size": [8, 8, 8]}, {"id": "head", "parent": "body", "min": [0, 11, 0], "size": [8, 8, 8]},
        {"id": "arm", "parent": "body", "min": [6, 2, 2], "size": [4, 4, 4]}]})
    server.forge_guide("why floating", repo_path="demo_ship", mode="audit", error_context="floating: head")
    prompt = fake_models.prompts[-1]
    assert "never recompute" in prompt
    facts = json.loads(prompt.split("Precomputed facts:\n")[1].split("\nFailure:")[0])
    rig = facts["precomputed_spatial_facts"]["rigs"][0]
    assert rig["floating"] == ["head"] and rig["size_px"] == [10.0, 19.0, 8.0] and rig["bounds_max"] == [10.0, 19.0, 8.0]
    pairs = {(p["a"], p["b"]): p for p in rig["pairs"]}
    assert pairs[("body", "head")]["gap_px"] == 3.0 and pairs[("body", "arm")]["overlap_px"] == [2.0, 4.0, 4.0]
    # loop_break: exact failure counts from the usage log
    from bedrock_forge_2 import usage_log
    for _ in range(3):
        usage_log.append_event("model_validate", False, 1.0, "demo_ship", "GI_3", "PATH_TRAVERSAL")
    out = json.loads(server.forge_guide("loop", mode="loop_break"))
    assert out["precomputed"]["by_tool_code"][0] == {"tool": "model_validate", "code": "GI_3", "count": 3}
    assert '"count":3' in fake_models.prompts[-1]


def test_diagnostics_helpers_without_rigs(tmp_path):
    assert diagnostics.spatial_context(None) == {"rigs": [], "errors": []}
    assert diagnostics.spatial_context(tmp_path) == {"rigs": [], "errors": []}
    (tmp_path / "src" / "rigs").mkdir(parents=True)
    (tmp_path / "src" / "rigs" / "bad.rig.json").write_text("{not json")
    assert diagnostics.spatial_context(tmp_path)["errors"]


# ------------------------------------------------------------------ extract_keypoints -> create_rig(from_keypoints)

def test_extract_keypoints_drives_create_rig(project, monkeypatch):
    out = sb("demo_ship", "extract_keypoints", {"name": "scout", "keypoints": KP, "height_px": 40})
    assert out["source"] == "supplied" and out["file"] == "src/rigs/scout.keypoints.json" and out["params"]["scale"] == 1.25
    assert "foot" in out["joints"]
    rig = sb("demo_ship", "create_rig", {"name": "scout_rig", "from_keypoints": "scout"})
    default = sb("demo_ship", "create_rig", {"name": "plain_rig", "template": "biped"})
    assert rig["bounds"] != default["bounds"]
    over = sb("demo_ship", "create_rig", {"name": "scout_two", "from_keypoints": "scout", "params": {"scale": 1.0}})
    assert over["bounds"][1][1] < rig["bounds"][1][1]                                  # explicit params win
    with pytest.raises(Exception, match="already exists"):
        sb("demo_ship", "extract_keypoints", {"name": "scout", "keypoints": KP})
    with pytest.raises(Exception, match="extract_keypoints first"):
        sb("demo_ship", "create_rig", {"name": "x1", "from_keypoints": "missing"})
    with pytest.raises(Exception, match="biped"):
        sb("demo_ship", "create_rig", {"name": "x2", "template": "hull", "from_keypoints": "scout"})
    occluded = {"front": {**KP["front"], "foot": [0.5, 0.95, 1]}}
    with pytest.raises(Exception, match="foot"):
        sb("demo_ship", "extract_keypoints", {"name": "occ", "keypoints": occluded})
    shot = project / "refs"; shot.mkdir()
    fig = Image.new("RGB", (40, 100), (216, 218, 220)); fig.paste((150, 60, 70), (10, 5, 30, 95)); fig.save(shot / "front.png")
    monkeypatch.setattr(studio, "KEYPOINT_ASK", lambda views, names, ctx: ({"views": KP}, "raw"))
    assert sb("demo_ship", "extract_keypoints", {"name": "seen", "views": {"front": "refs/front.png"}})["source"] == "vision"
    lie = {"front": {**KP["front"], "head_top": [0.5, 0.4, 2]}}
    monkeypatch.setattr(studio, "KEYPOINT_ASK", lambda views, names, ctx: ({"views": lie}, "raw"))
    with pytest.raises(Exception, match="silhouette"):
        sb("demo_ship", "extract_keypoints", {"name": "liar", "views": {"front": "refs/front.png"}})


# ------------------------------------------------------------------ HFImageEngine contract + paint_pbr backend

def test_hf_engine_contract_traps(tmp_path):
    with pytest.raises(image_engine.EngineError, match="backend"):
        image_engine.HFImageEngine(tmp_path, "dalle")
    with pytest.raises(image_engine.EngineError, match="models folder"):
        image_engine.HFImageEngine(tmp_path / "missing")
    with pytest.raises(image_engine.EngineError, match="LoRA"):
        image_engine.HFImageEngine(tmp_path, "sdxl", lora="nope")
    none_eng = image_engine.HFImageEngine(tmp_path, pipeline_factory=lambda d, b: (lambda **kw: None))
    with pytest.raises(image_engine.EngineError, match="no image"):
        none_eng.generate("a prompt here")
    boom = image_engine.HFImageEngine(tmp_path, pipeline_factory=lambda d, b: (lambda **kw: (_ for _ in ()).throw(RuntimeError("oom"))))
    with pytest.raises(image_engine.EngineError, match="oom"):
        boom.generate("a prompt here")
    with pytest.raises(image_engine.EngineError, match="size"):
        none_eng.generate("a prompt here", width=2)


def test_hf_engine_serialises_generate(tmp_path):
    live, peak = [0], [0]

    def pipe(**kw):
        live[0] += 1; peak[0] = max(peak[0], live[0]); time.sleep(0.03); live[0] -= 1
        return Image.new("RGB", (8, 8), (1, 2, 3))
    eng = image_engine.HFImageEngine(tmp_path, pipeline_factory=lambda d, b: pipe)
    ts = [threading.Thread(target=eng.generate, args=("a prompt here",)) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert peak[0] == 1                                                              # no concurrent generation


def test_paint_pbr_hf_backend_is_opt_in_fail_closed_and_keeps_binary_alpha(project, monkeypatch):
    sb("demo_ship", "run_branch", {"steps": [{"op": "create_rig", "spec": {"name": "bob", "template": "humanoid"}},
                                              {"op": "compile_geo", "spec": {"rig": "bob", "kind": "entity"}}]})
    base = sb("demo_ship", "paint_pbr", {"rig": "bob", "seed": 3})
    assert "backend" not in base
    monkeypatch.delenv("FORGE2_IMAGE_MODELS", raising=False)
    monkeypatch.setattr(image_engine, "GENERATE", None)
    with pytest.raises(Exception, match="hf_image backend failed"):
        sb("demo_ship", "paint_pbr", {"rig": "bob", "backend": "hf_image", "prompt": "mossy stone golem"})
    with pytest.raises(Exception, match="prompt"):
        sb("demo_ship", "paint_pbr", {"rig": "bob", "backend": "hf_image"})
    before = (project / "RP" / "textures" / "entity" / "bob.png").read_bytes()
    seen = []
    monkeypatch.setattr(image_engine, "GENERATE", lambda prompt, w, h, seed, be: seen.append((prompt, be)) or Image.new("RGB", (w, h), (255, 0, 255)))
    out = sb("demo_ship", "paint_pbr", {"rig": "bob", "seed": 3, "backend": "hf_image", "prompt": "mossy stone golem", "image_backend": "sd15", "detail_weight": 0.4})
    assert out["backend"] == "hf_image" and out["detail_pixels"] > 0 and seen == [("mossy stone golem", "sd15")]
    after = Image.open(project / "RP" / "textures" / "entity" / "bob.png").convert("RGBA")
    assert (project / "RP" / "textures" / "entity" / "bob.png").read_bytes() != before
    assert {p[3] for p in after.getdata()} <= {0, 255}
    assert all(p[:3] == (0, 0, 0) for p in after.getdata() if p[3] == 0)
    monkeypatch.setattr(image_engine, "GENERATE", lambda *a: None)
    with pytest.raises(Exception, match="no image"):
        sb("demo_ship", "paint_pbr", {"rig": "bob", "backend": "hf_image", "prompt": "x y z w"})
    with pytest.raises(paint.PaintError):
        paint.blend_detail(Image.new("RGBA", (4, 4)), Image.new("RGB", (4, 4)), 2.0)


# ------------------------------------------------------------------ low-detail floor in the entity gate

def test_entity_gate_rejects_low_detail_before_asking_the_vision_model(project):
    sb("demo_ship", "run_branch", {"steps": [
        {"op": "create_rig", "spec": {"name": "stack", "parts": [
            {"id": "base", "min": [-8, 0, -8], "size": [16, 6, 16]}, {"id": "torso", "parent": "base", "min": [-6, 6, -6], "size": [12, 12, 12]},
            {"id": "head", "parent": "torso", "min": [-4, 18, -4], "size": [8, 8, 8]}]}},
        {"op": "place_motion_points", "spec": {"rig": "stack"}}, {"op": "compile_geo", "spec": {"rig": "stack", "kind": "entity"}},
        {"op": "paint_pbr", "spec": {"rig": "stack"}}]})
    model = json.loads((project / "src" / "models" / "stack.geo.json").read_text())
    fails = quality.precheck(model, project, "stack", "entity")
    assert any(f.startswith("low detail: 3 cube") for f in fails) and not any("flat" in f for f in fails)
    sb("demo_ship", "run_branch", {"steps": [{"op": "create_rig", "spec": {"name": "bob", "template": "humanoid"}},
                                              {"op": "place_motion_points", "spec": {"rig": "bob"}}, {"op": "compile_geo", "spec": {"rig": "bob", "kind": "entity"}},
                                              {"op": "paint_pbr", "spec": {"rig": "bob"}}]})
    good = json.loads((project / "src" / "models" / "bob.geo.json").read_text())
    assert quality.precheck(good, project, "bob", "entity") == []


# ------------------------------------------------------------------ contracts

def test_new_ops_and_grammars_are_contracted():
    assert len(C.OPS) == 39 and len(C.TOOLS) == 10
    for op in ("extract_keypoints", "budget_lod", "collect_telemetry"):
        assert op in C.OPS and op in studio.OPS
    assert "telemetry_optimize" in C.TOOLS["forge_guide"].inputs["properties"]["mode"]["enum"]
    assert {"telemetry_diagnosis", "optimize_plan"} <= set(C.LOCAL_MODEL_SCHEMAS)
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "schemas"
    for name in ("telemetry_diagnosis", "optimize_plan"):
        assert (root / "grammars" / f"{name}.gbnf").is_file()
    assert (root / "studio_ops" / "collect_telemetry.schema.json").is_file()
    assert "collect_telemetry" not in C.STEP_OPS and "budget_lod" not in C.STEP_OPS      # Qwen drafts stay on the geometry ops


def test_audit_rejects_fixes_that_target_unknown_rigs_or_parts(project, fake_models, monkeypatch):
    sb("demo_ship", "create_rig", {"name": "gap_mob", "parts": [{"id": "body", "min": [0, 0, 0], "size": [8, 8, 8]},
                                                                  {"id": "head", "parent": "body", "min": [0, 8, 0], "size": [8, 8, 8]}]})
    fixes = [{"op": "patch_rig", "spec": {"rig": "gap_mob", "ops": [{"op": "translate", "ids": ["head"], "delta": [0, -1, 0]}]}},
             {"op": "patch_rig", "spec": {"rig": "gap_mob", "ops": [{"op": "remove_part", "id": "part_3"}]}},
             {"op": "patch_rig", "spec": {"rig": "ghost", "ops": [{"op": "translate", "ids": ["head"], "delta": [0, 1, 0]}]}},
             {"op": "relax_and_snap_rig", "spec": {"rig": "gap_mob"}}]
    monkeypatch.setattr(harness, "post_json", lambda url, body, timeout=300: {"choices": [{"message": {"content": json.dumps({"cause": "gap", "fixes": fixes})}}]})
    out = json.loads(server.forge_guide("gap", repo_path="demo_ship", mode="audit", error_context="floating head"))
    assert [f["op"] for f in out["audit"]["fixes"]] == ["patch_rig", "relax_and_snap_rig"]
    assert any("part_3" in m for m in out["audit"]["invalid"]) and any("ghost" in m for m in out["audit"]["invalid"])
