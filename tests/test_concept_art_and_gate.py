"""Unit tests for studio_build(op='concept_art'), fence enforcement, and visual_gate_check(concept_image=...)."""
import json

import pytest
from PIL import Image

from bedrock_forge_2 import concept, eyes, harness, server, worker_manager


def sb(op, spec, project="demo_ship"):
    return json.loads(server.studio_build(op, spec, project))


def test_concept_art_import_and_offline_fail_closed(project, monkeypatch):
    Image.new("RGB", (96, 48), (120, 130, 140)).save(project / "ref.png")
    out = sb("concept_art", {"name": "drake", "source": "ref.png"})
    assert out["origin"] == "imported" and (project / "src/concepts/drake/turnaround.png").is_file()

    # Offline image engine without source PNG must fail closed
    from bedrock_forge_2 import image_engine
    monkeypatch.setattr(image_engine, "generate_concept_image", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("offline")))
    with pytest.raises(RuntimeError, match="offline"):
        sb("concept_art", {"name": "drake_gen", "subject": "a fierce stone dragon"})
    assert not (project / "src/concepts/drake_gen/turnaround.png").exists()


def test_concept_art_and_visual_gate_fences(project):
    with pytest.raises(harness.HarnessRejection, match="H_PATH"):
        sb("concept_art", {"name": "bad", "source": "../escape.png"})

    server.render_rig_views("demo_ship", "src/models/ship.geo.json")
    with pytest.raises(harness.HarnessRejection, match="H_PATH"):
        server.visual_gate_check("demo_ship", "src/models/ship.geo.json", concept_image="../escape.png")


def test_visual_gate_check_with_concept_image_passes_q_eff_and_hashes_concept(project, monkeypatch):
    # Prepare a dragon-named model so q_eff gets dragon guidance
    (project / "src/models/dragon_test.geo.json").write_text((project / "src/models/ship.geo.json").read_text())
    server.render_rig_views("demo_ship", "src/models/dragon_test.geo.json")

    c1 = project / "c1.png"
    c2 = project / "c2.png"
    Image.new("RGB", (64, 64), (200, 50, 50)).save(c1)
    Image.new("RGB", (64, 64), (50, 50, 200)).save(c2)

    seen_questions = []
    monkeypatch.setattr(server, "_probe", lambda url: True)
    monkeypatch.setattr(eyes, "http_reviewer", lambda *a, **kw: (lambda sheet, q: eyes.Verdict(True, "ok")))
    monkeypatch.setattr(concept, "compare_ask", lambda url: (lambda art, sheet, q: seen_questions.append(q) or "MATCH: yes\n1. looks good"))

    res1 = json.loads(server.visual_gate_check("demo_ship", "src/models/dragon_test.geo.json", question="check pose", concept_image="c1.png"))
    res2 = json.loads(server.visual_gate_check("demo_ship", "src/models/dragon_test.geo.json", question="check pose", concept_image="c2.png"))

    assert res1["passed"] and res1["concept_compared"] is True
    assert res1["fingerprint"] != res2["fingerprint"]
    assert seen_questions and "Check dragon silhouette and texture" in seen_questions[0]
