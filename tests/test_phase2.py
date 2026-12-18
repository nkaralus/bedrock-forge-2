import json

import pytest
from PIL import Image

from bedrock_forge_2 import eyes, guide, harness, keypoints as kp, quality, server, studio, worker_manager

ROW = {"views": {"front": {"head_top": [0.5, 0.05, 2], "chin": [0.5, 0.2, 2], "shoulder": [0.4, 0.25, 2],
                           "hip": [0.5, 0.55, 2], "wrist": [0.35, 0.55, 2], "foot": [0.5, 0.95, 2]}}}


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


# ---------------------------------------------------------- worker roles (time slicing)

def test_roles_pick_the_right_model_and_port(tmp_path):
    for n in ("Qwen_Qwen3-8B-Q4_K_M", "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M"):
        (tmp_path / f"{n}.gguf").write_bytes(b"0" * 2048)
    (tmp_path / "g").mkdir()
    (tmp_path / "g" / "google_gemma-4-E2B-it-Q4_K_M.gguf").write_bytes(b"0" * 2048)
    (tmp_path / "g" / "mmproj-google_gemma.gguf").write_bytes(b"0" * 1024)
    inv = worker_manager.discover_models(tmp_path)
    assert worker_manager.match_model("router", inv)[0].name.startswith("Qwen") and worker_manager.match_model("router", inv)[1] == 8082
    assert worker_manager.match_model("coder", inv)[0].name.startswith("DeepSeek")
    assert worker_manager.match_model("reasoning", inv)[0].name.startswith("DeepSeek")
    assert worker_manager.match_model("vision", inv)[1] == 8081
    with pytest.raises(ValueError):
        worker_manager.match_model("router", {k: v for k, v in inv.items() if "Qwen" not in k})


def test_resolve_host_path_maps_windows_to_linux_mnt_win(monkeypatch):
    from bedrock_forge_2 import forge_bus
    monkeypatch.setenv("FORGE2_WIN_MOUNT", "/mnt/win")
    assert forge_bus.resolve_host_path(r"C:\models\gemma-4-26B-A4B\mmproj-F16.gguf", platform="linux") == "/mnt/win/models/gemma-4-26B-A4B/mmproj-F16.gguf"
    monkeypatch.setenv("FORGE2_LLAMA_SERVER_BIN", __file__)
    assert str(worker_manager.resolve_llama_server()) == __file__


def test_handoff_releases_previous_worker_and_always_stops(monkeypatch):
    log = []
    monkeypatch.setattr(worker_manager, "stop_other_workers", lambda *a, **k: log.append("released_others") or [])
    monkeypatch.setattr(worker_manager, "start_worker", lambda spec, port, **k: log.append(f"start:{port}"))
    monkeypatch.setattr(worker_manager, "stop_worker", lambda port: log.append(f"stop:{port}"))
    monkeypatch.setattr(worker_manager, "try_acquire_heavy_job", lambda job_id, **k: {"status": "ACQUIRED"})
    monkeypatch.setattr(worker_manager, "release_heavy_job", lambda job_id: None)
    monkeypatch.setattr(worker_manager, "discover_models", lambda d=None: {
        "DeepSeek-R1-Distill-Qwen-14B": worker_manager.ModelSpec("DeepSeek-R1-Distill-Qwen-14B", None, None, 8000)})
    with pytest.raises(RuntimeError):
        harness.ensure_deep(lambda url: (_ for _ in ()).throw(RuntimeError("boom")))
    assert log[0] == "released_others" and "start:8080" in log and "stop:8080" in log
    assert log.index("released_others") < log.index("start:8080") < log.index("stop:8080")


# ---------------------------------------------------------- keypoints -> rig proportions

def test_parse_keypoints_drops_malformed_and_clamps():
    names = kp.BIPED_NAMES
    got = kp.parse_keypoints({"views": {"front": {"head_top": [1.5, -2, 2], "chin": [0.5, 0.2, 7], "hip": "x",
                                                 "ghost": [0, 0, 2]}, "back": {"head_top": [0, 0, 2]}}}, names, kp.VIEWS)
    assert got == {"head_top": {"front": (1.0, 0.0, 2)}}
    with pytest.raises(kp.KeypointError):
        kp.keypoint_schema([], ["front"])
    assert kp.keypoint_schema(["a"], ["front"])["properties"]["views"]["properties"]["front"]["properties"]["a"]["minItems"] == 3


def test_biped_proportions_and_failure_traps():
    k = kp.parse_keypoints(ROW, kp.BIPED_NAMES, kp.VIEWS)
    p = kp.biped_proportions(k, 32)
    assert p["head_scale"] < 1.0 + 1 and 0.4 <= p["leg_scale"] <= 2.5 and p["scale"] == 1.0
    bad = json.loads(json.dumps(ROW)); bad["views"]["front"]["foot"][2] = 1
    with pytest.raises(kp.KeypointError, match="foot"):
        kp.biped_proportions(kp.parse_keypoints(bad, kp.BIPED_NAMES, kp.VIEWS))
    flipped = json.loads(json.dumps(ROW)); flipped["views"]["front"]["hip"][1] = 0.01
    with pytest.raises(kp.KeypointError, match="anatomical"):
        kp.biped_proportions(kp.parse_keypoints(flipped, kp.BIPED_NAMES, kp.VIEWS))
    with pytest.raises(kp.KeypointError):
        kp.gemma_keypoints({}, ["a"], ask=lambda *a: (None, ""))
    with pytest.raises(kp.KeypointError, match="ask"):
        kp.gemma_keypoints({"front": __file__}, ["a"])


def test_rig_from_reference_scales_the_template(project, monkeypatch):
    out = sb("demo_ship", "rig_from_reference", {"name": "ref_mob", "keypoints": ROW["views"], "height_px": 40})
    assert out["source"] == "supplied" and out["params"]["scale"] == 1.25
    info = sb("demo_ship", "inspect_rig", {"rig": "ref_mob"})
    default = studio.run("create_rig", {"name": "d", "template": "biped"}, project)
    assert info["bounds"][1][1] > json.loads(list(default.writes.values())[0])["parts"][0]["size"][1]
    shot = project / "refs"; shot.mkdir()
    fig = Image.new("RGB", (40, 100), (216, 218, 220)); fig.paste((150, 60, 70), (10, 5, 30, 95)); fig.save(shot / "front.png")
    monkeypatch.setattr(studio, "KEYPOINT_ASK", lambda views, names, ctx: (ROW, "raw"))
    out2 = sb("demo_ship", "rig_from_reference", {"name": "ref_two", "views": {"front": "refs/front.png"}})
    assert out2["source"] == "vision"
    lie = {"front": {**ROW["views"]["front"], "head_top": [0.5, 0.4, 2]}}
    monkeypatch.setattr(studio, "KEYPOINT_ASK", lambda views, names, ctx: ({"views": lie}, "raw"))
    with pytest.raises(ValueError, match="silhouette"):
        sb("demo_ship", "rig_from_reference", {"name": "ref_lie", "views": {"front": "refs/front.png"}})
    monkeypatch.setattr(studio, "KEYPOINT_ASK", lambda views, names, ctx: (None, "garbage"))
    with pytest.raises(ValueError, match="no parseable"):
        sb("demo_ship", "rig_from_reference", {"name": "ref_three", "views": {"front": "refs/front.png"}})
    with pytest.raises(ValueError, match="front"):
        sb("demo_ship", "rig_from_reference", {"name": "ref_four", "views": {"side": "refs/front.png"}})
    with pytest.raises(Exception):
        sb("demo_ship", "rig_from_reference", {"name": "ref_five", "views": {"front": "../x.png"}})


# ---------------------------------------------------------- strict visual gate

def entity_project(project):
    sb("demo_ship", "run_branch", {"steps": [{"op": "create_rig", "spec": {"name": "bob", "template": "humanoid"}},
                                              {"op": "compile_geo", "spec": {"rig": "bob", "kind": "entity"}}]})
    return "src/models/bob.geo.json"


def test_parse_strict_requires_every_criterion():
    ok = "ARTICULATED: yes\nTEXTURED: yes\nSHADED: yes\nGROUNDED: yes\nVERDICT: PASS\nREASON: good"
    assert eyes.parse_strict(ok).passed
    assert not eyes.parse_strict(ok.replace("SHADED: yes", "SHADED: no")).passed
    assert "SHADED" in eyes.parse_strict(ok.replace("SHADED: yes", "SHADED: no")).reason
    assert not eyes.parse_strict("PASS\nlooks fine").passed                      # old format is not enough
    assert not eyes.parse_strict(ok.replace("VERDICT: PASS", "VERDICT: FAIL")).passed
    assert not eyes.parse_strict("").passed


def test_precheck_fails_untextured_flat_and_unarticulated(project):
    m = entity_project(project)
    model = json.loads((project / m).read_text())
    assert any("untextured" in f for f in quality.precheck(model, project, "bob", "entity"))
    sb("demo_ship", "paint_pbr", {"rig": "bob"})
    assert quality.precheck(model, project, "bob", "entity") == []
    flat = Image.new("RGBA", Image.open(project / "RP/textures/entity/bob.png").size, (90, 90, 90, 255))
    flat.save(project / "RP/textures/entity/bob.png")
    assert any("flat" in f for f in quality.precheck(model, project, "bob", "entity"))
    box = {"format_version": "1.12.0", "minecraft:geometry": [{"description": {"identifier": "geometry.x", "texture_width": 16, "texture_height": 16},
           "bones": [{"name": "body", "pivot": [0, 0, 0], "cubes": [{"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]}]}]}]}
    assert any("not articulated" in f for f in quality.precheck(box, project, "bob", "entity"))


def test_gate_fails_closed_without_asking_gemma_when_flat(project, monkeypatch):
    m = entity_project(project)
    json.loads(server.render_rig_views("demo_ship", m, "entity"))
    asked = []
    monkeypatch.setattr(server, "get_reviewer", lambda: (lambda s, q: asked.append(1) or eyes.Verdict(True, "x")))
    with pytest.raises(Exception, match="deterministic checks failed.*untextured"):
        server.visual_gate_check("demo_ship", m, "", "entity")
    assert asked == []                                                              # code rejected it first
    sb("demo_ship", "paint_pbr", {"rig": "bob"})
    json.loads(server.render_rig_views("demo_ship", m, "entity"))
    assert json.loads(server.visual_gate_check("demo_ship", m, "", "entity"))["passed"] and asked == [1]


# ---------------------------------------------------------- Qwen guide + spec synthesizer

def test_briefing_is_capped_injects_rules_and_keeps_errors(project):
    state = guide.scan_project(project)
    assert state["project"] == "demo_ship" and "next_steps" in state
    big = [{"title": f"p{i}", "when_to_use": "x" * 400, "do_not_use": "y" * 400} for i in range(40)]
    b = guide.briefing("paint a texture for a mob and package it", state | {"errors": ["ledger unreadable: boom"]}, big, {})
    assert b["tokens"] <= guide.MAX_BRIEFING_TOKENS and b["state_errors"] == ["ledger unreadable: boom"]
    joined = " ".join(b["rules"])
    assert "paint_pbr" in joined and "patch version" in joined
    assert guide.scan_project(project / "nope")["errors"]
    (project / ".forge2").mkdir(exist_ok=True)
    (project / ".forge2" / "ledger.json").write_text("{broken")
    assert any("ledger unreadable" in e for e in guide.scan_project(project)["errors"])


def test_draft_specs_are_validated_and_repaired(project):
    good = ('<think>hmm</think>```json\n[{"op":"create_rig","spec":{"name":"imp","template":"biped"},},'
            '{"op":"compile_geo","spec":{"rig":"imp","kind":"entity"}}]\n```')
    res = guide.draft_specs(lambda p: good, "make an imp", {}, project)
    assert res["valid"] and [s["op"] for s in res["steps"]] == ["create_rig", "compile_geo"]
    assert not (project / "src/rigs/imp.rig.json").exists()                          # dry run wrote nothing
    replies = iter(['[{"op":"create_rig","spec":{"name":"imp","cubes":[]}}]', good])
    seen = []
    res = guide.draft_specs(lambda p: seen.append(p) or next(replies), "make an imp", {}, project)
    assert res["valid"] and "raw cubes" in seen[1]                                   # errors fed back once
    bad = guide.draft_specs(lambda p: "[{\"op\":\"rm_rf\",\"spec\":{}}]", "x", {}, project)
    assert not bad["valid"] and "op must be one of" in bad["errors"][0]
    assert not guide.draft_specs(lambda p: "no json here", "x", {}, project)["valid"]
    dry = guide.validate_drafts([{"op": "compile_geo", "spec": {"rig": "ghost"}}], project)
    assert not dry["valid"] and "dry run failed" in dry["errors"][0]


# ---------------------------------------------------------- DeepSeek harness

def test_validate_call_allowlist_and_shape():
    assert harness.validate_call({"op": "inspect_rig", "spec": {"rig": "bob"}})["op"] == "inspect_rig"
    with pytest.raises(harness.HarnessError, match="allowlisted"):
        harness.validate_call({"op": "paint_pbr", "spec": {"rig": "a"}}, allow=["inspect_rig"])
    with pytest.raises(harness.HarnessError):
        harness.validate_call({"op": "inspect_rig", "spec": {"rig": "bob"}, "extra": 1})
    with pytest.raises(harness.HarnessError, match="raw cubes"):
        harness.validate_call({"op": "create_rig", "spec": {"name": "a", "cubes": []}})
    with pytest.raises(harness.HarnessError):
        harness.validate_call({"op": "run_branch", "spec": {}})


def test_never_touches_mule_rag_query_and_scrubs_secrets():
    with pytest.raises(harness.HarnessError, match="never talks"):
        harness.post_json("http://127.0.0.1:8765/api/rag/query?q=x", {})
    t = harness.scrub("open C:\\Users\\Someone\\proj\\a.json api_key=abc123 mail me@x.io /home/bob/x")
    assert "Someone" not in t and "abc123" not in t and "me@x.io" not in t and "bob" not in t


def rows(*specs):
    return [{"tool": t, "ok": ok, "gate_code": c, "error_summary": e, "project": "p"} for t, ok, c, e in specs]


def test_loop_detector_flags_repeats_not_noise():
    f = harness.detect_loops(rows(*[("export_model", False, "GI_3", "needs render")] * 3))
    assert f == [{"kind": "repeated_rejection", "tool": "export_model", "gate_code": "GI_3", "count": 3, "sample": "needs render"}]
    assert harness.detect_loops(rows(("a", False, "X", "1"), ("b", False, "X", "2"), ("a", True, "", ""))) == []
    rep = harness.detect_loops(rows(*[("render_views", True, "", "")] * 3))
    assert rep[0]["kind"] == "repeat_call"
    mixed = harness.detect_loops(rows(("a", False, "G", "e"), ("a", False, "G", "e"), ("b", True, "", ""), ("a", False, "G", "e")))
    assert mixed and mixed[0]["count"] == 3


def test_break_loop_needs_a_flag_and_reaches_deepseek_prompt_scrubbed():
    with pytest.raises(harness.HarnessError, match="no loop"):
        harness.break_loop([], [])
    r = rows(*[("export_model", False, "GI_3", "C:\\Users\\Me\\x failed")] * 3)
    got = []
    harness.break_loop(harness.detect_loops(r), r, ask=lambda p: got.append(p) or "do X")
    assert "Me" not in got[0] and "<path>" in got[0]


def test_lessons_go_to_review_staging_only_with_source_usage_log():
    f = harness.detect_loops(rows(*[("export_model", False, "GI_3", "boom")] * 3))
    cands = harness.lesson_candidates(f, "render first C:\\Users\\Me\\a")
    assert cands[0]["domain"] == "review_staging" and cands[0]["payload"]["source"] == "usage_log"
    assert "Me" not in json.dumps(cands)
    sent = []
    res = harness.stage_lessons(cands, "http://rag2", post=lambda u, b: sent.append(u))
    assert sent == ["http://rag2/api/rag2/write"] and res["staged"] == ["loop:export_model:GI_3"]
    bad = harness.stage_lessons(cands, "http://rag2", post=lambda u, b: (_ for _ in ()).throw(OSError("down")))
    assert bad["errors"] and not bad["staged"]


def test_forge_guide_modes_and_vram_release(monkeypatch, env):
    started = []

    def fake_run(role, fn, **k):
        started.append(role)
        return fn("http://127.0.0.1:1")
    monkeypatch.setattr(worker_manager, "run_with_worker", fake_run)
    monkeypatch.setattr(harness, "post_json", lambda url, body, timeout=300: {"choices": [{"message": {"content": "<think>x</think>{\"cause\": \"fix it\", \"fixes\": [{\"op\": \"relax_and_snap_rig\", \"spec\": {\"rig\": \"bob\"}}]}"}}]})
    released = []
    monkeypatch.setattr(worker_manager, "release_all", lambda: released.append(1) or [])
    out = json.loads(server.forge_guide("why", error_context="penetration depth 3.0 between arm_l and torso", mode="audit"))
    assert out["audit"]["cause"] == "fix it" and out["audit"]["fixes"][0]["op"] == "relax_and_snap_rig" and started == ["reasoning"] and released
    with pytest.raises(Exception, match="error_context"):
        server.forge_guide("why", mode="audit")
    with pytest.raises(Exception, match="no loop"):
        server.forge_guide("why", mode="loop_break")
    st = json.loads(server.forge_status())
    assert "loops" in st


def test_textured_render_maps_the_albedo_onto_faces(project, tmp_path):
    from bedrock_forge_2 import render
    m = entity_project(project)
    model = json.loads((project / m).read_text())
    sb("demo_ship", "paint_pbr", {"rig": "bob"})
    tex = Image.open(project / "RP/textures/entity/bob.png").convert("RGBA")
    render.render_sheet(model, tmp_path / "flat.png")
    render.render_sheet(model, tmp_path / "tex.png", texture=tex)
    flat, textured = Image.open(tmp_path / "flat.png").convert("RGB"), Image.open(tmp_path / "tex.png").convert("RGB")
    assert len(set(textured.getdata())) > 2 * len(set(flat.getdata()))                 # real surface detail, not 6 flat fills
    assert any(abs(r - 28) < 4 and abs(g - 24) < 4 and abs(b - 36) < 4 for r, g, b in textured.crop((0, 0, 320, 320)).getdata())  # eyes land on the FRONT view
